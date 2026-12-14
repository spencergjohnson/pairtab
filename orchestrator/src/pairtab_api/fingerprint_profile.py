from __future__ import annotations

import hashlib
import logging
import random
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

from pairtab_api.jsonfile import read_json, write_json

_LOG = logging.getLogger(__name__)

FINGERPRINT_FILENAME = "fingerprint.json"

# availHeight is height minus this; the WM keeps the window out of it.
SCREEN_AVAIL_INSET = 40

_HARDWARE_CONCURRENCY = (4, 6, 8, 12, 16)
_DEVICE_MEMORY = (4, 8, 8, 16)
# Only sizes that fit the VNC desktop: the spoofed screen must match the window.
_SCREEN_PRESETS = (
    (1920, 1080, 1),
    (1920, 1080, 1.25),
    (1680, 1050, 1),
    (1600, 900, 1),
    (1440, 900, 1),
    (1366, 768, 1),
)


def _rng_from_seed(seed: str, *extra: str) -> random.Random:
    material = "|".join((seed, *extra))
    digest = hashlib.sha256(material.encode("utf-8")).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


@dataclass
class FingerprintInfo:
    seed: str
    hardware_concurrency: int
    device_memory: int
    screen_width: int
    screen_height: int
    device_pixel_ratio: float


def profile_fingerprint_path(profiles_root: Path, profile: str) -> Path:
    return Path(profiles_root) / profile / FINGERPRINT_FILENAME


def generate_fingerprint(seed: str | None = None) -> FingerprintInfo:
    seed = (seed or uuid.uuid4().hex).strip() or uuid.uuid4().hex
    rng = _rng_from_seed(seed)
    width, height, dpr = rng.choice(_SCREEN_PRESETS)
    return FingerprintInfo(
        seed=seed,
        hardware_concurrency=rng.choice(_HARDWARE_CONCURRENCY),
        device_memory=rng.choice(_DEVICE_MEMORY),
        screen_width=width,
        screen_height=height,
        device_pixel_ratio=float(dpr),
    )


def write_fingerprint(path: Path, fp: FingerprintInfo) -> None:
    write_json(path, asdict(fp))


def read_fingerprint(path: Path) -> FingerprintInfo | None:
    raw = read_json(path, {})
    if not raw:
        return None
    try:
        return FingerprintInfo(
            seed=str(raw.get("seed") or uuid.uuid4().hex),
            hardware_concurrency=int(raw["hardware_concurrency"]),
            device_memory=int(raw["device_memory"]),
            screen_width=int(raw["screen_width"]),
            screen_height=int(raw["screen_height"]),
            device_pixel_ratio=float(raw.get("device_pixel_ratio") or 1),
        )
    except (KeyError, TypeError, ValueError) as e:
        _LOG.warning("Invalid fingerprint.json %s: %s", path, e)
        return None


def ensure_fingerprint(path: Path, *, seed: str | None = None) -> FingerprintInfo:
    existing = read_fingerprint(path)
    if existing is not None:
        return existing
    fp = generate_fingerprint(seed=seed)
    write_fingerprint(path, fp)
    _LOG.info(
        "Created fingerprint.json seed=%s cores=%d mem=%d screen=%dx%d",
        fp.seed[:12],
        fp.hardware_concurrency,
        fp.device_memory,
        fp.screen_width,
        fp.screen_height,
    )
    return fp
