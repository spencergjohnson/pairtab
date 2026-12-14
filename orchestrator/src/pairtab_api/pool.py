# Docker calls are never made under self._lock.

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import secrets
import shutil
import socket
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiohttp
import docker
import docker.errors

from pairtab_api.attention import merge_attention
from pairtab_api.config import Settings
from pairtab_api.driver import BrowserDriver
from pairtab_api.fingerprint_profile import (
    SCREEN_AVAIL_INSET,
    FingerprintInfo,
    ensure_fingerprint,
    generate_fingerprint,
    profile_fingerprint_path,
)
from pairtab_api.geo_lookup import (
    GeoInfo,
    profile_geo_path,
    proxy_fingerprint,
    read_geo,
    write_geo,
)
from pairtab_api.mitm import FLOWS_FILE, ensure_ca, reset_flows
from pairtab_api.profile_meta import read_profile_label
from pairtab_api.proxy_url import (
    clear_profile_proxy,
    gost_upstream_url,
    is_valid_profile_name,
    normalize_proxy_url,
    proxies_equal,
    proxy_needs_gost,
    read_profile_proxy,
    redact_proxy_url,
    write_profile_proxy,
)

if TYPE_CHECKING:
    from docker.models.containers import Container

    from pairtab_api.captcha import CaptchaSolver

_LOG = logging.getLogger(__name__)


class SlotState(str, Enum):  # noqa: UP042
    PENDING = "pending"
    READY = "ready"
    LEASED = "leased"
    TERMINATING = "terminating"
    FAILED = "failed"


_BUSY = {
    SlotState.PENDING: "currently being spawned",
    SlotState.LEASED: "already leased",
    SlotState.FAILED: "being recovered",
    SlotState.TERMINATING: "currently terminating",
}

# Driver challenge kinds mapped to the dashboard's assist kinds.
_ATTENTION_KINDS = {
    "recaptcha_v2": "google_sorry",
    "recaptcha_v3": "google_sorry",
    "cf_interstitial": "captcha",
    "turnstile": "captcha",
    "press_hold": "captcha",
}


def _is_removal_in_progress(err: Exception) -> bool:
    msg = str(err).lower()
    return "already in progress" in msg or "removal of container" in msg


def _port_in_use(port: int, host: str = "127.0.0.1", timeout: float = 0.5) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        try:
            return s.connect_ex((host, port)) == 0
        except OSError:
            return False


@dataclass
class Slot:
    id: int
    container_name: str
    display_num: int
    cdp_port: int
    vnc_port: int
    profile: str | None = None  # None: anonymous, terminates on release
    user_data_dir: str = ""
    # Egress proxy URL (may include credentials). Changing it needs a respawn.
    proxy: str | None = None
    local_proxy_port: int | None = None
    mitm_port: int = 0
    driver: BrowserDriver | None = None
    state: SlotState = SlotState.PENDING
    created_at: float = 0.0
    last_used: float = 0.0
    lease_id: str = ""
    leased_by: str = ""
    expires_at: float = 0.0
    ttl: int = 0
    revoked: bool = False  # set by force-release; the holder's next call gets 410
    unhealthy_strikes: int = 0
    geo: GeoInfo | None = None
    fingerprint: FingerprintInfo | None = None
    attention: dict[str, Any] | None = None
    recording_dir: str | None = None
    # Server-owned tape (POST /recording/start); every teardown path finalizes it.
    recording: bool = False


def _slot_ports(slot: Slot) -> list[int]:
    ports = [
        slot.vnc_port,
        slot.cdp_port,
        slot.mitm_port,
        5900 + slot.display_num,
    ]
    if slot.local_proxy_port:
        ports.append(slot.local_proxy_port)
    return [p for p in ports if p > 0]


EventSink = Callable[[dict[str, Any]], Awaitable[None]]


class ProfileBusy(Exception):
    pass


class BrowserPool:
    FINALIZE_TIMEOUT_S = 45.0

    def __init__(
        self,
        settings: Settings,
        event_sink: EventSink | None = None,
        solver: CaptchaSolver | None = None,
    ) -> None:
        self.s = settings
        self._slots: dict[int, Slot] = {}
        self._lease_index: dict[str, int] = {}
        self._lock = asyncio.Lock()
        self._event_sink = event_sink or (lambda evt: asyncio.sleep(0))
        self._solver = solver
        self.client = docker.DockerClient.from_env()

    async def stop(self) -> None:
        async with self._lock:
            slots = list(self._slots.values())
            self._slots.clear()
            self._lease_index.clear()
        for slot in slots:
            await self._detach_driver(slot, quit_chrome=True)
            await self._stop_container_unlocked(slot)
        _LOG.info("Pool stopped.")

    def _effective_proxy(
        self, profile: str | None, requested: str | None
    ) -> str | None:
        if normalize_proxy_url(requested) is not None:
            return normalize_proxy_url(requested)
        if profile:
            cfg = normalize_proxy_url((self.s.profiles.get(profile) or {}).get("proxy"))
            if cfg is not None:
                return cfg
            disk = read_profile_proxy(self.s.profiles_root, profile)
            if disk is not None:
                return disk
        return normalize_proxy_url(self.s.default_proxy)

    def slot_dir(self, sid: int) -> Path:
        return self.s.profiles_root / "_slots" / str(sid)

    def list_profiles(self, label: str | None = None) -> list[dict[str, Any]]:
        want = (label or "").strip().lower() or None
        if want not in (None, "human", "agent"):
            raise ValueError('label must be "human" or "agent"')
        root = self.s.profiles_root
        names = {str(k) for k in self.s.profiles if is_valid_profile_name(str(k))}
        if root.is_dir():
            names |= {
                c.name
                for c in root.iterdir()
                if c.is_dir() and is_valid_profile_name(c.name)
            }
        out: list[dict[str, Any]] = []
        for name in sorted(names):
            row_label = read_profile_label(root, name)
            if want is not None and row_label != want:
                continue
            proxy = normalize_proxy_url((self.s.profiles.get(name) or {}).get("proxy"))
            geo = read_geo(profile_geo_path(root, name))
            out.append(
                {
                    "name": name,
                    "proxy": redact_proxy_url(
                        proxy if proxy is not None else read_profile_proxy(root, name)
                    ),
                    "geo": geo
                    and {
                        "city": geo.city or None,
                        "timezone": geo.timezone or None,
                        "country_code": geo.country_code or None,
                    },
                    "label": row_label,
                }
            )
        return out

    def _clamp_ttl(self, ttl: int | None) -> int:
        want = ttl if ttl and ttl > 0 else self.s.default_ttl_seconds
        return min(want, self.s.max_ttl_seconds)

    async def rent(
        self,
        profile: str | None = None,
        ttl: int | None = None,
        proxy: str | None = None,
        clear_proxy: bool = False,
        leased_by: str | None = None,
    ) -> Slot:
        ttl = self._clamp_ttl(ttl)
        if clear_proxy:
            if profile:
                clear_profile_proxy(self.s.profiles_root, profile)
            own = None
        else:
            own = self._effective_proxy(profile, proxy)
            if profile and (norm := normalize_proxy_url(proxy)) is not None:
                write_profile_proxy(self.s.profiles_root, profile, norm)
        if profile:
            geo = read_geo(profile_geo_path(self.s.profiles_root, profile))
            fp_path = profile_fingerprint_path(self.s.profiles_root, profile)
            fingerprint = ensure_fingerprint(fp_path, seed=profile)
        else:
            geo, fingerprint = None, generate_fingerprint()

        reuse = to_stop = None
        async with self._lock:
            pinned = self._find_pinned(profile) if profile else None
            if pinned is not None:
                if pinned.state != SlotState.READY:
                    raise ProfileBusy(f"Profile '{profile}' is {_BUSY[pinned.state]}")
                if proxies_equal(pinned.proxy, own):
                    reuse = pinned
                else:
                    pinned.state = SlotState.TERMINATING
                    to_stop = pinned

        if reuse is not None:
            await self._refresh_spoofs(reuse, geo, fingerprint)
            async with self._lock:
                if reuse.state != SlotState.READY:
                    raise ProfileBusy(
                        f"Profile '{profile}' became unavailable during rent"
                    )
                return await self._issue_lease(reuse, ttl, leased_by=leased_by)

        if to_stop is not None:
            _LOG.info(
                "Profile '%s': proxy changed (was %s, want %s); recycling",
                profile,
                redact_proxy_url(to_stop.proxy),
                redact_proxy_url(own),
            )
            await self._stop_and_emit_terminate(to_stop)

        slot = await self._spawn(
            profile=profile, proxy=own, geo=geo, fingerprint=fingerprint
        )
        if geo and slot.driver:
            await slot.driver.apply_geo_spoof(geo)
        async with self._lock:
            return await self._issue_lease(slot, ttl, leased_by=leased_by)

    async def _refresh_spoofs(
        self, slot: Slot, geo: GeoInfo | None, fingerprint: FingerprintInfo
    ) -> None:
        slot.fingerprint = fingerprint
        drv = slot.driver
        if drv is None:
            return
        drv.set_fingerprint(fingerprint)
        try:
            if geo:
                slot.geo = geo
                drv.set_geo(geo)
                await drv.apply_geo_spoof(geo)
            else:
                await drv.reinject_stealth()
        except Exception as e:  # noqa: BLE001
            _LOG.warning("Re-applying spoofs on reuse failed: %s", e)

    async def set_profile_geo(self, slot: Slot, geo: GeoInfo) -> GeoInfo:
        if not slot.profile:
            raise ValueError("geo can only be saved on a named profile")
        if slot.proxy:
            geo.proxy_fingerprint = proxy_fingerprint(slot.proxy)
        write_geo(profile_geo_path(self.s.profiles_root, slot.profile), geo)
        slot.geo = geo
        if slot.driver:
            slot.driver.set_geo(geo)
            await slot.driver.apply_geo_spoof(geo)
        return geo

    async def claim(
        self, browser_id: int, ttl: int | None = None, leased_by: str | None = None
    ) -> Slot:
        ttl = self._clamp_ttl(ttl)
        async with self._lock:
            slot = self._slots.get(browser_id)
            if slot is None:
                raise KeyError(f"unknown browser {browser_id}")
            if slot.state not in (SlotState.READY, SlotState.LEASED):
                raise ProfileBusy(
                    f"Browser {browser_id} is not claimable (state={slot.state.value})"
                )
            if slot.lease_id:
                self._lease_index.pop(slot.lease_id, None)
                await self._emit(
                    {
                        "type": "browser.released",
                        "browser_id": slot.id,
                        "profile": slot.profile,
                        "force": True,
                    }
                )
            return await self._issue_lease(slot, ttl, leased_by=leased_by)

    async def release(
        self,
        lease_id: str | None,
        force: bool = False,
        terminate: bool = False,
        browser_id: int | None = None,
    ) -> dict[str, Any]:
        async with self._lock:
            sid = self._lease_index.get(lease_id) if lease_id else None
            slot = self._slots.get(sid) if sid is not None else None
            leftover = (
                self._slots.get(browser_id)
                if browser_id is not None and terminate
                else None
            )
        result = None
        if slot is not None:
            result = await self._release(
                slot,
                lambda: self._lease_index.get(lease_id) == slot.id,
                force=force,
                terminate=terminate,
            )
        elif leftover is not None:
            result = await self._release(
                leftover,
                lambda: leftover.state == SlotState.READY,
                force=True,
                terminate=True,
            )
        return result or {"status": "unknown" if lease_id else "no-op"}

    async def release_by_browser(
        self, browser_id: int, force: bool = False, terminate: bool = False
    ) -> dict[str, Any]:
        slot = self._slots.get(browser_id)
        result = (
            await self._release(slot, lambda: True, force=force, terminate=terminate)
            if slot is not None
            else None
        )
        return result or {"status": "unknown"}

    async def _release(
        self,
        slot: Slot,
        still_valid: Callable[[], bool],
        *,
        force: bool,
        terminate: bool,
        event: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        reset_last_used = self.reset_last_used_on_release(slot.profile)
        if slot.state == SlotState.LEASED:
            await self.finalize_recording(slot)
        async with self._lock:
            if slot.id not in self._slots or not still_valid():
                return None
            if event:
                await self._emit(event)
            result, to_stop = await self._release_locked(
                slot,
                force=force,
                terminate=terminate,
                reset_last_used=reset_last_used,
            )
        if to_stop is not None:
            await self._stop_and_emit_terminate(to_stop)
        return result

    async def heartbeat(self, lease_id: str) -> float | None:
        async with self._lock:
            slot = self._slots.get(self._lease_index.get(lease_id, -1))
            if not slot or slot.state != SlotState.LEASED or slot.revoked:
                return None
            slot.last_used = time.time()
            slot.expires_at = slot.last_used + (slot.ttl or self.s.default_ttl_seconds)
            return slot.expires_at

    def get(self, browser_id: int) -> Slot | None:
        return self._slots.get(browser_id)

    def list_browsers(self) -> list[Slot]:
        return list(self._slots.values())

    def list_active(self) -> list[Slot]:
        return [
            s
            for s in self._slots.values()
            if s.state in (SlotState.READY, SlotState.LEASED)
        ]

    def stats(self) -> dict[str, Any]:
        n = Counter(s.state for s in self._slots.values())
        return {
            "total": len(self._slots),
            "available": n[SlotState.READY],
            "leased": n[SlotState.LEASED],
            "pending": n[SlotState.PENDING],
            "terminating": n[SlotState.TERMINATING],
            "failed": n[SlotState.FAILED],
        }

    async def start_recording(self, slot: Slot) -> dict[str, Any] | None:
        # Call outside self._lock.
        from pairtab_api.session_bundle import forget_visit_tape, persist_visit_tape

        await self.finalize_recording(slot)
        if slot.driver is None:
            return None
        forget_visit_tape(slot=slot)
        await slot.driver.network_clear()
        await slot.driver.network_start()
        slot.recording = True
        return await persist_visit_tape(slot, self, only_if_dirty=False)

    async def finalize_recording(self, slot: Slot) -> dict[str, Any] | None:
        # Never raises. Call outside self._lock.
        active = slot.recording or (
            slot.driver is not None and slot.driver._network_buffer().enabled
        )
        slot.recording = False  # claim it: concurrent callers become no-ops
        if not active:
            return None
        from pairtab_api.session_bundle import finish_visit_tape

        try:
            info = await asyncio.wait_for(
                finish_visit_tape(slot, self),
                timeout=self.FINALIZE_TIMEOUT_S,
            )
        except Exception as e:  # noqa: BLE001
            _LOG.warning("finalize recording failed browser=%s: %s", slot.id, e)
            return None
        if info:
            await self._emit(
                {
                    "type": "recording.finished",
                    "browser_id": slot.id,
                    "profile": slot.profile,
                    "relative": info.get("relative"),
                }
            )
        return info

    async def reap_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(self.s.reaper_interval_seconds)
                await self._reap_once()
            except asyncio.CancelledError:
                break
            except Exception as e:  # noqa: BLE001
                _LOG.exception("reap error: %s", e)

    def idle_limit_for_profile(self, profile: str | None) -> int:
        if not profile:
            return 0
        if read_profile_label(self.s.profiles_root, profile) == "agent":
            return self.s.pool_agent_idle_seconds
        return self.s.pool_idle_seconds

    def reset_last_used_on_release(self, profile: str | None) -> bool:
        return (
            not profile or read_profile_label(self.s.profiles_root, profile) != "agent"
        )

    async def _reap_once(self) -> None:
        now = time.time()
        for slot in self.list_browsers():
            if (
                slot.state == SlotState.LEASED
                and slot.expires_at
                and now > slot.expires_at
            ):
                _LOG.info("Lease %s expired on browser %d", slot.lease_id[:8], slot.id)
                # The holder is gone, so the server closes its tape.
                await self._release(
                    slot,
                    lambda s=slot: s.state == SlotState.LEASED and now > s.expires_at,
                    force=False,
                    terminate=False,
                    event={
                        "type": "lease.expired",
                        "browser_id": slot.id,
                        "lease_id": slot.lease_id,
                    },
                )
            elif slot.state == SlotState.FAILED:
                await self._stop_and_emit_terminate(slot)
            elif slot.state == SlotState.READY and slot.profile and slot.last_used > 0:
                limit = self.idle_limit_for_profile(slot.profile)
                if not limit or now - slot.last_used < limit:
                    continue
                async with self._lock:
                    # slot.state can change while awaiting the lock; ty keeps the narrowing.
                    if slot.id not in self._slots or slot.state != SlotState.READY:
                        continue
                    # TERMINATING under the lock, so no rent reuses it while Docker stops it.
                    slot.state = SlotState.TERMINATING
                _LOG.info(
                    "Idle timeout on browser %d (profile=%s, idle=%.0fs, limit=%ds)",
                    slot.id,
                    slot.profile,
                    now - slot.last_used,
                    limit,
                )
                await self._stop_and_emit_terminate(slot)

    async def mark_failed(self, slot: Slot, reason: str) -> None:
        async with self._lock:
            current = self._slots.get(slot.id)
            if current is None or current.state in (
                SlotState.FAILED,
                SlotState.TERMINATING,
            ):
                return
            old_state = current.state
            current.state = SlotState.FAILED
            # Keep the lease indexed so the holder gets a clean 410 until the reaper runs.
            current.revoked = bool(current.lease_id)
        await self._emit(
            {
                "type": "browser.unhealthy",
                "browser_id": slot.id,
                "previous_state": old_state.value,
                "reason": reason,
            }
        )

    async def adopt_orphan_removal(self, container_name: str) -> None:
        await self._remove_container(container_name, wait=False)

    def _find_pinned(self, profile: str) -> Slot | None:
        return next((s for s in self._slots.values() if s.profile == profile), None)

    async def _issue_lease(
        self, slot: Slot, ttl: int, leased_by: str | None = None
    ) -> Slot:
        from pairtab_api.session_bundle import forget_visit_tape

        forget_visit_tape(slot=slot)
        slot.state = SlotState.LEASED
        slot.last_used = time.time()
        slot.revoked = False
        slot.lease_id = secrets.token_urlsafe(24)
        slot.leased_by = (leased_by or "").strip()[:64]
        slot.ttl = ttl
        slot.expires_at = slot.last_used + ttl
        self._lease_index[slot.lease_id] = slot.id
        await self._emit(
            {"type": "browser.leased", "browser_id": slot.id, "profile": slot.profile}
        )
        return slot

    async def _release_locked(
        self,
        slot: Slot,
        force: bool,
        terminate: bool = False,
        reset_last_used: bool = True,
    ) -> tuple[dict[str, Any], Slot | None]:
        # Stop the returned container after leaving the lock.
        if force and slot.state == SlotState.LEASED:
            slot.revoked = True
        self._lease_index.pop(slot.lease_id, None)
        had_attention = slot.attention is not None
        slot.state = SlotState.READY
        slot.lease_id = slot.leased_by = ""
        slot.expires_at = 0.0
        slot.ttl = 0
        # Agent profiles keep their last-drive time so READY idle does not stack on lease idle.
        if reset_last_used:
            slot.last_used = time.time()
        slot.attention = None
        slot.recording_dir = None
        if had_attention:
            await self._emit(
                {"type": "browser.attention", "browser_id": slot.id, "attention": None}
            )
        await self._emit(
            {
                "type": "browser.released",
                "browser_id": slot.id,
                "profile": slot.profile,
                "force": force,
            }
        )
        # Anonymous slots always terminate so renters never share chrome-data.
        if terminate or slot.profile is None:
            slot.state = SlotState.TERMINATING
            return {"status": "released", "force": force, "terminated": True}, slot
        return {"status": "released", "force": force, "terminated": False}, None

    async def _detach_driver(self, slot: Slot, *, quit_chrome: bool = False) -> None:
        if slot.driver is None:
            return
        await self.finalize_recording(slot)
        driver = slot.driver

        async def _do() -> None:
            if quit_chrome:
                with contextlib.suppress(Exception):
                    await driver.quit_chrome()
            await driver.close()

        try:
            await asyncio.wait_for(_do(), timeout=8.0)
        except Exception as e:  # noqa: BLE001
            _LOG.warning(
                "Detach failed for browser %s (%s); stopping the container anyway",
                slot.id,
                e,
            )
        slot.driver = None

    async def _stop_and_emit_terminate(self, slot: Slot) -> None:
        try:
            await self._detach_driver(slot, quit_chrome=True)
            await self._stop_container_unlocked(slot)
        finally:
            async with self._lock:
                # Pop only after stop, or a stuck TERMINATING slot blocks the id.
                self._slots.pop(slot.id, None)
                self._lease_index.pop(slot.lease_id, None)
            await self._emit({"type": "browser.terminated", "browser_id": slot.id})

    async def _reserve_slot(self, profile: str | None, proxy: str | None) -> Slot:
        # A just-stopped container can hold its ports; retry.
        busy: list[int] = []
        for attempt in range(4):
            if attempt:
                _LOG.warning(
                    "All candidate slots busy (attempt %d/4), retrying", attempt
                )
                await asyncio.sleep(1.0)
            overflow = False
            async with self._lock:
                reserved = {p for s in self._slots.values() for p in _slot_ports(s)}
                for sid in itertools.count():
                    if sid in self._slots:
                        continue
                    gost = proxy_needs_gost(proxy)
                    now = time.time()
                    slot = Slot(
                        id=sid,
                        container_name=f"pairtab-{sid}",
                        display_num=self.s.base_display + sid,
                        cdp_port=self.s.base_cdp_port + sid,
                        vnc_port=self.s.base_vnc_port + sid,
                        profile=profile,
                        proxy=proxy,
                        mitm_port=self.s.base_mitm_port + sid,
                        local_proxy_port=self.s.base_local_proxy_port + sid
                        if gost
                        else None,
                        created_at=now,
                        last_used=now,
                    )
                    ports = _slot_ports(slot)
                    if any(p > 65535 for p in ports):
                        overflow = True
                        break
                    busy = [p for p in ports if p in reserved or _port_in_use(p)]
                    if not busy:
                        self._slots[sid] = slot
                        return slot
                    _LOG.warning(
                        "Slot %d: port(s) %s occupied, trying the next slot", sid, busy
                    )
            if overflow:
                break
        raise RuntimeError(
            f"no free slot: host port(s) occupied ({busy}). "
            "Check `docker ps` and listeners on the VNC/CDP ports."
        )

    def _container_kwargs(
        self,
        slot: Slot,
        host_udir: Path,
        geo: GeoInfo | None,
        fingerprint: FingerprintInfo | None,
    ) -> dict[str, Any]:
        env = {
            "DISPLAY_NUM": str(slot.display_num),
            "DISPLAY": f":{slot.display_num}",
            "VNC_WEB_PORT": str(slot.vnc_port),
            "CHROME_CDP_PORT": str(slot.cdp_port),
            "CHROME_USER_DATA_DIR": "/profile/data",
            "MITM_PORT": str(slot.mitm_port),
        }
        host_root = self.s.host_profiles_root or self.s.profiles_root
        volumes = {
            str(host_udir): {"bind": "/profile/data", "mode": "rw"},
            str(host_root / "_slots" / str(slot.id)): {
                "bind": "/pairtab",
                "mode": "rw",
            },
            str(host_root / "_mitm"): {"bind": "/pairtab-ca", "mode": "ro"},
        }
        if slot.proxy:
            # gost hop for auth and for SOCKS (DNS through the tunnel).
            env["CHROME_PROXY"] = gost_upstream_url(slot.proxy) or slot.proxy
            if slot.local_proxy_port:
                env["LOCAL_PROXY_PORT"] = str(slot.local_proxy_port)
        if geo:
            env["TZ"] = geo.timezone
            env["CHROME_LANG"] = geo.locale or "en-US"
        if fingerprint is not None:
            env.update(
                CHROME_WINDOW_WIDTH=str(fingerprint.screen_width),
                CHROME_WINDOW_HEIGHT=str(fingerprint.screen_height),
                CHROME_SCREEN_AVAIL_INSET=str(SCREEN_AVAIL_INSET),
                CHROME_SCREEN_AVAIL_EDGE="bottom",
            )
        mem = f"{self.s.per_browser_mem_gb}g"
        return {
            "name": slot.container_name,
            "detach": True,
            "network_mode": "host",
            "environment": env,
            "shm_size": "2g",
            "volumes": volumes,
            # Zygote clone needs this; the default profile returns EPERM.
            "security_opt": ["seccomp=unconfined"],
            "mem_limit": mem,
            "memswap_limit": mem,
            "pids_limit": self.s.per_browser_pids_limit,
            "cpu_period": 100_000,
            "cpu_quota": self.s.per_browser_cpu_count * 100_000,
            "log_config": {
                "type": "json-file",
                "config": {"max-size": "10m", "max-file": "3"},
            },
        }

    def _attention_hook(self, slot: Slot) -> Callable[[str, str], Awaitable[None]]:

        async def hook(kind: str, message: str) -> None:
            if not kind:
                if slot.attention is None:
                    return
                slot.attention = None
            else:
                slot.attention = merge_attention(
                    slot.attention,
                    kind=_ATTENTION_KINDS.get(kind, kind),
                    message=message or "",
                    driver_kind=kind,
                )
            await self._emit(
                {
                    "type": "browser.attention",
                    "browser_id": slot.id,
                    "attention": slot.attention,
                }
            )

        return hook

    async def _spawn(
        self,
        profile: str | None,
        proxy: str | None = None,
        geo: GeoInfo | None = None,
        fingerprint: FingerprintInfo | None = None,
    ) -> Slot:
        slot = await self._reserve_slot(profile, proxy)
        started = False
        try:
            rel = (
                Path(profile, "chrome-data")
                if profile
                else Path("_ephemeral", f"slot-{slot.id}-{secrets.token_hex(4)}")
            )
            local_udir = self.s.profiles_root / rel
            local_udir.mkdir(parents=True, exist_ok=True)
            slot.user_data_dir = str(local_udir)
            host_udir = (self.s.host_profiles_root or self.s.profiles_root) / rel
            ensure_ca(self.s.profiles_root / "_mitm")
            flows = self.slot_dir(slot.id) / FLOWS_FILE
            reset_flows(flows, recording=False)
            await self._docker_run(
                self._container_kwargs(slot, host_udir, geo, fingerprint),
                slot.container_name,
            )
            started = True
            _LOG.info(
                "Spawned browser %d (container=%s, profile=%s, proxy=%s, cdp=:%d, vnc=:%d)",
                slot.id,
                slot.container_name,
                profile,
                "set" if slot.proxy else None,
                slot.cdp_port,
                slot.vnc_port,
            )
            if not await self._wait_ready(slot.cdp_port, timeout=60):
                raise RuntimeError("Chrome CDP failed to become ready")

            driver = BrowserDriver(
                slot_id=slot.id,
                container_name=slot.container_name,
                port=slot.cdp_port,
                display_num=slot.display_num,
                docker_client=self.client,
                solver=self._solver,
                user_data_dir=str(local_udir),
                driver=self.s.browser_driver,
                flows_path=flows,
            )
            if geo:
                driver.set_geo(geo)
            if fingerprint is not None:
                driver.set_fingerprint(fingerprint)
                slot.fingerprint = fingerprint
            driver.set_attention_hook(self._attention_hook(slot))
            driver.settings = self.s
            await driver.attach()

            async with self._lock:
                slot.driver = driver
                slot.geo = geo
                slot.state = SlotState.READY
                slot.last_used = time.time()
            await self._emit(
                {
                    "type": "browser.created",
                    "browser_id": slot.id,
                    "profile": profile,
                    "vnc_port": slot.vnc_port,
                    "cdp_port": slot.cdp_port,
                }
            )
            return slot
        except Exception:
            if started:
                await self._stop_container_unlocked(slot)
            async with self._lock:
                self._slots.pop(slot.id, None)
            raise

    async def _docker_run(
        self, run_kwargs: dict[str, Any], container_name: str
    ) -> Container:
        # On a name conflict, remove the stale container and retry once.

        def run() -> Awaitable[Container]:
            return asyncio.to_thread(
                self.client.containers.run, self.s.image_tag, **run_kwargs
            )

        try:
            return await run()
        except docker.errors.APIError as e:
            if e.status_code != 409:
                raise
        _LOG.warning(
            "Container name %s already in use; removing the stale container",
            container_name,
        )
        await self._remove_container(container_name)
        return await run()

    async def _wait_ready(self, cdp_port: int, timeout: int = 60) -> bool:
        deadline = time.time() + timeout
        url = f"http://127.0.0.1:{cdp_port}/json/version"
        async with aiohttp.ClientSession() as session:
            while time.time() < deadline:
                try:
                    async with session.get(
                        url, timeout=aiohttp.ClientTimeout(total=2)
                    ) as resp:
                        if resp.status == 200:
                            return True
                except (TimeoutError, aiohttp.ClientError):
                    pass
                await asyncio.sleep(1)
        return False

    async def _remove_container(
        self, name: str, *, stop: bool = False, wait: bool = True
    ) -> None:
        try:
            container = await asyncio.to_thread(self.client.containers.get, name)
            if stop:
                try:
                    await asyncio.to_thread(container.stop, timeout=10)
                except docker.errors.APIError as e:
                    _LOG.debug("container.stop(%s) ignored: %s", name, e)
            await asyncio.to_thread(container.remove, force=True)
            _LOG.info("Removed container %s", name)
        except docker.errors.NotFound:
            pass
        except docker.errors.APIError as e:
            if _is_removal_in_progress(e):
                if wait:
                    await self._wait_container_gone(name)
            else:
                _LOG.warning("Removing container %s failed: %s", name, e)
        except docker.errors.DockerException as e:
            _LOG.warning("Removing container %s failed: %s", name, e)

    async def _stop_container_unlocked(self, slot: Slot) -> None:
        await self._remove_container(slot.container_name, stop=True)
        if slot.profile is None and "_ephemeral" in slot.user_data_dir:
            shutil.rmtree(slot.user_data_dir, ignore_errors=True)

    async def _wait_container_gone(self, name: str, timeout: float = 15.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                await asyncio.to_thread(self.client.containers.get, name)
            except docker.errors.DockerException:
                return
            await asyncio.sleep(0.25)

    async def _emit(self, event: dict[str, Any]) -> None:
        try:
            await self._event_sink(event)
        except Exception as e:  # noqa: BLE001
            _LOG.debug("event sink error: %s", e)
