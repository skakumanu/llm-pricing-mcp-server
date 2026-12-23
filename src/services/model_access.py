"""Curated table of who can use a model, and what its maker's safety checks block (v1.95.0).

A price and a quality score say nothing about whether a caller can get the model. Claude Mythos
5.1 carries the top quality score here, yet only organizations Anthropic has approved can use it.
This table labels such models so the recommenders leave them out unless the caller asks.

Hand-maintained, like ``client_models.py``: every entry cites the maker's own page and the date it
was read. A model with no entry is *not recorded*, which is not the same as open: it keeps
``access=None`` and is recommended as before. Entries older than ``ACCESS_STALE_AFTER_DAYS`` are
flagged in every response and warned about by the weekly newest-models check.
"""
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Iterable, List, Optional, Tuple

from src.models.pricing import ACCESS_STALE_AFTER_DAYS, ModelAccess
from src.services.model_names import names_same_model, strip_host

_CLAUDE_AVAILABILITY = "https://support.claude.com/en/articles/15425695-covered-models"
_CLAUDE_BLOCKED = (
    "https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback/reference/categories"
)
_FABLE_5_2_LAUNCH = "https://www.anthropic.com/claude-fable-and-mythos-5-2"
_OPENAI_CYBER = "https://help.openai.com/en/articles/20001258-openai-daybreak-trusted-access"

_CYBER = "cybersecurity attacks and exploits"
_BIO = "biology that could cause harm"
_CRYPTO = "breaking widely used encryption"
_AI_RESEARCH = "speeding up frontier AI development"
_REASONING = "revealing the model's internal reasoning"
_OTHER = "other harmful requests"


@dataclass(frozen=True)
class AccessEntry:
    models: Tuple[str, ...]  # the maker's own names
    status: str  # "open" | "restricted"
    note: str
    source: str
    as_of: str
    blocked_topics: Tuple[str, ...] = ()
    # Also covers later versions, so a new Mythos is never recommended before it is entered here.
    family: Optional[re.Pattern] = None


def _claude(models: Tuple[str, ...], *blocked: str, source: str = _CLAUDE_BLOCKED) -> AccessEntry:
    return AccessEntry(
        models=models, status="open", note="Open to all API customers.",
        source=source, as_of="2026-12-23", blocked_topics=blocked,
    )


ENTRIES: Tuple[AccessEntry, ...] = (
    AccessEntry(
        models=("claude-mythos-5", "claude-mythos-5-1", "claude-mythos-5-2"),
        family=re.compile(r"claude-mythos-.+"),
        status="restricted",
        note="Only organizations approved through Anthropic's verification programs can use it.",
        source=_CLAUDE_AVAILABILITY,
        as_of="2026-12-23",
    ),
    AccessEntry(
        models=("gpt-5.5-cyber", "gpt-5.6-cyber", "gpt-6-cyber", "gpt-6.2-cyber"),
        family=re.compile(r"gpt-\d+(?:\.\d+)?-cyber(?:-.+)?"),
        status="restricted",
        note="Only organizations OpenAI has invited to its Daybreak Red program can use it.",
        source=_OPENAI_CYBER,
        as_of="2026-12-23",
    ),
    _claude(("claude-fable-5-2", "claude-sonnet-5-6"), _CYBER, _BIO, _CRYPTO, _AI_RESEARCH, _REASONING, _OTHER),
    _claude(("claude-opus-5-6",), _CYBER, _BIO, _CRYPTO, _AI_RESEARCH, _REASONING),
    _claude(("claude-opus-5-5",), _CYBER, _BIO, _CRYPTO, _REASONING),
    _claude(("claude-sonnet-5-5", "claude-haiku-5-5"), _CYBER, _BIO, _AI_RESEARCH, _REASONING, _OTHER),
    _claude(("claude-fable-5-1",), _CYBER, _BIO, source=_FABLE_5_2_LAUNCH),
)


def find_entry(model_name: str) -> Optional[AccessEntry]:
    """The entry covering this model, whatever host or revision its name carries."""
    name = strip_host(model_name)
    for entry in ENTRIES:
        if any(names_same_model(name, m) for m in entry.models):
            return entry
        if entry.family is not None and entry.family.fullmatch(name):
            return entry
    return None


def attach_access(models: Iterable) -> None:
    """Set ``access`` on every model the table covers."""
    for m in models:
        entry = find_entry(m.model_name)
        if entry is not None:
            m.access = ModelAccess(
                status=entry.status, note=entry.note, blocked_topics=list(entry.blocked_topics),
                source=entry.source, as_of=entry.as_of,
            )


def is_restricted(model) -> bool:
    """True when the maker limits this model to organizations it has approved."""
    access = getattr(model, "access", None)
    return access is not None and access.status == "restricted"


def stale_entries(today: Optional[date] = None) -> List[AccessEntry]:
    """Entries due for a re-read of the maker's page."""
    today = today or datetime.now(UTC).date()
    return [e for e in ENTRIES if (today - date.fromisoformat(e.as_of)).days > ACCESS_STALE_AFTER_DAYS]
