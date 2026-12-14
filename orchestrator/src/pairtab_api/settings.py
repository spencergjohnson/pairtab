from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from pairtab_api.config import RECORD_ENV_KEYS, env_bool
from pairtab_api.runtime_versions import versions_payload

if TYPE_CHECKING:
    from pairtab_api.pool import BrowserPool

POOL_KEYS = {  # env key: pool settings attribute
    "PAIRTAB_POOL_IDLE_SECONDS": "pool_idle_seconds",
    "PAIRTAB_POOL_AGENT_IDLE_SECONDS": "pool_agent_idle_seconds",
}


def _env_path() -> Path:
    raw = (os.environ.get("COMPOSE_PROJECT_DIR") or "").strip()
    return (Path(raw) if raw else Path(__file__).resolve().parent) / ".env"


def _unquote(v: str) -> str:
    s = v.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        return s[1:-1]
    return s


def _quote(v: str) -> str:
    if v == "":
        return '""'
    if re.search(r'[\s#"\'\\$`]', v) or v.startswith(("=", "-")):
        escaped = v.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return v


def read_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, _, v = s.partition("=")
        if k.strip():
            out[k.strip()] = _unquote(v)
    return out


def upsert_env(path: Path, updates: dict[str, str]) -> None:
    lines = (
        path.read_text(encoding="utf-8", errors="replace").splitlines()
        if path.is_file()
        else []
    )
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k = s.split("=", 1)[0].strip()
            if k in updates:
                out.append(f"{k}={_quote(updates[k])}")
                seen.add(k)
                continue
        out.append(line)
    out += [f"{k}={_quote(v)}" for k, v in updates.items() if k not in seen]
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def _parse_seconds(key: str, val: object) -> int:
    s = str(val).strip()
    if not s.isdigit():
        raise HTTPException(400, f"{key} must be a non-negative integer")
    return int(s)


def _parse_bool(key: str, val: object) -> bool:
    if isinstance(val, bool):
        return val
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    raise HTTPException(400, f"{key} must be true or false")


class SettingsBody(BaseModel):
    PAIRTAB_POOL_IDLE_SECONDS: str | int | None = None
    PAIRTAB_POOL_AGENT_IDLE_SECONDS: str | int | None = None
    PAIRTAB_RECORD_SCREENSHOTS: bool | str | None = None
    PAIRTAB_RECORD_FULLPAGE: bool | str | None = None


def build_router(pool: BrowserPool) -> APIRouter:
    r = APIRouter(tags=["settings"])

    def _payload() -> dict[str, Any]:
        env = read_env(_env_path())
        out: dict[str, Any] = {}
        for key, attr in POOL_KEYS.items():
            out[key] = (env.get(key) or "").strip() or str(getattr(pool.s, attr))
        for key, attr in RECORD_ENV_KEYS.items():
            out[key] = env_bool(env.get(key), getattr(pool.s, attr))
        return {**out, **versions_payload(pool.s)}

    @r.get("/settings")
    async def get_settings() -> dict[str, Any]:
        return _payload()

    @r.put("/settings")
    async def put_settings(body: SettingsBody) -> dict[str, Any]:
        data = body.model_dump(exclude_none=True)
        updates = {
            k: str(_parse_seconds(k, v)) for k, v in data.items() if k in POOL_KEYS
        }
        flags = {k: _parse_bool(k, v) for k, v in data.items() if k in RECORD_ENV_KEYS}
        updates.update({k: "1" if v else "0" for k, v in flags.items()})
        if updates:
            path = _env_path()
            if not path.parent.is_dir():
                raise HTTPException(
                    503, f"Cannot write settings: {path.parent} is not mounted."
                )
            try:
                upsert_env(path, updates)
            except OSError as e:
                raise HTTPException(500, f"Failed to write .env: {e}") from e
            # Recording knobs are read live; no restart.
            for key, val in updates.items():
                if key in POOL_KEYS:
                    setattr(pool.s, POOL_KEYS[key], int(val))
                else:
                    setattr(pool.s, RECORD_ENV_KEYS[key], val == "1")
                os.environ[key] = val
        return _payload()

    return r
