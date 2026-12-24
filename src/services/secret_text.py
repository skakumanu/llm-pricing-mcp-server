"""Take keys and passwords out of chat text.

``redact_secrets`` replaces them with ``[redacted]``. The pricing chat applies it to every message
before the language model reads it, and ``redact_for_storage`` to every turn before it is kept.
The support chat uses ``redact_secrets`` on top of its own, stricter rules.

Three kinds of rule, from the most to the least certain:

1. known shapes: provider key prefixes, signed web tokens, private key blocks, ``user:password@`` in an address;
2. labels: ``password: ...``, ``api key = ...``, ``Bearer ...``;
3. long random-looking strings of 32 characters or more. Model names can be that long
   (``deepseek-r1-distill-qwen-32b-...``), so a string made only of words and version numbers is kept.

Web addresses are left alone by rule 3 when a message goes to the model, because a price alert needs the
exact address. They are covered when a turn is stored.
"""
import re
from typing import Any, Callable, List

from src.services.pricing_alerts import redact_alert_tokens

REDACTED = "[redacted]"

_KNOWN_SHAPES = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|\Z)",
               re.DOTALL),
    re.compile(r"(?<![A-Za-z0-9])eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]*)?"),   # signed web token
    re.compile(r"(?<![A-Za-z0-9])(?:sk|pk|rk)[-_][A-Za-z0-9_-]{16,}"),           # OpenAI, Anthropic, OpenRouter, Stripe
    re.compile(r"(?<![A-Za-z0-9])whsec_[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])"),
    re.compile(r"(?<![A-Za-z0-9])AIza[A-Za-z0-9_-]{30,}"),                       # Google
    re.compile(r"(?<![A-Za-z0-9])(?:gsk|hf|r8|fw|nvapi|xai|pplx|csk|tgp|glpat|dop|npm)[-_][A-Za-z0-9_-]{20,}"),
    re.compile(r"(?<![A-Za-z0-9])dapi[a-f0-9]{32}(?:-\d+)?"),                    # Databricks
    re.compile(r"(?<![A-Za-z0-9])(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"),
    re.compile(r"(?<![A-Za-z0-9])xox[a-z]-[A-Za-z0-9-]{10,}"),
)

# https://name:password@host -> the password only.
_ADDRESS_PASSWORD_RE = re.compile(r"(?P<head>[a-z][a-z0-9+.-]{1,20}://[^\s/:@]{0,200}:)[^\s/@]{1,200}(?=@)", re.IGNORECASE)

_PASSWORD_LABEL = r"pass(?:word|wd|phrase|code)|pwd"
_KEY_LABEL = (r"(?:api|access|secret|private|service|account|auth|subscription|client)[ _-]?(?:access[ _-]?)?"
              r"(?:key|token|secret)s?|secret|credentials?")
_QUOTE = r"[\"'`]?"
_SET = rf"{_QUOTE}\s{{0,5}}(?:=>|:=|[:=])\s{{0,5}}{_QUOTE}"
_SET_OR_IS = rf"{_QUOTE}\s{{0,5}}(?:=>|:=|[:=]|\bis\b:?)\s{{0,5}}{_QUOTE}"
_VALUE = r"(?P<value>[^\s\"'`,;<>]{%d,})"
_START = r"(?<![A-Za-z0-9])"  # DB_PASSWORD and x-api-key count: the label may follow _ or -

# "password: x", "password = x" and "password is x", unless x is a word that only talks about the password.
_PASSWORD_SET_RE = re.compile(rf"{_START}(?P<head>(?:{_PASSWORD_LABEL}){_SET})" + _VALUE % 3, re.IGNORECASE)
_PASSWORD_IS_RE = re.compile(
    rf"\b(?P<head>(?:{_PASSWORD_LABEL})\s{{1,5}}(?:is|was)\s{{0,5}}:?\s{{0,5}}{_QUOTE})" + _VALUE % 3, re.IGNORECASE)
_NOT_A_PASSWORD = frozenset(
    "a also always an and any at being can changed compromised correct different do does encrypted expired "
    "fine for forgotten good hashed hidden how i ignored in incorrect invalid it kept leaked long lost "
    "missing my needed never no not ok okay old on only optional required reset safe saved secret secure set "
    "short still stored strong that the there this to too unknown used valid weak what when where who why "
    "working wrong your".split())

# A labelled key needs a value that looks like one, so "api key: optional", "cost_per_input_token = 1e-06" and
# "api_key = load_key(name)" stay readable. After a bare "key" or "token" the value may also be a model name.
_KEY_SET_RE = re.compile(rf"{_START}(?P<head>(?:{_KEY_LABEL}){_SET_OR_IS})" + _VALUE % 8, re.IGNORECASE)
_BARE_KEY_RE = re.compile(rf"{_START}(?P<head>(?:key|token){_SET_OR_IS})" + _VALUE % 16, re.IGNORECASE)
_NUMBER_RE = re.compile(r"[$€£]?[0-9][0-9.,_]*(?:e[-+]?[0-9]+)?%?\Z", re.IGNORECASE)
_CODE_RE = re.compile(r"(?:\$\{?[A-Za-z_]\w*\}?|[A-Z][A-Z_]*|[A-Za-z_][\w.-]*\(.*|\(.*|[A-Za-z_]+(?:\.[A-Za-z_]+)+\)?)\Z")
_BEARER_RE = re.compile(r"\b(?P<head>(?:bearer|basic)\s{1,5})(?P<value>[A-Za-z0-9._~+/=-]{12,})", re.IGNORECASE)

_ADDRESS_RE = re.compile(r"\bhttps?://[^\s\"'`<>]+", re.IGNORECASE)
_LONG_RE = re.compile(r"(?<![A-Za-z0-9_+/-])[A-Za-z0-9_+/-]{32,}(?![A-Za-z0-9_+/-])")
_LONG_IN_ADDRESS_RE = re.compile(r"(?<![A-Za-z0-9_-])[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])")
# One piece of a model name, between separators: a plain or capitalised word, a word and its version
# (qwen2, Sao10K), a number, or a short mix such as 405b, v3p1 or 8x22B.
_NAME_PIECE_RE = re.compile(
    r"(?:(?:[A-Z]{0,4}[a-z]{2,})+(?:[A-Z]{0,4}|[0-9]{1,3}[A-Za-z]?)|[A-Z]+|[0-9]{1,8}|[A-Z]?[a-z0-9]{1,8}|[A-Z0-9]{1,8}"
    r"|[A-Za-z0-9]{1,5})\Z")
_GROUPED_HEX_RE = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)  # a generated id or key


def _has_digit_and_letter(value: str) -> bool:
    return any(c.isdigit() for c in value) and any(c.isalpha() for c in value)


def _looks_like_a_name(token: str) -> bool:
    if _GROUPED_HEX_RE.fullmatch(token):
        return False
    pieces = [p for p in re.split(r"[-_+/.:]+", token) if p]  # none at all: a ruled line
    if len(pieces) == 1:
        return token.isalpha() and token.islower()
    return all(_NAME_PIECE_RE.match(p) for p in pieces)


def _long(match: "re.Match[str]") -> str:
    token = match.group(0)
    return token if _looks_like_a_name(token) else REDACTED


def _labelled_key(match: "re.Match[str]") -> str:
    value = match.group("value")
    if value.startswith("[redacted") or _NUMBER_RE.match(value) or _CODE_RE.match(value):
        return match.group(0)
    if not (_has_digit_and_letter(value) or len(value) >= 20):
        return match.group(0)
    return match.group("head") + REDACTED


def _bare_key(match: "re.Match[str]") -> str:
    return match.group(0) if _looks_like_a_name(match.group("value").strip("().?!")) else _labelled_key(match)


def _labelled_password(match: "re.Match[str]") -> str:
    value = match.group("value")
    if value.startswith("[redacted") or value.strip(".!?()").lower() in _NOT_A_PASSWORD:
        return match.group(0)
    return match.group("head") + REDACTED


def redact_secrets(text: Any) -> Any:
    """Known key shapes and labelled keys or passwords become ``[redacted]``. Non-string input is unchanged."""
    if not isinstance(text, str):
        return text
    out = text
    for rx in _KNOWN_SHAPES:
        out = rx.sub(REDACTED, out)
    out = _ADDRESS_PASSWORD_RE.sub(lambda m: m.group("head") + REDACTED, out)
    out = _BEARER_RE.sub(_labelled_key, out)
    out = _PASSWORD_SET_RE.sub(_labelled_password, out)
    out = _PASSWORD_IS_RE.sub(_labelled_password, out)
    out = _KEY_SET_RE.sub(_labelled_key, out)
    return _BARE_KEY_RE.sub(_bare_key, out)


def _outside_addresses(text: str, change: Callable[[str], str], change_address: Callable[[str], str]) -> str:
    parts: List[str] = []
    end = 0
    for m in _ADDRESS_RE.finditer(text):
        parts += [change(text[end:m.start()]), change_address(m.group(0))]
        end = m.end()
    return "".join(parts + [change(text[end:])])


def redact_for_model(text: Any) -> Any:
    """What the pricing chat's model may read: no keys or passwords.

    Two things stay, because the model needs them exactly to do what was asked: an ``alert_token`` this
    service issued, and the path of a web address (a price alert is sent to it).
    """
    if not isinstance(text, str):
        return text

    def _keep_alert_token(m: "re.Match[str]") -> str:
        return m.group(0) if redact_alert_tokens(m.group(0)) != m.group(0) else _long(m)

    return _outside_addresses(redact_secrets(text), lambda t: _LONG_RE.sub(_keep_alert_token, t), lambda a: a)


def redact_for_storage(text: Any) -> Any:
    """What a stored pricing chat turn or a log line may hold: also no alert token and no secret in an address."""
    if not isinstance(text, str):
        return text
    return _outside_addresses(redact_alert_tokens(redact_secrets(text)), lambda t: _LONG_RE.sub(_long, t),
                              lambda a: _LONG_IN_ADDRESS_RE.sub(_long, a))
