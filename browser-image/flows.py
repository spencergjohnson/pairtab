# Written only while the recording flag file exists.

from __future__ import annotations

import base64
import json
import os
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from mitmproxy import http

PATH = os.environ.get("PAIRTAB_FLOWS", "/pairtab/flows.jsonl")
RECORDING_FLAG = os.path.join(os.path.dirname(PATH), "recording")
# Larger bodies are left out (the row says so) to keep the file and memory bounded.
MAX_BODY_BYTES = 32 * 1024 * 1024

_DEST_TYPES = {
    "document": "Document",
    "iframe": "Document",
    "frame": "Document",
    "script": "Script",
    "worker": "Script",
    "sharedworker": "Script",
    "serviceworker": "Script",
    "style": "Stylesheet",
    "image": "Image",
    "font": "Font",
    "audio": "Media",
    "video": "Media",
    "track": "Media",
    "manifest": "Manifest",
    "report": "Ping",
}


def _headers(h: http.Headers) -> dict[str, str]:
    return {k: "\n".join(h.get_all(k)) for k in h}


def _body(msg: http.Message | None) -> tuple[str, bool]:
    if msg is None:
        return "", False
    try:
        raw = msg.get_content(strict=False) or b""
    except Exception:  # noqa: BLE001
        raw = msg.raw_content or b""
    if len(raw) > MAX_BODY_BYTES:
        return "", False
    try:
        return raw.decode("utf-8"), False
    except UnicodeDecodeError:
        return base64.b64encode(raw).decode("ascii"), True


def resource_type(req: http.Request) -> str:
    dest = (req.headers.get("sec-fetch-dest") or "").lower()
    if dest in _DEST_TYPES:
        return _DEST_TYPES[dest]
    if dest == "empty":
        return (
            "WebSocket"
            if req.headers.get("upgrade", "").lower() == "websocket"
            else "Fetch"
        )
    return "Other"


def _too_big(msg: http.Message | None) -> bool:
    return msg is not None and len(msg.raw_content or b"") > MAX_BODY_BYTES


def _write(flow: http.HTTPFlow, **extra: Any) -> None:
    if not os.path.exists(RECORDING_FLAG):
        return
    req, resp = flow.request, flow.response
    post, post_b64 = _body(req)
    body, body_b64 = _body(resp)
    row = {
        "ts": req.timestamp_start,
        "ts_response": resp.timestamp_start if resp is not None else None,
        "ts_end": resp.timestamp_end if resp is not None else None,
        "method": req.method,
        "url": req.pretty_url,
        "resource_type": resource_type(req),
        "http_version": req.http_version,
        "remote_ip": (flow.server_conn.peername or [None])[0],
        "status": resp.status_code if resp is not None else None,
        "status_text": resp.reason if resp is not None else None,
        "mime_type": (resp.headers.get("content-type") or "")
        if resp is not None
        else "",
        "request_headers": _headers(req.headers),
        "response_headers": _headers(resp.headers) if resp is not None else {},
        "request_body": "" if post_b64 else post,
        "response_body": body,
        "response_body_base64": body_b64,
        "response_body_truncated": _too_big(resp),
        **extra,
    }
    with open(PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def response(flow: http.HTTPFlow) -> None:
    _write(flow)


def error(flow: http.HTTPFlow) -> None:
    _write(flow, error=str(flow.error.msg if flow.error else "error"))
