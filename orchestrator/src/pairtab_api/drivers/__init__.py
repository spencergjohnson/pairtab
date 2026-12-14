from __future__ import annotations

import importlib
import importlib.metadata
from typing import Any

from pairtab_api.drivers.base import (
    Driver,
    DriverGone,
    FileChooser,
    Frame,
    NoPage,
    PageEvent,
    ScriptError,
    StagedFile,
)

BUILTIN = {
    "cdp": "pairtab_api.drivers.cdp:CdpDriver",
}

__all__ = [
    "BUILTIN",
    "Driver",
    "DriverGone",
    "FileChooser",
    "Frame",
    "NoPage",
    "PageEvent",
    "ScriptError",
    "StagedFile",
    "available",
    "make_driver",
]


def available() -> dict[str, str]:
    out = dict(BUILTIN)
    for ep in importlib.metadata.entry_points(group="pairtab.drivers"):
        out.setdefault(ep.name, ep.value)
    return out


def make_driver(name: str, **kwargs: Any) -> Driver:
    target = available().get((name or "cdp").strip().lower())
    if target is None:
        raise ValueError(
            f"unknown browser driver {name!r}; known: {', '.join(available())}"
        )
    module, _, cls = target.partition(":")
    return getattr(importlib.import_module(module), cls)(**kwargs)
