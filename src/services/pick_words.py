"""Reads plain words such as "fix a python bug" or "write a sales email" (v1.120.0).

The published costs by effort level come from a coding test, so words count as coding only when they
clearly name code. Words that name other work, several kinds or none get the general figures, and words
for 3D models or for making pictures, video or sound get an answer that says what is missing.

The word lists are in ``pick_words.json``. The npm ``pick`` command reads the words typed after it on the
person's own computer and never sends them, so it ships a copy of that file and the same few rules in
``npm/llm-pricing-mcp/bin/words.js``. ``tests/test_pick_same_everywhere.py`` keeps the two readings equal.
"""
import json
import re
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import List, Optional, Tuple

KINDS = ("coding", "general", "small", "3d", "media", "unclear")
LEVELS = ("demanding", "everyday")

_DATA = json.loads(Path(__file__).with_name("pick_words.json").read_text(encoding="utf-8"))
_LISTS = {name: frozenset(" ".join(entry["words"]).split()) for name, entry in _DATA["lists"].items()}
_TOPICS = {name: frozenset(" ".join(words).split()) for name, words in _DATA["topics"].items()}
TOPICS = tuple(_TOPICS)
# ASCII, because the same patterns run in JavaScript, where \b and \d only know ASCII
_NOT_CODE, _PHRASES, _LIMIT, _SMALL = (
    re.compile(_DATA["patterns"][name], re.ASCII) for name in ("not_code", "phrases", "limit", "small"))
_TOKEN = re.compile(r"[^\W_](?:[^\W_]|[+#.])*")


@dataclass(frozen=True)
class Reading:
    """What the words say. ``kind`` is one of KINDS; "unclear" gets the general figures and says so."""

    kind: str
    level: Optional[str] = None   # one of LEVELS, a rule of thumb about how costly a wrong answer is
    topic: Optional[str] = None   # one of TOPICS, when a public board covers the work
    because: Tuple[str, ...] = ()
    asked: Optional[str] = None
    has_limit: bool = False       # a price or score limit in plain words, which is not applied

    def without_words(self) -> "Reading":
        """The same reading without the words themselves: all that the answer depends on."""
        return replace(self, asked=None, because=())


def _unique(words: List[str]) -> Tuple[str, ...]:
    return tuple(dict.fromkeys(words))


def read_words(text: str) -> Reading:
    """The kind of work `text` names. No words at all mean coding, as in the npm command."""
    # Control characters would let pasted text repaint a terminal that prints the answer
    asked = " ".join("".join(" " if unicodedata.category(c) in ("Cc", "Cf") else c for c in text).split())
    lower = asked.lower()
    has_limit = bool(_LIMIT.search(lower))

    def reading(kind, because=(), level=None, topic=None) -> Reading:
        return Reading(kind, level, topic, _unique(list(because)), asked or None, has_limit)

    # One kind alone: "small business website" is about the business, "3d blog post" still has to be read
    if not lower or lower == "coding":
        return reading("coding")
    if lower in ("general", "3d"):
        return reading(lower)
    if _SMALL.search(lower):
        return reading("small")
    first = lower.split()[0]
    if first in ("coding", "general"):
        return reading(first, [first])

    rest = _NOT_CODE.sub(" ", lower)
    tokens = [t.rstrip(".") for t in _TOKEN.findall(rest)]

    def named(*lists: str) -> List[str]:
        return [t for t in tokens if any(t in _LISTS[name] for name in lists)]

    solid = named("three_d")
    code = [m.group(0) for m in _PHRASES.finditer(rest)] + named("code")
    if named("build"):
        code += named("built")
    if named("parts"):
        code += named("tools")
    other = named("other")

    if solid and not code and not other:
        return reading("3d", solid)
    if code and not other:
        return reading("coding", code)
    topic = next((name for name, words in _TOPICS.items() if words.intersection(tokens)), None)
    if code or solid:
        # Words for code too, or for 3D: it isn't clear which work this is, so nothing more is read into it
        return reading("unclear", code + other, topic=topic)
    if named("media") and named("make") and not named("text_about"):
        return reading("media", named("media"))
    level = "demanding" if named("demanding") else "everyday" if named("everyday") else None
    return reading("general" if other else "unclear", other, level, topic)
