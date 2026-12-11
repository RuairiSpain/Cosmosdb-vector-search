"""Small resilient HTTP helper with bearer auth, 429/5xx retry and OData paging."""
from __future__ import annotations

import logging
import time
from typing import Any, Iterator

import requests

from .identity import bearer

log = logging.getLogger(__name__)
_session = requests.Session()
_RETRY = {429, 500, 502, 503, 504}


def call(method: str, url: str, scope: str, *, params=None, json=None, headers=None,
         max_retries: int = 8, raw: bool = False, ok404: bool = False) -> Any:
    hdrs = {"Authorization": f"Bearer {bearer(scope)}", "Accept": "application/json"}
    hdrs.update(headers or {})
    for attempt in range(max_retries + 1):
        resp = _session.request(method, url, params=params, json=json, headers=hdrs, timeout=120)
        if resp.status_code in _RETRY and attempt < max_retries:
            wait = float(resp.headers.get("Retry-After", min(2 ** attempt, 60)))
            log.debug("retry %s %s in %.1fs (%s)", method, url, wait, resp.status_code)
            time.sleep(wait)
            continue
        if ok404 and resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            raise RuntimeError(f"{method} {url} -> {resp.status_code}: {resp.text[:500]}")
        if raw:
            return resp
        return resp.json() if resp.content else {}
    raise RuntimeError(f"{method} {url}: retries exhausted")


def paged(url: str, scope: str, *, params=None, headers=None) -> Iterator[dict]:
    """Iterate `value` items across @odata.nextLink pages (Graph and SharePoint REST)."""
    next_url, next_params = url, params
    while next_url:
        page = call("GET", next_url, scope, params=next_params, headers=headers)
        yield from page.get("value", [])
        next_url = page.get("@odata.nextLink") or page.get("odata.nextLink")
        next_params = None
