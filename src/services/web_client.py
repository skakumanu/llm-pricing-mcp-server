"""Short-lived clients for reading other sites, with one shared set of security certificates (v1.122.2)."""
import ssl
from functools import lru_cache

import httpx


@lru_cache(maxsize=1)
def _certificates() -> ssl.SSLContext:
    """Loaded once and reused by every client."""
    return httpx.create_ssl_context()


def web_client(timeout: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, verify=_certificates())
