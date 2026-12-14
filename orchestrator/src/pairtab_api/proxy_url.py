from __future__ import annotations

import contextlib
import re
from pathlib import Path
from urllib.parse import urlparse, urlunparse

PROXY_FILENAME = "proxy.url"

_PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def is_valid_profile_name(name: str) -> bool:
    return bool(name and _PROFILE_NAME_RE.match(name))


def profile_proxy_path(profiles_root: Path, profile: str) -> Path:
    return Path(profiles_root) / profile / PROXY_FILENAME


def read_profile_proxy(profiles_root: Path, profile: str) -> str | None:
    path = profile_proxy_path(profiles_root, profile)
    try:
        if not path.is_file():
            return None
        return normalize_proxy_url(path.read_text(encoding="utf-8"))
    except OSError:
        return None


def write_profile_proxy(profiles_root: Path, profile: str, proxy: str) -> None:
    normalized = normalize_proxy_url(proxy)
    if not normalized:
        raise ValueError("proxy must be non-empty")
    path = profile_proxy_path(profiles_root, profile)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(normalized + "\n", encoding="utf-8")


def clear_profile_proxy(profiles_root: Path, profile: str) -> None:
    path = profile_proxy_path(profiles_root, profile)
    with contextlib.suppress(OSError):
        path.unlink(missing_ok=True)


def redact_proxy_url(proxy: str | None) -> str | None:
    if not proxy:
        return None
    proxy = proxy.strip()
    if not proxy:
        return None
    try:
        p = urlparse(proxy)
    except ValueError:
        return proxy
    if not p.scheme or not p.hostname:
        return proxy
    host = p.hostname
    netloc = f"{host}:{p.port}" if p.port else host
    return urlunparse((p.scheme, netloc, p.path or "", "", p.query, ""))


def _strip_proxy(proxy: str | None) -> str | None:
    if not proxy:
        return None
    proxy = proxy.strip()
    return proxy or None


PROXY_SCHEMES = frozenset({"http", "https", "socks5", "socks5h"})


def validate_proxy_url(proxy: str | None) -> str | None:
    # Paths, queries and fragments are refused; the URL is passed to gost and mitmdump.
    raw = _strip_proxy(proxy)
    if raw is None:
        return None
    if any(c.isspace() for c in raw):
        raise ValueError("proxy URL must not contain whitespace")
    try:
        p = urlparse(raw)
        port = p.port
    except ValueError as e:
        raise ValueError("proxy URL is malformed") from e
    if p.scheme.lower() not in PROXY_SCHEMES:
        raise ValueError(
            "proxy scheme must be one of " + ", ".join(sorted(PROXY_SCHEMES))
        )
    if not p.hostname or port is None:
        raise ValueError("proxy URL needs a host and a port (scheme://host:port)")
    if p.path not in ("", "/") or p.params or p.query or p.fragment:
        raise ValueError("proxy URL must not have a path, query or fragment")
    return raw.rstrip("/")


def normalize_proxy_url(proxy: str | None) -> str | None:
    return _strip_proxy(proxy)


def proxies_equal(a: str | None, b: str | None) -> bool:
    return normalize_proxy_url(a) == normalize_proxy_url(b)


def proxy_has_credentials(proxy: str | None) -> bool:
    proxy = _strip_proxy(proxy)
    if not proxy:
        return False
    try:
        p = urlparse(proxy)
    except ValueError:
        return False
    return bool(p.username or p.password)


def proxy_is_socks(proxy: str | None) -> bool:
    proxy = _strip_proxy(proxy)
    if not proxy:
        return False
    try:
        return urlparse(proxy).scheme.lower() in ("socks5", "socks5h")
    except ValueError:
        return False


def proxy_needs_gost(proxy: str | None) -> bool:
    return proxy_has_credentials(proxy) or proxy_is_socks(proxy)


def gost_upstream_url(proxy: str | None) -> str | None:
    proxy = _strip_proxy(proxy)
    if not proxy:
        return None
    if proxy.lower().startswith("socks5h://"):
        return "socks5://" + proxy[len("socks5h://") :]
    return proxy
