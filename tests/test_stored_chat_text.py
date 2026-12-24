"""v1.100.0: today's chat text rule applied to the pricing chats already stored.

Counting changes nothing. A rewrite needs the operator key and a confirmation, keeps every chat, and
never overwrites a turn that arrives while it runs.
"""
import asyncio
import json
import sqlite3
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from agent.conversation import ConversationStore, SQLiteConversationStore, init_conversation_store  # noqa: E402
from src.services.secret_text import redact_for_storage  # noqa: E402

# Built at runtime so no secret-shaped literal lands in a commit (gitleaks scans them all).
KEY = "sk-" + "Ab3dEf6hIj9kLm2nOp5qRs8t"
WORD = "hunter" + "2x"


def run(coro):
    return asyncio.run(coro)


CHATS = {
    "plain": [("user", "What does claude-opus-5-6 cost?"), ("assistant", "$4 in, $20 out")],
    "keyed": [("user", f"my key is {KEY}"), ("assistant", "I can't use a key here"), ("user", f"password: {WORD}")],
    "owned": [("user", f"Bearer {KEY}")],
    "sup-1": [("user", f"support {KEY}")],
}
UPDATED = 1_790_000_000.5


def fill(path):
    store = SQLiteConversationStore(path, max_turns=5, retention_days=0)
    run(store.initialize())
    with sqlite3.connect(path) as c:
        for cid, turns in CHATS.items():
            c.execute("INSERT INTO conversations (id, messages, updated_at, org_id) VALUES (?, ?, ?, ?)",
                      (cid, json.dumps([{"role": r, "content": t} for r, t in turns]), UPDATED,
                       "org-1" if cid == "owned" else None))
    return store


def rows(path):
    with sqlite3.connect(path) as c:
        return {r[0]: r[1:] for r in c.execute("SELECT id, messages, updated_at, org_id FROM conversations")}


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "conversations.db")


class TestStore:
    def test_count_changes_nothing(self, db):
        store = fill(db)
        before = rows(db)
        count = run(store.rewrite_saved(redact_for_storage))
        assert (count.chats, count.messages) == (3, 6)
        assert (count.chats_to_change, count.messages_to_change) == (2, 3)
        assert (count.chats_changed, count.messages_changed, count.unreadable) == (0, 0, 0)
        assert rows(db) == before

    def test_rewrite_takes_out_keys_and_keeps_the_chats(self, db):
        store = fill(db)
        before = rows(db)
        count = run(store.rewrite_saved(redact_for_storage, apply=True))
        assert (count.chats_changed, count.messages_changed) == (2, 3)
        after = rows(db)
        assert set(after) == set(before)
        assert {k: v[1:] for k, v in after.items()} == {k: v[1:] for k, v in before.items()}  # expiry and owner
        assert after["plain"] == before["plain"] and after["sup-1"] == before["sup-1"]
        keyed = json.loads(after["keyed"][0])
        assert [t["role"] for t in keyed] == ["user", "assistant", "user"]
        assert keyed[0]["content"] == "my key is [redacted]" and keyed[1]["content"] == "I can't use a key here"
        assert KEY not in after["keyed"][0] + after["owned"][0] and WORD not in after["keyed"][0]

    def test_second_run_finds_nothing(self, db):
        store = fill(db)
        run(store.rewrite_saved(redact_for_storage, apply=True))
        once = rows(db)
        again = run(store.rewrite_saved(redact_for_storage, apply=True))
        assert (again.chats, again.messages_to_change, again.messages_changed) == (3, 0, 0)
        assert rows(db) == once

    def test_old_text_is_overwritten_in_the_file(self, db):
        store = fill(db)
        assert WORD.encode() in Path(db).read_bytes()
        run(store.rewrite_saved(redact_for_storage, apply=True))
        assert WORD.encode() not in Path(db).read_bytes()

    def test_a_turn_that_arrives_meanwhile_is_kept(self, db):
        store = fill(db)
        added = []

        def change(text):
            if KEY in text and not added:  # a visitor's save lands between the read and the write
                added.append(True)
                with sqlite3.connect(db) as c:
                    turns = json.loads(c.execute("SELECT messages FROM conversations WHERE id='keyed'").fetchone()[0])
                    c.execute("UPDATE conversations SET messages = ? WHERE id = 'keyed'",
                              (json.dumps(turns + [{"role": "user", "content": "one more question"}]),))
            return redact_for_storage(text)

        run(store.rewrite_saved(change, apply=True))
        kept = json.loads(rows(db)["keyed"][0])
        assert kept[-1]["content"] == "one more question" and len(kept) == 4
        assert KEY not in json.dumps(kept)

    def test_a_chat_deleted_meanwhile_stays_deleted(self, db):
        store = fill(db)

        def change(text):
            if KEY in text:
                with sqlite3.connect(db) as c:
                    c.execute("DELETE FROM conversations WHERE id IN ('keyed', 'owned')")
            return redact_for_storage(text)

        count = run(store.rewrite_saved(change, apply=True))
        assert count.messages_changed == 0 and set(rows(db)) == {"plain", "sup-1"}

    @pytest.mark.parametrize("broken", ["not json", "null", "[1]", '[{"role": "user"}]'])
    def test_unreadable_rows_are_counted_and_left_alone(self, db, broken):
        store = fill(db)
        with sqlite3.connect(db) as c:
            c.execute("INSERT INTO conversations (id, messages, updated_at) VALUES ('odd', ?, 1)", (broken,))
        count = run(store.rewrite_saved(redact_for_storage, apply=True))
        assert (count.unreadable, count.messages_changed) == (1, 3) and rows(db)["odd"][0] == broken

    def test_in_memory_store(self):
        async def go():
            store = ConversationStore()
            for cid, turns in CHATS.items():
                _, h = await store.get_or_create(cid)
                for role, text in turns:
                    h.add(role, text)
            count = await store.rewrite_saved(redact_for_storage)
            assert (count.chats, count.messages_to_change, count.messages_changed) == (3, 3, 0)
            assert KEY in store._conversations["keyed"].to_messages()[0]["content"]
            count = await store.rewrite_saved(redact_for_storage, apply=True)
            assert (count.chats_changed, count.messages_changed) == (2, 3)
            assert KEY not in str(store._conversations["keyed"].to_messages())
            assert KEY in str(store._conversations["sup-1"].to_messages())
        run(go())

    def test_starting_the_server_store_does_not_rewrite(self, db):
        fill(db)
        before = rows(db)
        with patch("agent.conversation._conversation_store", None):
            run(init_conversation_store(db))
        assert rows(db) == before


def test_admin_page_counts_before_it_offers_the_rewrite():
    page = (Path(__file__).parent.parent / "static" / "admin" / "index.html").read_text(encoding="utf-8")
    button = page[page.index('id="chats-rewrite-btn"'):]
    assert 'style="display:none"' in button[:button.index(">")]
    load_all = page[page.index("async function loadAll()"):page.index("async function rotateCustomerKey")]
    assert "chatsCount" not in load_all and "/admin/chats/" not in load_all  # never on load or refresh
    assert "cannot be undone" in page[page.index("async function chatsRewrite()"):]
