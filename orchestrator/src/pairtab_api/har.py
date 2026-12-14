# No redaction.

from __future__ import annotations

import datetime
from collections.abc import Iterable
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from pairtab_api.request_export import header, parse_cookie_header

CREATOR = {"name": "Pairtab", "version": "1"}


def _iso(ts: Any) -> str:
    try:
        t = float(ts)
    except (TypeError, ValueError):
        t = 0.0
    dt = datetime.datetime.fromtimestamp(t, tz=datetime.UTC)
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _header_list(headers: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    if not isinstance(headers, dict):
        return out
    for name, value in headers.items():
        if value is None:
            continue
        for part in str(value).split("\n"):
            out.append({"name": str(name), "value": part})
    return out


def _request_cookies(entry: dict[str, Any]) -> list[dict[str, Any]]:
    sent = entry.get("cookies_sent")
    if isinstance(sent, list) and sent:
        return [
            {"name": str(c.get("name") or ""), "value": str(c.get("value") or "")}
            for c in sent
            if isinstance(c, dict)
        ]
    return [
        {"name": c["name"], "value": c["value"]}
        for c in parse_cookie_header(header(entry.get("headers"), "cookie"))
    ]


def _response_cookies(entry: dict[str, Any]) -> list[dict[str, Any]]:
    raw = header(entry.get("response_headers"), "set-cookie")
    out = []
    for line in raw.split("\n"):
        line = line.strip()
        if not line or "=" not in line:
            continue
        first, *attrs = [p.strip() for p in line.split(";")]
        name, value = first.split("=", 1)
        cookie: dict[str, Any] = {"name": name.strip(), "value": value.strip()}
        for attr in attrs:
            key, _, val = attr.partition("=")
            k = key.strip().lower()
            if k == "path":
                cookie["path"] = val
            elif k == "domain":
                cookie["domain"] = val
            elif k == "expires":
                cookie["expires"] = val
            elif k == "httponly":
                cookie["httpOnly"] = True
            elif k == "secure":
                cookie["secure"] = True
            elif k == "samesite":
                cookie["sameSite"] = val
        out.append(cookie)
    return out


def _http_version(entry: dict[str, Any]) -> str:
    proto = str(entry.get("protocol") or "").lower()
    if proto in ("h2", "http/2", "http/2.0"):
        return "HTTP/2"
    if proto in ("h3", "http/3", "quic"):
        return "HTTP/3"
    if proto.startswith("http/"):
        return proto.upper()
    headers = entry.get("headers")
    if isinstance(headers, dict) and any(str(k).startswith(":") for k in headers):
        return "HTTP/2"
    return "HTTP/1.1"


def _post_data(entry: dict[str, Any]) -> dict[str, Any] | None:
    body = entry.get("post_data")
    if not isinstance(body, str) or body == "":
        return None
    mime = header(entry.get("headers"), "content-type") or "application/octet-stream"
    out: dict[str, Any] = {"mimeType": mime, "text": body}
    if mime.lower().startswith("application/x-www-form-urlencoded"):
        out["params"] = [
            {"name": k, "value": v} for k, v in parse_qsl(body, keep_blank_values=True)
        ]
    return out


def _content(entry: dict[str, Any]) -> dict[str, Any]:
    mime = (
        str(entry.get("mime_type") or "")
        or header(entry.get("response_headers"), "content-type")
        or "x-unknown"
    )
    body = entry.get("response_body")
    content: dict[str, Any] = {"size": 0, "mimeType": mime}
    if isinstance(body, str):
        content["text"] = body
        if entry.get("response_body_base64"):
            content["encoding"] = "base64"
            content["size"] = (len(body) * 3) // 4 - body[-2:].count("=")
        else:
            content["size"] = len(body.encode("utf-8", "replace"))
    if entry.get("response_body_truncated"):
        content["comment"] = "body truncated at capture"
    return content


def _elapsed_ms(start: Any, end: Any) -> float:
    try:
        ms = (float(end) - float(start)) * 1000.0
    except (TypeError, ValueError):
        return 0.0
    return round(ms, 3) if ms > 0 else 0.0


def har_entry(entry: dict[str, Any], pageref: str | None = None) -> dict[str, Any]:
    url = str(entry.get("url") or "")
    started = entry.get("wall_time")
    wait = _elapsed_ms(started, entry.get("response_wall_time"))
    receive = _elapsed_ms(
        entry.get("response_wall_time"), entry.get("finished_wall_time")
    )
    post = _post_data(entry)
    req_headers = entry.get("headers") or {}
    resp_headers = entry.get("response_headers") or {}
    status = entry.get("status")
    request: dict[str, Any] = {
        "method": str(entry.get("method") or "GET"),
        "url": url,
        "httpVersion": _http_version(entry),
        "cookies": _request_cookies(entry),
        "headers": _header_list(req_headers),
        "queryString": [
            {"name": k, "value": v}
            for k, v in parse_qsl(urlsplit(url).query, keep_blank_values=True)
        ],
        "headersSize": -1,
        "bodySize": len(post["text"].encode("utf-8", "replace")) if post else 0,
    }
    out: dict[str, Any] = {
        "startedDateTime": _iso(started),
        "time": round(wait + receive, 3),
        "request": request,
        "response": {
            "status": int(status) if isinstance(status, (int, float)) else 0,
            "statusText": str(entry.get("status_text") or ""),
            "httpVersion": _http_version(entry),
            "cookies": _response_cookies(entry),
            "headers": _header_list(resp_headers),
            "content": _content(entry),
            "redirectURL": header(resp_headers, "location"),
            "headersSize": -1,
            "bodySize": -1,
        },
        "cache": {},
        "timings": {
            "blocked": -1,
            "dns": -1,
            "connect": -1,
            "ssl": -1,
            "send": 0,
            "wait": wait,
            "receive": receive,
        },
        "_requestId": entry.get("request_id"),
        "_resourceType": str(entry.get("resource_type") or "").lower() or None,
    }
    if post:
        request["postData"] = post
    if pageref:
        out["pageref"] = pageref
    if entry.get("remote_ip"):
        out["serverIPAddress"] = str(entry["remote_ip"])
    if entry.get("error_text"):
        out["_error"] = entry["error_text"]
    return out


def build_har(
    entries: Iterable[Any],
    *,
    comment: str = "",
) -> dict[str, Any]:
    rows = [
        e for e in entries if isinstance(e, dict) and str(e.get("url") or "").strip()
    ]
    rows.sort(key=lambda e: float(e.get("wall_time") or 0))
    pages: list[dict[str, Any]] = []
    page_ids: dict[str, str] = {}
    har_entries = []
    for e in rows:
        page_url = str(e.get("page_url") or "").strip()
        ref = None
        if page_url:
            ref = page_ids.get(page_url)
            if ref is None:
                ref = f"page_{len(pages) + 1}"
                page_ids[page_url] = ref
                pages.append(
                    {
                        "startedDateTime": _iso(e.get("wall_time")),
                        "id": ref,
                        "title": page_url,
                        "pageTimings": {"onContentLoad": -1, "onLoad": -1},
                    }
                )
        har_entries.append(har_entry(e, ref))
    log: dict[str, Any] = {
        "version": "1.2",
        "creator": dict(CREATOR),
        "pages": pages,
        "entries": har_entries,
    }
    if comment:
        log["comment"] = comment
    return {"log": log}
