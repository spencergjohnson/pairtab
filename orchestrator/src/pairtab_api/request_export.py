from __future__ import annotations

import json
import re
import time
from typing import Any
from urllib.parse import urlparse

from pairtab_api.landing import url_origin

# Hop-by-hop headers that a client must not resend.
_HOP_BY_HOP_HEADERS = frozenset(
    {
        "host",
        "content-length",
        "connection",
        "transfer-encoding",
        "keep-alive",
        "proxy-connection",
        "te",
        "trailer",
        "upgrade",
    }
)
# Headers bound to the cookie jar / session.
_SESSION_BOUND_HEADERS = frozenset(
    {"cookie", "x-csrftoken", "x-xsrf-token", "x-csrf-token"}
)
_CSRF_HEADERS = _SESSION_BOUND_HEADERS - {"cookie"}
# Per-request id headers that should not be resent verbatim.
_EPHEMERAL_HEADER_RE = re.compile(r"^(x-request-id|x-correlation-id)$", re.IGNORECASE)
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)
_MS_TS_RE = re.compile(r"^\d{13}$")


def header(headers: Any, name: str) -> str:
    if not isinstance(headers, dict):
        return ""
    want = name.lower()
    for k, v in headers.items():
        if str(k).lower() == want and v is not None:
            return str(v)
    return ""


def sanitize_http_headers(headers: Any) -> dict[str, str]:
    # CDP pseudo-headers are rejected by HTTP/1 clients.
    return {
        str(k): str(v)
        for k, v in dict(headers or {}).items()
        if v is not None
        and str(k)
        and not str(k).startswith(":")
        and str(k).lower() not in _HOP_BY_HOP_HEADERS
    }


def _classify_headers(
    headers: dict[str, Any],
) -> tuple[list[str], list[str], list[str]]:
    session_bound: list[str] = []
    ephemeral: list[str] = []
    stable: list[str] = []
    for name, value in (headers or {}).items():
        low, value = str(name).lower(), "" if value is None else str(value)
        if low in _SESSION_BOUND_HEADERS:
            session_bound.append(name)
        # A uuid or timestamp value only counts on custom x- headers.
        elif _EPHEMERAL_HEADER_RE.match(low) or (
            low.startswith("x-") and (_UUID_RE.match(value) or _MS_TS_RE.match(value))
        ):
            ephemeral.append(name)
        else:
            stable.append(name)
    return session_bound, ephemeral, stable


def _body_ephemeral_paths(post_data: str | None) -> list[str]:
    try:
        body = json.loads(post_data or "")
    except (TypeError, ValueError):
        return []
    paths: list[str] = []

    def walk(obj: Any, path: str) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                p = f"{path}.{k}" if path else k
                key = k.lower()
                if (
                    isinstance(v, str)
                    and (key in {"requestid", "clientmutationid"} or _UUID_RE.match(v))
                    and (key.endswith("id") or "request" in key)
                ):
                    paths.append(p)
                walk(v, p)
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                walk(v, f"{path}[{i}]")

    walk(body, "")
    return paths


def cookie_matches_url(cookie: dict[str, Any], url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    domain = str(cookie.get("domain") or "").lstrip(".").lower()
    if not domain or not host or not (host == domain or host.endswith("." + domain)):
        return False
    return (parsed.path or "/").startswith(str(cookie.get("path") or "/"))


def parse_cookie_header(header: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for part in (header or "").split(";"):
        name, eq, value = part.strip().partition("=")
        if eq and name.strip():
            out.append({"name": name.strip(), "value": value, "domain": "", "path": ""})
    return out


def enrich_request_headers_from_jar(
    request: dict[str, Any], cookies: list[Any]
) -> dict[str, Any]:
    out = dict(request)
    headers = {
        str(k): "" if v is None else str(v)
        for k, v in (out.get("headers") or {}).items()
    }
    jar = [c for c in cookies or [] if isinstance(c, dict) and c.get("name")]
    by_name = {c["name"]: c for c in jar}
    csrf = next(
        (
            str(by_name[k].get("value") or "")
            for k in ("csrftoken", "csrf_token", "XSRF-TOKEN")
            if k in by_name
        ),
        "",
    )
    if csrf:
        for hk in headers:
            if hk.lower() in _CSRF_HEADERS:
                headers[hk] = csrf
        if not header(headers, "x-csrftoken"):
            headers["x-csrftoken"] = csrf
    if not header(headers, "cookie"):
        matching = sorted(
            (c for c in jar if cookie_matches_url(c, out.get("url") or "")),
            key=lambda c: str(c["name"]),
        )
        if matching:
            headers["Cookie"] = "; ".join(
                f"{c['name']}={'' if c.get('value') is None else c['value']}"
                for c in matching
            )
    out["headers"] = headers
    return out


def derive_page_url(request: dict[str, Any]) -> str:
    page: str = (request.get("page_url") or "").strip()
    if page:
        return page
    origin = url_origin(request.get("url") or "")
    return f"{origin}/" if origin else ""


def collapse_slash_before_query(s: str) -> str:
    return (s or "").replace("/?", "?")


def build_request_export(
    request: dict[str, Any],
    *,
    proxy: str | None = None,
    profile: str | None = None,
    browser_id: int | None = None,
    cookies: list[Any] | None = None,
) -> dict[str, Any]:
    work = dict(request)
    if cookies and not header(work.get("headers"), "cookie"):
        work = enrich_request_headers_from_jar(work, cookies)
    method = (work.get("method") or "GET").upper()
    url = work.get("url") or ""
    headers = sanitize_http_headers(work.get("headers") or {})
    post_data = work.get("post_data")
    session_bound, ephemeral, stable = _classify_headers(headers)
    proxy = (proxy or "").strip() or None
    proxies = {"http": proxy, "https": proxy} if proxy else None
    template = {
        "version": 1,
        "request": {
            "method": method,
            "url": url,
            "headers": headers,
            "post_data": post_data,
        },
        "page_url": derive_page_url(work) or None,
        "classification": {
            "session_bound_headers": session_bound,
            "ephemeral_headers": ephemeral,
            "stable_headers": stable,
            "ephemeral_body_paths": _body_ephemeral_paths(post_data),
            "policy": (
                "Refresh session_bound headers (Cookie/CSRF) from the live jar and "
                "drop ephemeral headers. On auth failure, re-capture."
            ),
        },
        "proxy": proxy,
        "proxies": proxies,
        "profile": profile,
        "browser_id": browser_id,
        "captured_at": work.get("wall_time") or time.time(),
        "status": work.get("status"),
        "resource_type": work.get("resource_type"),
        "request_id": work.get("request_id"),
    }
    return {
        "request_id": work.get("request_id"),
        "method": method,
        "url": url,
        "page_url": (work.get("page_url") or "").strip() or None,
        "proxy": proxy,
        "proxies": proxies,
        "profile": profile,
        "browser_id": browser_id,
        "template": template,
        "content": template,
    }
