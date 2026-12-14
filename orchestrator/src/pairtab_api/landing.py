from __future__ import annotations

from urllib.parse import urlparse, urlunparse


def _url_key(url: str, *, keep_query: bool) -> str:
    text = (url or "").strip()
    if not text:
        return ""
    try:
        p = urlparse(text)
        path = p.path or "/"
        if len(path) > 1 and path.endswith("/"):
            path = path.rstrip("/")
        query = p.query if keep_query else ""
        return urlunparse((p.scheme, p.netloc, path, "", query, ""))
    except ValueError:
        return text.rstrip("/") or text


def nav_url_key(url: str) -> str:
    return _url_key(url, keep_query=False)


def urls_equal(a: str, b: str) -> bool:
    ka = _url_key(a, keep_query=True)
    kb = _url_key(b, keep_query=True)
    return bool(ka and kb and ka == kb)


def urls_same_path(a: str, b: str) -> bool:
    ka = nav_url_key(a)
    kb = nav_url_key(b)
    return bool(ka and kb and ka == kb)


def url_origin(url: str) -> str | None:
    try:
        p = urlparse((url or "").strip())
    except ValueError:
        return None
    return f"{p.scheme.lower()}://{p.netloc.lower()}" if p.scheme and p.netloc else None


def href_landed(href: str, want: str, land: str = "path") -> bool:
    # land="url" compares the query; anything else ignores it.
    href = (href or "").strip()
    want = (want or "").strip()
    if not href or not want:
        return False
    if str(land or "").strip().lower() == "url":
        return urls_equal(href, want)
    return urls_same_path(href, want)


def moved_off(before: str, href: str) -> bool:
    href = (href or "").strip()
    if not href.startswith(("http://", "https://")):
        return False
    low = href.lower()
    if low.startswith("about:") or "chrome-error://" in low:
        return False
    before = (before or "").strip()
    if not before or before.lower().startswith("about:"):
        return True
    return not urls_equal(before, href)
