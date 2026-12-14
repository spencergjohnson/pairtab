from __future__ import annotations

import functools
import importlib.resources
import json
import logging
from typing import Any

from pairtab_api.fingerprint_profile import SCREEN_AVAIL_INSET, FingerprintInfo
from pairtab_api.geo_lookup import GeoInfo

_LOG = logging.getLogger(__name__)

# Replaced by the real version from Browser.getVersion on connect.
DEFAULT_CHROME_FULL_VERSION = "145.0.0.0"

NAVIGATOR_PLATFORM = "Linux x86_64"
_UA_PLATFORM_TOKEN = "X11; Linux x86_64"


def chrome_user_agent(full_version: str) -> str:
    return (
        f"Mozilla/5.0 ({_UA_PLATFORM_TOKEN}) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) Chrome/{full_version} Safari/537.36"
    )


def chrome_ua_metadata(full_version: str) -> dict[str, Any]:
    # Chromium reports architecture x86 with bitness 64.
    major = (full_version or DEFAULT_CHROME_FULL_VERSION).split(".", 1)[0]
    return {
        "brands": [
            {"brand": "Not:A-Brand", "version": "99"},
            {"brand": "Google Chrome", "version": major},
            {"brand": "Chromium", "version": major},
        ],
        "fullVersionList": [
            {"brand": "Not:A-Brand", "version": "10.0.1.4"},
            {"brand": "Google Chrome", "version": full_version},
            {"brand": "Chromium", "version": full_version},
        ],
        "fullVersion": full_version,
        "platform": "Linux",
        "platformVersion": "6.8.0",
        "architecture": "x86",
        "model": "",
        "mobile": False,
        "bitness": "64",
        "wow64": False,
    }


def chrome_version_from_product(product: str) -> str | None:
    for part in (product or "").split():
        if part.startswith(("Chrome/", "Chromium/")):
            parts = part.split("/", 1)[1].strip().split(".")
            if len(parts) >= 2:
                return ".".join([*parts, "0", "0"][:4])
    return None


@functools.lru_cache(maxsize=1)
def _load_stealth_js() -> str:
    return (importlib.resources.files("pairtab_api") / "stealth.js").read_text()


def render_stealth_js(
    geo: GeoInfo | None = None,
    fp: FingerprintInfo | None = None,
) -> str:
    src = _load_stealth_js()
    replacements = {
        "__STEALTH_HAS_GEO__": "true" if geo is not None else "false",
        "__STEALTH_HAS_FP__": "true" if fp is not None else "false",
        "__STEALTH_TIMEZONE__": geo.timezone if geo else "",
        "__STEALTH_LOCALE__": geo.locale if geo else "",
        "__STEALTH_LANGUAGES_JSON__": json.dumps(geo.language_list() if geo else []),
        "__STEALTH_LATITUDE__": repr(float(geo.latitude) if geo else 0),
        "__STEALTH_LONGITUDE__": repr(float(geo.longitude) if geo else 0),
        "__STEALTH_ACCURACY__": repr(float(geo.accuracy) if geo else 0),
        "__STEALTH_HARDWARE_CONCURRENCY__": str(
            int(fp.hardware_concurrency) if fp else 0
        ),
        "__STEALTH_DEVICE_MEMORY__": str(int(fp.device_memory) if fp else 0),
        "__STEALTH_SCREEN_WIDTH__": str(int(fp.screen_width) if fp else 0),
        "__STEALTH_SCREEN_HEIGHT__": str(int(fp.screen_height) if fp else 0),
        "__STEALTH_SCREEN_AVAIL_INSET__": str(SCREEN_AVAIL_INSET),
        "__STEALTH_DEVICE_PIXEL_RATIO__": repr(
            float(fp.device_pixel_ratio) if fp else 1
        ),
        "'__STEALTH_PLATFORM__'": json.dumps(NAVIGATOR_PLATFORM),
    }
    for key, val in replacements.items():
        src = src.replace(key, val)
    return src
