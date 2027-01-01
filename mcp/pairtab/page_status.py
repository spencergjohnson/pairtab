# A challenge-like title is not a hard stop when the body is a real page.

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

HARD_CF_TITLES = ("just a moment", "checking your browser")
SOFT_TITLES = ("please wait", "security check")
MISSING_TITLES = (
    "404",
    "not found",
    "page not found",
    "doesn't exist",
    "does not exist",
    "cannot find",
)
LONG_BODY = 400
MISSING_HINT = (
    "that URL is not a real page; look and goto a links[] href, "
    "do not invent the path from a title."
)
MAYBE_HINT = "title looked like a challenge; read text, the page may be fine. If unclear, call screenshot."
CHALLENGE_HINT = "page is a challenge: call unjam. Only unjam on challenge. Call screenshot to see the page."


def classify_page(
    *,
    url: str = "",
    title: str = "",
    text: str = "",
    block: dict[str, Any] | None = None,
    cf: dict[str, Any] | None = None,
    http_status: int | None = None,
) -> dict[str, Any]:
    title_l = (title or "").strip().lower()
    long_body = len((text or "").strip()) > LONG_BODY
    try:
        p = urlparse(url or "")
    except ValueError:
        p = urlparse("")
    host_path = (p.netloc + p.path).lower()

    if (
        p.scheme.lower() in ("chrome-error", "chrome")
        or "neterror" in (url or "").lower()
    ):
        return {"page": "missing", "hint": MISSING_HINT}
    if "/sorry/" in host_path or host_path.endswith("/sorry"):
        return {"page": "challenge", "hint": CHALLENGE_HINT}
    # A title that says "not found" on a 2xx/3xx document is a soft 404 at most;
    # the real HTTP status decides, not the page text.
    soft_ok = isinstance(http_status, int) and http_status < 400
    if any(t in title_l for t in MISSING_TITLES) and not long_body and not soft_ok:
        return {"page": "missing", "hint": MISSING_HINT}

    block = block if isinstance(block, dict) else {}
    cf = cf if isinstance(cf, dict) else {}
    signal = str(block.get("signal") or "").lower()
    kind = str(block.get("kind") or "").lower()
    cf_status = str(cf.get("status") or "").lower()
    # Cloudflare error pages (52x) trip the interstitial detector too; a real
    # challenge is served with 403, 429 or 503.
    error_status = (
        isinstance(http_status, int)
        and http_status >= 400
        and http_status not in (403, 429, 503)
    )
    if not error_status and (
        signal == "dom"
        or (
            cf_status in ("unresolved", "timeout")
            and kind in ("turnstile", "cf_interstitial")
        )
    ):
        return {"page": "challenge", "hint": CHALLENGE_HINT}
    if any(t in title_l for t in HARD_CF_TITLES) and not long_body:
        return {"page": "challenge", "hint": CHALLENGE_HINT}
    if (any(t in title_l for t in SOFT_TITLES) or signal == "title") and not long_body:
        return {"page": "maybe", "hint": MAYBE_HINT}
    # Real 4xx/5xx documents are missing pages, even when the title looks ordinary.
    # Challenge detection above still wins for 403/429/503 interstitial pages.
    if isinstance(http_status, int) and http_status >= 400:
        return {"page": "missing", "hint": MISSING_HINT}
    return {"page": "ok"}
