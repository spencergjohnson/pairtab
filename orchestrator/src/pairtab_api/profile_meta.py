from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, cast

from pairtab_api.jsonfile import read_json, write_json

META_FILENAME = "meta.json"
ProfileLabel = Literal["human", "agent"]
DEFAULT_LABEL: ProfileLabel = "human"
_VALID_LABELS = frozenset({"human", "agent"})


def profile_meta_path(profiles_root: Path, profile: str) -> Path:
    return Path(profiles_root) / profile / META_FILENAME


def normalize_label(raw: object) -> ProfileLabel:
    if isinstance(raw, str) and raw.strip().lower() in _VALID_LABELS:
        return cast(ProfileLabel, raw.strip().lower())
    return DEFAULT_LABEL


def read_profile_meta(profiles_root: Path, profile: str) -> dict[str, Any]:
    raw = read_json(profile_meta_path(profiles_root, profile), {})
    return {**raw, "label": normalize_label(raw.get("label"))}


def read_profile_label(profiles_root: Path, profile: str) -> ProfileLabel:
    return normalize_label(read_profile_meta(profiles_root, profile).get("label"))


def write_profile_label(profiles_root: Path, profile: str, label: str) -> ProfileLabel:
    raw = (label or "").strip().lower()
    if raw not in _VALID_LABELS:
        raise ValueError('label must be "human" or "agent"')
    normalized = cast(ProfileLabel, raw)

    path = profile_meta_path(profiles_root, profile)
    write_json(path, {**read_json(path, {}), "label": normalized})
    return normalized
