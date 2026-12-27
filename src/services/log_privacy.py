"""What the activity log holds: what happened, not the network address of who called.

* ``quiet_http_clients``: the HTTP client library logs one line for every request it makes, at INFO. Those
  lines add nothing to our own, so only its warnings are kept.
* ``AccessLogFilter``: the web server's access lines keep the method, path and status, with ``-`` where the
  caller's address would be. The words asked with ``GET /pick?task=...`` are left out too (v1.120.0).
* ``caller_tag``: lets the log show that several refused requests came from one caller without saying which
  address it was. The tag is keyed with a random value that exists only in this process, so it cannot be
  turned back into an address and changes with every restart.
"""
import hashlib
import hmac
import logging
import secrets
from typing import Optional

_TAG_KEY = secrets.token_bytes(32)


def caller_tag(address: Optional[str]) -> str:
    return hmac.new(_TAG_KEY, (address or "unknown").encode("utf-8"), hashlib.sha256).hexdigest()[:8]


class AccessLogFilter(logging.Filter):
    """uvicorn.access records carry (client address, method, path, HTTP version, status)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and len(record.args) == 5:
            method, path, *rest = record.args[1:]
            if str(path).startswith("/pick?"):
                path = "/pick"
            record.args = ("-", method, path, *rest)
        return True


def quiet_http_clients() -> None:
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


def configure_log_privacy() -> None:
    """Call once, after logging is configured. Safe to call again."""
    quiet_http_clients()
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, AccessLogFilter) for f in access.filters):
        access.addFilter(AccessLogFilter())
