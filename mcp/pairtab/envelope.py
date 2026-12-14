from __future__ import annotations

from typing import Any

BODY_CAP = 8000
_ROW_KEYS = ("request_id", "method", "url", "status", "resource_type", "page_url")


def envelope(
    *,
    url: str,
    status: Any,
    body: str,
    requests: list[dict[str, Any]],
    headers: Any = None,
) -> dict[str, Any]:
    return {
        "url": url,
        "status": status,
        "headers": dict(headers or {}),
        "body": body[:BODY_CAP],
        "requests": requests,
    }


def _row(n: int, row: dict[str, Any]) -> dict[str, Any]:
    return {
        "n": n,
        **{k: row.get(k) or "" for k in _ROW_KEYS},
        "status": row.get("status"),
    }


def index_capture(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [_row(i, row) for i, row in enumerate(rows, start=1)]


def detail_envelope(detail: dict[str, Any]) -> dict[str, Any]:
    one = _row(1, detail)
    return envelope(
        url=one["url"],
        status=one["status"],
        body=str(detail.get("response_body") or ""),
        requests=[one],
        headers=detail.get("response_headers") or detail.get("headers"),
    )
