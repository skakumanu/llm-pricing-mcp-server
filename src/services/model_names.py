"""Recognise one model behind the different names its hosts give it.

``claude-opus-5-5`` is sold as ``databricks-claude-opus-5-5``, ``us.anthropic.claude-opus-5-5-v1:0``
and so on. The hand-maintained tables (quality scores, access) list the maker's own name once and
use these helpers to find it.
"""
import re

# What may sit in front of a listed name: a host path ("cohere/", "@cf/mistral/"), dotted
# vendors ("us.anthropic.") and the two hosts that glue their own name on with a hyphen.
_NAME_PREFIX = re.compile(r"^(?:.*/)?(?:[a-z]+\.)*(?:databricks-)?(?:meta-)?")
# What may follow it: a date, a revision, or a serving variant of the same model. Anything
# else ("gpt-4.1", "command-a", "o1-pro") names a different model.
_NAME_SUFFIX = re.compile(
    r"(?:[-@:](?:\d{4}-\d{2}-\d{2}|\d{2}-\d{4}|\d{3,8}|v\d+(?:[.:]\d+)*|instruct|turbo|preview|latest))*"
)


def strip_host(name: str) -> str:
    """The model's own name, lowercased, without the host or vendor in front of it."""
    key = name.lower()
    return key[_NAME_PREFIX.match(key).end():]


def names_same_model(own_name: str, listed: str) -> bool:
    """Whether ``own_name`` (from ``strip_host``) is ``listed`` or a dated, revised or served variant."""
    return own_name.startswith(listed) and _NAME_SUFFIX.fullmatch(own_name, len(listed)) is not None
