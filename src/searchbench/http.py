"""Small resilient HTTP helper with bearer auth, 429/5xx/connection retry and OData paging."""
from __future__ import annotations

import email.utils
import logging
import time
from typing import Any, Iterator

import requests

from .identity import bearer

log = logging.getLogger(__name__)
_session = requests.Session()
_RETRY = {429, 500, 502, 503, 504}


class HttpError(RuntimeError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def _retry_after(value: str | None, attempt: int) -> float:
    default = min(2 ** attempt, 60)
    if not value:
        return default
    try:
        return max(0.0, float(value))
    except ValueError:
        try:  # HTTP-date form
            return max(0.0, email.utils.parsedate_to_datetime(value).timestamp() - time.time())
        except (TypeError, ValueError):
            return default


def call(method: str, url: str, scope: str | None, *, params=None, json=None, headers=None,
         max_retries: int = 8, raw: bool = False, ok404: bool = False, token: str | None = None) -> Any:
    """``scope`` selects an app token from the managed identity; ``token`` sends a caller-supplied
    (e.g. delegated persona) token instead."""
    for attempt in range(max_retries + 1):
        hdrs = {"Authorization": f"Bearer {token or bearer(scope)}", "Accept": "application/json"}
        hdrs.update(headers or {})
        try:
            resp = _session.request(method, url, params=params, json=json, headers=hdrs, timeout=120)
        except (requests.ConnectionError, requests.Timeout) as exc:
            if attempt >= max_retries:
                raise HttpError(f"{method} {url}: {exc}") from exc
            time.sleep(min(2 ** attempt, 60))
            continue
        if resp.status_code in _RETRY and attempt < max_retries:
            wait = _retry_after(resp.headers.get("Retry-After"), attempt)
            log.debug("retry %s %s in %.1fs (%s)", method, url, wait, resp.status_code)
            time.sleep(wait)
            continue
        if ok404 and resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            raise HttpError(f"{method} {url} -> {resp.status_code}: {resp.text[:500]}", resp.status_code)
        if raw:
            return resp
        return resp.json() if resp.content else {}
    raise HttpError(f"{method} {url}: retries exhausted")


def paged(url: str, scope: str | None, *, params=None, headers=None, token: str | None = None,
          on_last_page=None) -> Iterator[dict]:
    """Iterate ``value`` items across @odata.nextLink pages (Graph and SharePoint REST).
    ``on_last_page`` receives the final page (used to capture @odata.deltaLink)."""
    next_url, next_params = url, params
    while next_url:
        page = call("GET", next_url, scope, params=next_params, headers=headers, token=token)
        yield from page.get("value", [])
        next_url = page.get("@odata.nextLink") or page.get("odata.nextLink")
        next_params = None
        if not next_url and on_last_page:
            on_last_page(page)
