# CDP session cookies use expires=-1, which requests treats as expired.

from __future__ import annotations

import time
from typing import Any


def _normalize_expires(raw: Any) -> float | None:
    try:
        exp = float(raw)
    except (TypeError, ValueError):
        return None
    return exp if exp > 0 else None


def normalize_cookie(raw: dict[str, Any]) -> dict[str, Any]:
    same_site = raw.get("sameSite")
    return {
        "name": raw.get("name") or "",
        "value": raw.get("value") if raw.get("value") is not None else "",
        "domain": raw.get("domain") or "",
        "path": raw.get("path") or "/",
        "expires": _normalize_expires(raw.get("expires")),
        "secure": bool(raw.get("secure")),
        "httpOnly": bool(raw.get("httpOnly")),
        "sameSite": None if same_site is None else str(same_site),
    }


def normalize_cookies(raw_cookies: list[Any] | None) -> list[dict[str, Any]]:
    return [normalize_cookie(c) for c in raw_cookies or [] if isinstance(c, dict)]


def build_session_export(
    cookies: list[Any],
    proxy: str | None = None,
    *,
    profile: str | None = None,
    browser_id: int | None = None,
    exported_at: float | None = None,
) -> dict[str, Any]:
    proxy = (proxy or "").strip() or None
    return {
        "cookies": normalize_cookies(cookies),
        "proxy": proxy,
        "proxies": {"http": proxy, "https": proxy} if proxy else None,
        "profile": profile,
        "browser_id": browser_id,
        "exported_at": exported_at if exported_at is not None else time.time(),
    }
