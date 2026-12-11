"""Credential and token helpers (managed identity in Azure, developer login locally)."""
from __future__ import annotations

import threading
import time
from functools import lru_cache

from azure.identity import DefaultAzureCredential


@lru_cache(maxsize=1)
def credential() -> DefaultAzureCredential:
    # AZURE_CLIENT_ID selects the user-assigned managed identity inside Container Apps.
    return DefaultAzureCredential(exclude_interactive_browser_credential=True)


_tokens: dict[str, tuple[str, float]] = {}
_lock = threading.Lock()


def bearer(scope: str) -> str:
    """Return a cached bearer token for ``scope``, refreshing five minutes before expiry."""
    with _lock:
        cached = _tokens.get(scope)
        if cached and cached[1] - 300 > time.time():
            return cached[0]
        access = credential().get_token(scope)
        _tokens[scope] = (access.token, float(access.expires_on))
        return access.token
