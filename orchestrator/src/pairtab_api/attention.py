from __future__ import annotations

import time
from typing import Any


def merge_attention(
    prev: dict[str, Any] | None,
    *,
    kind: str,
    message: str = "",
    driver_kind: str | None = None,
    since: float | None = None,
) -> dict[str, Any]:
    attention: dict[str, Any] = {
        "kind": kind,
        "message": message or "",
        "since": time.time() if since is None else since,
    }
    if driver_kind is not None:
        attention["driver_kind"] = driver_kind
    elif prev and prev.get("driver_kind"):
        attention["driver_kind"] = prev["driver_kind"]
    return attention
