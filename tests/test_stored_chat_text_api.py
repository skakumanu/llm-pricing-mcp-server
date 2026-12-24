"""v1.100.0: GET and POST /admin/chats/rewrite. Operator key only, numbers only, nothing without a confirmation."""
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from fastapi.testclient import TestClient  # noqa: E402
import src.main as main_module  # noqa: E402
from tests.test_stored_chat_text import KEY, fill, rows  # noqa: E402

OPERATOR = "-".join(["operator", "test", "value"])
PATH = "/admin/chats/rewrite"
client = TestClient(main_module.app)


class TestEndpoint:
    @pytest.fixture
    def stored(self, tmp_path):
        db = str(tmp_path / "conversations.db")
        store = fill(db)
        with patch("src.main.settings.mcp_api_key", OPERATOR), \
                patch("src.main.get_conversation_store", return_value=store):
            yield db

    @pytest.mark.parametrize("headers", [{}, {"x-api-key": "wrong"}, {"Authorization": f"Bearer {OPERATOR}"}])
    def test_operator_key_only(self, stored, headers):
        before = rows(stored)
        for resp in (client.get(PATH, headers=headers), client.post(PATH, headers=headers, json={"confirm": "REWRITE"})):
            assert resp.status_code == 401 and resp.json() == {"detail": "Unauthorized"}
        assert rows(stored) == before

    def test_count_shows_numbers_only(self, stored):
        before = rows(stored)
        resp = client.get(PATH, headers={"x-api-key": OPERATOR})
        assert resp.status_code == 200
        assert resp.json() == {"applied": False, "chats": 3, "messages": 6, "chats_to_change": 2, "messages_to_change": 3,
                               "chats_changed": 0, "messages_changed": 0, "unreadable": 0}
        assert rows(stored) == before

    @pytest.mark.parametrize("body", [None, {}, {"confirm": "yes"}, {"confirm": "rewrite"}])
    def test_no_confirmation_changes_nothing(self, stored, body):
        before = rows(stored)
        assert client.post(PATH, headers={"x-api-key": OPERATOR}, json=body).status_code == 400
        assert rows(stored) == before

    def test_confirmed_rewrite_is_recorded_without_text(self, stored):
        seen = []

        async def record(*args, **kwargs):
            seen.append((args, kwargs))

        with patch("src.main._support_action", record):
            resp = client.post(PATH, headers={"x-api-key": OPERATOR}, json={"confirm": "REWRITE"})
        assert resp.status_code == 200 and resp.json()["applied"] is True and resp.json()["messages_changed"] == 3
        assert KEY not in str(rows(stored)["keyed"])
        assert len(seen) == 1 and seen[0][0][0] == "chats.rewrite" and seen[0][1]["actor"] == "owner"
        assert KEY not in str(seen) and "keyed" not in str(seen)

    def test_whole_prefix_is_operator_only(self):
        for method in ("GET", "HEAD", "POST", "DELETE"):
            assert main_module._is_operator_only_request(method, "/admin/chats/rewrite")
            assert main_module._is_operator_only_request(method, "/admin/chats/rewrite/")
