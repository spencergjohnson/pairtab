from __future__ import annotations

import hashlib
import logging
import math
import random
import re
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from bs4 import BeautifulSoup

from pairtab_api.jsonfile import read_json, write_json
from pairtab_api.proxy_url import normalize_proxy_url

_LOG = logging.getLogger(__name__)

GEO_FILENAME = "geo.json"
DEFAULT_BROWSERLEAKS_URL = "https://browserleaks.com/ip"
DEFAULT_LOCALE = "en-US"
DEFAULT_LANGUAGES = "en-US,en"
# Accuracy band in meters typical of network or Wi-Fi location, not GPS.
DEFAULT_ACCURACY_MIN = 500.0
DEFAULT_ACCURACY_MAX = 2000.0

_IANA_TZ_RE = re.compile(r"^([A-Za-z_]+/[A-Za-z0-9_\-+]+)")

_COUNTRY_LOCALE = {
    "US": "en-US",
    "GB": "en-GB",
    "UK": "en-GB",
    "CA": "en-CA",
    "AU": "en-AU",
    "NZ": "en-NZ",
    "IE": "en-IE",
    "DE": "de-DE",
    "FR": "fr-FR",
    "ES": "es-ES",
    "MX": "es-MX",
    "BR": "pt-BR",
    "PT": "pt-PT",
    "IT": "it-IT",
    "NL": "nl-NL",
    "BE": "nl-BE",
    "SE": "sv-SE",
    "NO": "nb-NO",
    "DK": "da-DK",
    "FI": "fi-FI",
    "PL": "pl-PL",
    "JP": "ja-JP",
    "KR": "ko-KR",
    "CN": "zh-CN",
    "TW": "zh-TW",
    "IN": "en-IN",
}


def sample_accuracy(
    *,
    min_m: float = DEFAULT_ACCURACY_MIN,
    max_m: float = DEFAULT_ACCURACY_MAX,
) -> float:
    lo = float(min_m)
    hi = float(max_m)
    if hi < lo:
        lo, hi = hi, lo
    return round(random.uniform(lo, hi), 1)


def clamp_accuracy(accuracy: float) -> float:
    try:
        value = float(accuracy)
    except (TypeError, ValueError) as e:
        raise ValueError(f"invalid accuracy: {accuracy!r}") from e
    if math.isnan(value) or value <= 0:
        raise ValueError("accuracy must be a positive number of meters")
    # Cap at ~Earth-scale so bad inputs cannot blow up CDP.
    return min(value, 20_000_000.0)


@dataclass
class GeoInfo:
    timezone: str
    latitude: float
    longitude: float
    locale: str
    languages: str
    ip: str = ""
    city: str = ""
    region: str = ""
    country_code: str = ""
    proxy_fingerprint: str = ""
    looked_up_at: str = ""
    accuracy: float = field(default_factory=sample_accuracy)

    def summary(self) -> dict[str, Any]:
        return {
            "ip": self.ip,
            "city": self.city,
            "region": self.region,
            "country_code": self.country_code,
            "timezone": self.timezone,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "locale": self.locale,
            "languages": self.languages,
            "looked_up_at": self.looked_up_at,
            "accuracy": self.accuracy,
        }

    def language_list(self) -> list[str]:
        parts = [p.strip() for p in (self.languages or "").split(",") if p.strip()]
        return parts or [DEFAULT_LOCALE]


def proxy_fingerprint(proxy: str | None) -> str:
    norm = normalize_proxy_url(proxy) or ""
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def derive_locale(languages: str) -> str:
    for part in (languages or "").split(","):
        tag = part.strip()
        if tag:
            return tag
    return DEFAULT_LOCALE


def locale_from_country(country_code: str) -> str:
    cc = (country_code or "").strip().upper()
    if not cc:
        return DEFAULT_LOCALE
    return _COUNTRY_LOCALE.get(cc, f"en-{cc}")


def _table_cell_text(soup: BeautifulSoup, label: str) -> str:
    for tr in soup.find_all("tr"):
        cells = tr.find_all("td", recursive=False)
        if len(cells) < 2:
            continue
        left = cells[0].get_text(" ", strip=True)
        if left != label and not left.startswith(label):
            continue
        value = cells[1]
        for tag in value.select(".row-tag, .noscript"):
            tag.decompose()
        return value.get_text(" ", strip=True)
    return ""


def parse_browserleaks_html(
    html: str,
    *,
    proxy: str | None = None,
) -> GeoInfo:
    if not html or not str(html).strip():
        raise ValueError("browserleaks HTML is empty")

    soup = BeautifulSoup(html, "html.parser")

    ipv4 = soup.select_one("#client-ipv4")
    ip = ""
    country_code = ""
    if ipv4 is not None:
        ip = str(ipv4.get("data-ip") or "").strip()
        country_code = str(ipv4.get("data-iso_code") or "").strip().upper()
        if not ip:
            flag_text = ipv4.select_one(".flag-text")
            if flag_text is not None:
                ip = flag_text.get_text(" ", strip=True)

    if not country_code:
        flag = soup.select_one("#lookup-flag")
        if flag is not None:
            country_code = str(flag.get("data-iso_code") or "").strip().upper()

    coords = soup.select_one("#coords-data")
    lat: float | None = None
    lng: float | None = None
    if coords is not None:
        try:
            lat = float(cast(Any, coords.get("data-lat")))
            lng = float(cast(Any, coords.get("data-lon")))
        except (TypeError, ValueError):
            lat = lng = None
        if lat is None or lng is None:
            raw = coords.get_text(" ", strip=True)
            if "," in raw:
                parts = raw.split(",", 1)
                try:
                    lat = float(parts[0].strip())
                    lng = float(parts[1].strip())
                except ValueError:
                    lat = lng = None

    if lat is None or lng is None:
        raise ValueError("browserleaks HTML missing coordinates")

    tz_raw = _table_cell_text(soup, "Timezone")
    m = _IANA_TZ_RE.match(tz_raw)
    timezone_id = m.group(1) if m else tz_raw.split()[0] if tz_raw else ""
    if not timezone_id:
        raise ValueError("browserleaks HTML missing timezone")

    city = _table_cell_text(soup, "City")
    region = _table_cell_text(soup, "State/Region")

    if not ip:
        raise ValueError("browserleaks HTML missing IP address")

    locale = locale_from_country(country_code)
    languages = f"{locale},en" if locale != "en" else DEFAULT_LANGUAGES

    return GeoInfo(
        timezone=timezone_id,
        latitude=lat,
        longitude=lng,
        locale=locale,
        languages=languages,
        ip=ip,
        city=city,
        region=region,
        country_code=country_code,
        proxy_fingerprint=proxy_fingerprint(proxy) if proxy else "",
        looked_up_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        accuracy=sample_accuracy(),
    )


def geo_from_fields(
    *,
    timezone: str,
    latitude: float,
    longitude: float,
    locale: str = DEFAULT_LOCALE,
    languages: str = "",
    city: str = "",
    region: str = "",
    country_code: str = "",
    ip: str = "",
    accuracy: float | None = None,
    proxy: str | None = None,
) -> GeoInfo:
    tz = (timezone or "").strip()
    if not tz:
        raise ValueError("timezone is required (IANA id, e.g. America/Chicago)")
    locale = (locale or DEFAULT_LOCALE).strip() or DEFAULT_LOCALE
    languages = (languages or "").strip() or f"{locale},en"
    acc = clamp_accuracy(accuracy) if accuracy is not None else sample_accuracy()
    return GeoInfo(
        timezone=tz,
        latitude=float(latitude),
        longitude=float(longitude),
        locale=locale,
        languages=languages,
        ip=(ip or "").strip(),
        city=(city or "").strip(),
        region=(region or "").strip(),
        country_code=(country_code or "").strip().upper(),
        proxy_fingerprint=proxy_fingerprint(proxy) if proxy else "",
        looked_up_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        accuracy=acc,
    )


def profile_geo_path(profiles_root: Path, profile: str) -> Path:
    return Path(profiles_root) / profile / GEO_FILENAME


def read_geo(path: Path) -> GeoInfo | None:
    raw = read_json(path, {})
    if not raw:
        return None
    try:
        return GeoInfo(
            timezone=str(raw["timezone"]),
            latitude=float(raw["latitude"]),
            longitude=float(raw["longitude"]),
            locale=str(
                raw.get("locale") or derive_locale(str(raw.get("languages") or ""))
            ),
            languages=str(raw.get("languages") or DEFAULT_LANGUAGES),
            ip=str(raw.get("ip") or ""),
            city=str(raw.get("city") or ""),
            region=str(raw.get("region") or ""),
            country_code=str(raw.get("country_code") or ""),
            proxy_fingerprint=str(raw.get("proxy_fingerprint") or ""),
            looked_up_at=str(raw.get("looked_up_at") or ""),
            accuracy=float(raw["accuracy"]),
        )
    except (ValueError, KeyError, TypeError) as e:
        _LOG.warning("Failed to read geo from %s: %s", path, e)
        return None


def write_geo(path: Path, geo: GeoInfo) -> None:
    write_json(path, asdict(geo))


def geo_proxy_stale(geo: GeoInfo | None, proxy: str | None) -> bool:
    if geo is None or not geo.proxy_fingerprint:
        return False
    if not proxy:
        return True
    return geo.proxy_fingerprint != proxy_fingerprint(proxy)
