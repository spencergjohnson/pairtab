from __future__ import annotations

from typing import Any

import httpx

HUMAN_BLOCKED = "human profile blocked"


def fetch_profiles(
    c: httpx.Client,
    headers: dict[str, str],
    *,
    label: str | None = None,
) -> list[dict[str, Any]]:
    r = c.get(
        "/v1/profiles", params={"label": label} if label else None, headers=headers
    )
    try:
        data = r.json()
    except ValueError:
        return []
    return (
        [p for p in data.get("profiles") or [] if isinstance(p, dict)]
        if isinstance(data, dict)
        else []
    )


def ensure_agent_profile(
    c: httpx.Client, headers: dict[str, str], name: str
) -> dict[str, Any] | None:
    name = name.strip()
    if not name:
        return {"error": "profile name required", "status_code": 400}
    existing = next(
        (p for p in fetch_profiles(c, headers) if p.get("name") == name), None
    )
    if existing is not None:
        if existing.get("label") == "agent":
            return None
        return {
            "error": HUMAN_BLOCKED,
            "profile": name,
            "status_code": 403,
            "hint": "MCP may only use Agent-labeled profiles; move it in dashboard Settings.",
        }
    # Tag the name before rent creates the Chrome profile dir.
    r = c.patch(f"/v1/profiles/{name}", json={"label": "agent"}, headers=headers)
    if r.status_code < 400:
        return None
    try:
        body = r.json()
    except ValueError:
        body = {"text": r.text}
    return (
        {**body, "status_code": r.status_code}
        if isinstance(body, dict)
        else {"status_code": r.status_code, "body": body}
    )


def filter_browsers_for_mcp(
    browsers: list[Any], agent_names: set[str]
) -> list[dict[str, Any]]:
    return [
        b
        for b in browsers
        if isinstance(b, dict) and (not b.get("profile") or b["profile"] in agent_names)
    ]
