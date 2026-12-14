from __future__ import annotations

import ipaddress
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


def _env_int(env: Mapping[str, str], key: str, default: int) -> int:
    raw = (env.get(key) or "").strip()
    return int(raw) if raw else default


def env_bool(raw: object, default: bool) -> bool:
    if raw is None or str(raw).strip() == "":
        return bool(default)
    return str(raw).strip().lower() not in ("0", "false", "no", "off")


RECORD_ENV_KEYS: dict[str, str] = {
    "PAIRTAB_RECORD_SCREENSHOTS": "record_screenshots",
    "PAIRTAB_RECORD_FULLPAGE": "record_fullpage",
}


_YAML_KEYS = [
    ("", "host", "host"),
    ("", "port", "port"),
    ("", "image_tag", "image_tag"),
    ("", "dashboard_origin", "dashboard_origin"),
    ("browser", "driver", "browser_driver"),
    ("pool", "idle_seconds", "pool_idle_seconds"),
    ("pool", "agent_idle_seconds", "pool_agent_idle_seconds"),
    ("pool.per_browser", "mem_gb", "per_browser_mem_gb"),
    ("pool.per_browser", "cpu_count", "per_browser_cpu_count"),
    ("pool.per_browser", "pids_limit", "per_browser_pids_limit"),
    ("ports", "base_vnc", "base_vnc_port"),
    ("ports", "base_cdp", "base_cdp_port"),
    ("ports", "base_display", "base_display"),
    ("ports", "base_local_proxy", "base_local_proxy_port"),
    ("ports", "base_mitm", "base_mitm_port"),
    ("lease", "default_ttl_seconds", "default_ttl_seconds"),
    ("lease", "max_ttl_seconds", "max_ttl_seconds"),
    ("snapshot", "cache_seconds", "snapshot_cache_seconds"),
    ("health", "reaper_interval_seconds", "reaper_interval_seconds"),
    ("health", "watchdog_interval_seconds", "watchdog_interval_seconds"),
    ("health", "reconciler_interval_seconds", "reconciler_interval_seconds"),
    ("health", "watchdog_strikes", "watchdog_strikes"),
]


@dataclass
class Settings:
    host: str = "127.0.0.1"  # Off loopback needs a token or Access.
    port: int = 9100
    api_token: str = ""
    image_tag: str = "pairtab/browser:latest"
    browser_driver: str = "cdp"

    captcha: dict[str, Any] = field(default_factory=dict)
    logging: dict[str, Any] = field(
        default_factory=lambda: {
            "access_filter": True,
            "container_filter": True,
            "extra_drop_patterns": [],
        }
    )

    pool_idle_seconds: int = 300  # 0 disables.
    pool_agent_idle_seconds: int = 30

    base_vnc_port: int = 6080
    base_cdp_port: int = 9222
    base_display: int = 100
    base_local_proxy_port: int = 8128
    base_mitm_port: int = 8228

    profiles_root: Path = field(
        default_factory=lambda: Path.home() / ".pairtab" / "profiles"
    )
    profiles: dict[str, Any] = field(default_factory=dict)
    default_proxy: str | None = None

    record_screenshots: bool = True
    record_fullpage: bool = True
    # Host path for Docker bind mounts when this process is containerized.
    host_profiles_root: Path | None = None

    default_ttl_seconds: int = 600
    max_ttl_seconds: int = 7200

    snapshot_cache_seconds: float = 1.0

    per_browser_mem_gb: int = 4
    per_browser_cpu_count: int = 2
    per_browser_pids_limit: int = 2048

    dashboard_origin: str = "http://127.0.0.1:9001"

    reaper_interval_seconds: int = 15
    watchdog_interval_seconds: int = 30
    reconciler_interval_seconds: int = 60
    watchdog_strikes: int = 3

    @classmethod
    def load(cls, config_path: str | None = None) -> Settings:
        s = cls()

        path = config_path or os.environ.get("PAIRTAB_CONFIG")
        data = (
            (yaml.safe_load(Path(path).read_text()) or {})
            if path and Path(path).exists()
            else {}
        )
        for section, key, attr in _YAML_KEYS:
            block = data
            for part in filter(None, section.split(".")):
                block = block.get(part) or {}
            if key in block:
                default = getattr(s, attr)
                setattr(
                    s,
                    attr,
                    type(default)(block[key])
                    if isinstance(default, (int, float))
                    else block[key],
                )
        if "profiles_root" in data:
            s.profiles_root = Path(str(data["profiles_root"])).expanduser()
        if isinstance(data.get("profiles"), dict):
            s.profiles = data["profiles"]
        if "default_proxy" in data:
            s.default_proxy = (
                str(data["default_proxy"]).strip() if data["default_proxy"] else None
            )
        if data.get("captcha"):
            s.captcha = data["captcha"]
        if data.get("logging"):
            s.logging = {**s.logging, **data["logging"]}

        env = os.environ
        s.host = env.get("PAIRTAB_HOST", s.host)
        s.api_token = (env.get("PAIRTAB_API_TOKEN") or s.api_token).strip()
        s.port = _env_int(env, "PAIRTAB_PORT", s.port)
        s.image_tag = env.get("PAIRTAB_IMAGE_TAG", s.image_tag)
        s.browser_driver = env.get("PAIRTAB_BROWSER_DRIVER", s.browser_driver)
        s.pool_idle_seconds = _env_int(
            env, "PAIRTAB_POOL_IDLE_SECONDS", s.pool_idle_seconds
        )
        s.pool_agent_idle_seconds = _env_int(
            env, "PAIRTAB_POOL_AGENT_IDLE_SECONDS", s.pool_agent_idle_seconds
        )
        s.dashboard_origin = env.get("PAIRTAB_DASHBOARD_ORIGIN", s.dashboard_origin)
        if "PAIRTAB_PROFILES_ROOT" in env:
            s.profiles_root = Path(env["PAIRTAB_PROFILES_ROOT"]).expanduser()
        if "PAIRTAB_HOST_PROFILES_ROOT" in env:
            s.host_profiles_root = Path(env["PAIRTAB_HOST_PROFILES_ROOT"]).expanduser()
        if "PAIRTAB_DEFAULT_PROXY" in env:
            s.default_proxy = env["PAIRTAB_DEFAULT_PROXY"].strip() or None
        for key, attr in RECORD_ENV_KEYS.items():
            setattr(s, attr, env_bool(env.get(key), getattr(s, attr)))

        s.profiles_root.mkdir(parents=True, exist_ok=True)
        if s.host_profiles_root is None:
            s.host_profiles_root = s.profiles_root
        return s


def is_loopback(host: str) -> bool:
    h = host.strip().strip("[]").lower()
    if h == "localhost":
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def exposure_error(s: Settings, *, access_enabled: bool) -> str | None:
    if is_loopback(s.host):
        return None
    if not (s.api_token or access_enabled):
        return (
            f"PAIRTAB_HOST={s.host} exposes the API beyond this machine without auth. "
            "Set PAIRTAB_API_TOKEN (or Cloudflare Access), or bind PAIRTAB_HOST=127.0.0.1."
        )
    if s.dashboard_origin.strip() == "*":
        return (
            f"PAIRTAB_HOST={s.host} with PAIRTAB_DASHBOARD_ORIGIN=* lets any website call "
            "the API. Set PAIRTAB_DASHBOARD_ORIGIN to the dashboard URL."
        )
    return None
