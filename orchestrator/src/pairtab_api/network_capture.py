from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import OrderedDict
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlparse

from pairtab_api.landing import url_origin
from pairtab_api.mitm import read_flows, reset_flows, row_to_entry
from pairtab_api.request_export import (
    collapse_slash_before_query,
    header,
    parse_cookie_header,
)

_LOG = logging.getLogger(__name__)

LIST_BODY_MAX = 512
PAGE_ROW_SOURCE = "page"

_JUNK_PAGE_PREFIXES = (
    "about:",
    "chrome:",
    "chrome-error:",
    "chrome-extension:",
    "data:",
    "blob:",
)
_HTMLISH_MIME_PARTS = ("html", "xml", "json", "text/", "javascript", "xhtml")
_SHOT_SUFFIX = {"viewport": ".viewport.jpg", "full": ".full.jpg"}

TEXT_SIDES = frozenset({"all", "request", "response"})
TEXT_FIELDS = frozenset({"all", "headers", "body", "cookies"})
HIT_PRIORITY = (
    "set-cookie",
    "cookie",
    "response_headers",
    "request_headers",
    "query",
    "response_body",
    "request_body",
    "url",
    "page_url",
)
_HIT_ORDER = {name: i for i, name in enumerate(HIT_PRIORITY)}


def _url_path(url: str) -> str:
    try:
        return urlparse(url).path.lower()
    except ValueError:
        return url.lower()


def _is_junk_page_url(url: str) -> bool:
    u = (url or "").strip().lower()
    return not u or u.startswith(_JUNK_PAGE_PREFIXES)


def is_non_html_page_url(url: str) -> bool:
    # An empty URL is unknown, not skipped.
    u = (url or "").strip()
    if not u:
        return False
    return _is_junk_page_url(u) or _url_path(u).endswith(".pdf")


def is_binary_document(entry: dict[str, Any] | None) -> bool:
    if not entry:
        return False
    mime = str(entry.get("mime_type") or "").lower()
    if "application/pdf" in mime or _url_path(str(entry.get("url") or "")).endswith(
        ".pdf"
    ):
        return True
    if entry.get("resource_type") == "Document" and mime:
        return not any(part in mime for part in _HTMLISH_MIME_PARTS)
    return False


def entry_url_or_page_contains(entry: dict[str, Any], needle: str) -> bool:
    if not needle:
        return True
    norm = collapse_slash_before_query(needle)
    page = (entry.get("page_url") or "").strip()
    candidates = [entry.get("url") or ""] + (
        [page] if not _is_junk_page_url(page) else []
    )
    return any(norm in collapse_slash_before_query(str(c).lower()) for c in candidates)


def entry_text_match_hits(
    entry: dict[str, Any], needle: str, *, side: str = "all", field: str = "all"
) -> list[str]:
    if not needle:
        return []
    side = (side or "all").strip().lower()
    side = side if side in TEXT_SIDES else "all"
    field = (field or "all").strip().lower()
    field = field if field in TEXT_FIELDS else "all"
    want_req = side in ("all", "request")
    want_resp = side in ("all", "response")
    hits: set[str] = set()

    def scan_headers(headers: Any, cookie_name: str, other: str) -> None:
        if not isinstance(headers, dict):
            return
        for name, value in headers.items():
            nl, vl = str(name).lower(), "" if value is None else str(value).lower()
            is_cookie = nl == cookie_name
            if field == "cookies":
                if is_cookie and needle in vl:
                    hits.add(cookie_name)
            elif needle in nl or needle in vl:
                hits.add(cookie_name if is_cookie else other)

    if field in ("all", "headers", "cookies"):
        if want_req:
            scan_headers(entry.get("headers"), "cookie", "request_headers")
        if want_resp:
            scan_headers(
                entry.get("response_headers"), "set-cookie", "response_headers"
            )

    if field in ("all", "body"):
        for want, key, label in (
            (want_req, "post_data", "request_body"),
            (want_resp, "response_body", "response_body"),
        ):
            val = entry.get(key)
            if want and isinstance(val, str) and needle in val.lower():
                hits.add(label)

    if field == "all" and want_req:
        url = entry.get("url") or ""
        if isinstance(url, str):
            try:
                query = parse_qsl(urlparse(url).query, keep_blank_values=True)
            except ValueError:
                query = []
            if any(needle in k.lower() or needle in v.lower() for k, v in query):
                hits.add("query")
            if needle in url.lower():
                hits.add("url")
        page = (entry.get("page_url") or "").strip()
        if not _is_junk_page_url(page) and needle in page.lower():
            hits.add("page_url")

    return sorted(hits, key=_HIT_ORDER.__getitem__)


def _wall_time(entry: dict[str, Any]) -> float | None:
    try:
        return float(entry["wall_time"])
    except (KeyError, TypeError, ValueError):
        return None


def resolve_page_url_from_siblings(
    entry: dict[str, Any], siblings: Iterable[Any]
) -> str | None:
    # Uses wall_time only, and prefers the request's own origin.
    existing: str = (entry.get("page_url") or "").strip()
    if existing and not _is_junk_page_url(existing):
        return existing
    entry_wall = _wall_time(entry)
    if entry_wall is None:
        return existing or None
    origin = url_origin(str(entry.get("url") or ""))
    entry_id = entry.get("request_id")
    best: dict[bool, tuple[float, str]] = {}
    for sib in siblings:
        if not isinstance(sib, dict) or (
            entry_id is not None and sib.get("request_id") == entry_id
        ):
            continue
        sw = _wall_time(sib)
        if sw is None or sw > entry_wall:
            continue
        key = "url" if sib.get("resource_type") == "Document" else "page_url"
        cand: str = (sib.get(key) or "").strip()
        if _is_junk_page_url(cand):
            continue
        same = bool(origin and url_origin(cand) == origin)
        if same not in best or sw >= best[same][0]:
            best[same] = (sw, cand)
    for same in (True, False):
        if same in best:
            return best[same][1]
    return existing or None


def _preview(text: object) -> str | None:
    if not text or not isinstance(text, str):
        return None
    return text[:LIST_BODY_MAX] + ("…" if len(text) > LIST_BODY_MAX else "")


def _base_row(entry: dict[str, Any]) -> dict[str, Any]:
    out = {
        k: entry.get(k)
        for k in (
            "request_id",
            "method",
            "url",
            "page_url",
            "resource_type",
            "mime_type",
            "status",
            "error_text",
            "timestamp",
            "wall_time",
        )
    }
    out.update(
        has_post_data=bool(entry.get("post_data") or entry.get("has_post_data")),
        has_response_body=bool(entry.get("response_body")),
        response_body_truncated=bool(entry.get("response_body_truncated")),
    )
    if entry.get("source"):
        out["source"] = entry["source"]
    return out


def summarize_entry(entry: dict[str, Any]) -> dict[str, Any]:
    headers = entry.get("headers")
    out = _base_row(entry)
    out.update(
        post_data_preview=_preview(entry.get("post_data")),
        response_body_preview=_preview(entry.get("response_body")),
        header_count=len(headers) if isinstance(headers, dict) else 0,
    )
    return out


class NetworkBuffer:
    def __init__(self, slot_id: int, flows_path: Path | None = None) -> None:
        self.slot_id = slot_id
        self.flows_path = flows_path
        self._entries: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._lock = asyncio.Lock()
        self._enabled = False
        self._offset = 0
        self._ordinal = 0
        self._screenshots: dict[str, dict[str, bytes]] = {}

    @property
    def enabled(self) -> bool:
        return self._enabled

    def start(self) -> None:
        if self._enabled:
            return
        self._reset(recording=True)
        self._enabled = True

    def _reset(self, *, recording: bool) -> None:
        if self.flows_path is not None:
            reset_flows(self.flows_path, recording=recording)
        self._offset = 0

    async def ingest(self) -> int:
        if not self._enabled or self.flows_path is None:
            return 0
        async with self._lock:
            rows, self._offset = await asyncio.to_thread(
                read_flows, self.flows_path, self._offset
            )
            added = 0
            for row in rows:
                self._ordinal += 1
                entry = row_to_entry(row, self._ordinal)
                if entry is not None:
                    self._entries[entry["request_id"]] = entry
                    added += 1
            return added

    async def stop(self) -> None:
        await self.ingest()
        self._enabled = False
        self._reset(recording=False)

    async def clear(self) -> None:
        async with self._lock:
            self._entries.clear()
            self._screenshots.clear()
            self._reset(recording=self._enabled)

    def store_screenshots(self, request_id: str, **shots: bytes | None) -> None:
        rid = (request_id or "").strip()
        if rid:
            self._screenshots.setdefault(rid, {}).update(
                {k: v for k, v in shots.items() if v}
            )

    def get_screenshot_bytes(
        self, request_id: str, *, kind: str = "viewport"
    ) -> bytes | None:
        key = "full" if kind == "full" else "viewport"
        return self._screenshots.get(request_id, {}).get(key) or None

    def dump_screenshots(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for rid, slot in self._screenshots.items():
            entry = self._entries.get(rid) or {}
            row: dict[str, Any] = {
                "request_id": rid,
                "url": entry.get("url") or "",
                "wall_time": entry.get("wall_time"),
            }
            for kind, suffix in _SHOT_SUFFIX.items():
                row[kind] = f"screenshots/{rid}{suffix}" if slot.get(kind) else None
            out.append(row)
        return out

    def iter_screenshot_binaries(self) -> list[tuple[str, bytes]]:
        return [
            (f"screenshots/{rid}{suffix}", bytes(slot[kind]))
            for rid, slot in self._screenshots.items()
            for kind, suffix in _SHOT_SUFFIX.items()
            if slot.get(kind)
        ]

    async def add_page_row(
        self,
        *,
        url: str,
        viewport_jpeg: bytes | None = None,
        full_jpeg: bytes | None = None,
    ) -> dict[str, Any]:
        now = time.time()
        href = (url or "").strip() or "about:blank"
        request_id = f"page:{uuid.uuid4().hex[:12]}"
        async with self._lock:
            self._entries[request_id] = {
                "request_id": request_id,
                "method": "GET",
                "url": href,
                "page_url": href,
                "headers": {},
                "response_headers": {},
                "status": 200,
                "resource_type": "Document",
                "mime_type": "text/html",
                "source": PAGE_ROW_SOURCE,
                "timestamp": now,
                "wall_time": now,
            }
        self.store_screenshots(request_id, viewport=viewport_jpeg, full=full_jpeg)
        return {
            "request_id": request_id,
            "url": href,
            "has_viewport": bool(viewport_jpeg),
            "has_full": bool(full_jpeg),
        }

    def has_binary_document_for_url(self, url: str) -> bool:
        needle = (url or "").strip()
        return bool(needle) and any(
            e.get("url") == needle and is_binary_document(e)
            for e in self._entries.values()
        )

    async def list_requests(
        self,
        *,
        url_contains: str | None = None,
        text_contains: str | None = None,
        text_side: str | None = None,
        text_in: str | None = None,
        method: str | None = None,
        resource_types: set[str] | None = None,
        exclude_resource_types: set[str] | None = None,
        html_only: bool = False,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        method_u = method.upper() if method else None
        url_needle = url_contains.lower() if url_contains else None
        text_needle = text_contains.lower() if text_contains else None
        out: list[dict[str, Any]] = []
        for entry in reversed(list(self._entries.values())):
            rtype = entry.get("resource_type") or ""
            if (
                (method_u and (entry.get("method") or "").upper() != method_u)
                or (resource_types and rtype not in resource_types)
                or (exclude_resource_types and rtype in exclude_resource_types)
                or (
                    html_only
                    and rtype != "Document"
                    and "html" not in str(entry.get("mime_type") or "").lower()
                )
                or (url_needle and not entry_url_or_page_contains(entry, url_needle))
            ):
                continue
            hits = None
            if text_needle:
                hits = entry_text_match_hits(
                    entry, text_needle, side=text_side or "all", field=text_in or "all"
                )
                if not hits:
                    continue
            row = summarize_entry(entry)
            if hits is not None:
                row["match_in"] = hits
            out.append(row)
            if len(out) >= max(1, limit):
                break
        return out

    async def dump_entries(self) -> list[dict[str, Any]]:
        return [self._detail(entry) for entry in self._entries.values()]

    def generation(self) -> int:
        if not self._entries:
            return 0
        return (
            len(self._entries) * 1_000_003
            + hash(next(reversed(self._entries))) % 1_000_003
        )

    async def get_request(self, request_id: str) -> dict[str, Any] | None:
        entry = self._entries.get(request_id)
        return None if entry is None else self._detail(entry)

    def _detail(self, entry: dict[str, Any]) -> dict[str, Any]:
        out = _base_row(entry)
        out.update(
            page_url=resolve_page_url_from_siblings(entry, self._entries.values()),
            headers=dict(entry.get("headers") or {}),
            response_headers=entry.get("response_headers") or {},
            post_data=entry.get("post_data"),
            response_body=entry.get("response_body"),
            response_body_base64=bool(entry.get("response_body_base64")),
        )
        for key in (
            "protocol",
            "status_text",
            "remote_ip",
            "response_wall_time",
            "finished_wall_time",
        ):
            if entry.get(key) not in (None, ""):
                out[key] = entry[key]
        if hdr := header(entry.get("headers"), "cookie"):
            out["cookies_sent"] = parse_cookie_header(hdr)
        return out
