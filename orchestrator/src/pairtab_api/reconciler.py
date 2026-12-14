# PENDING slots are left alone; their container may not exist yet.

from __future__ import annotations

import asyncio
import logging
import re

import docker.errors

from pairtab_api.config import Settings
from pairtab_api.pool import BrowserPool, SlotState

_LOG = logging.getLogger(__name__)

_NAME_RE = re.compile(r"^pairtab-(\d+)$")


async def reconcile_once(pool: BrowserPool) -> None:
    try:
        containers = await asyncio.to_thread(_list_pairtab_containers, pool)
    except docker.errors.DockerException as e:
        _LOG.warning("reconciler: docker ps failed: %s", e)
        return

    docker_names = {name for name, _ in containers}

    pool_slots = pool.list_browsers()
    tracked_names = {s.container_name for s in pool_slots}
    active_pool_slots = {
        s.container_name: s
        for s in pool_slots
        if s.state in (SlotState.READY, SlotState.LEASED)
    }

    orphans = docker_names - tracked_names
    for name in orphans:
        if not _NAME_RE.match(name):
            continue
        await pool.adopt_orphan_removal(name)

    for cname, slot in active_pool_slots.items():
        if cname not in docker_names:
            _LOG.warning(
                "Reconciler: slot %d (%s) missing in Docker, marking FAILED",
                slot.id,
                cname,
            )
            await pool.mark_failed(slot, "container_gone")


async def reconcile_loop(pool: BrowserPool, settings: Settings) -> None:
    interval = settings.reconciler_interval_seconds
    while True:
        try:
            await asyncio.sleep(interval)
            await reconcile_once(pool)
        except asyncio.CancelledError:
            break
        except Exception as e:  # noqa: BLE001
            _LOG.exception("reconcile loop crashed: %s", e)


def _list_pairtab_containers(pool: BrowserPool) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    try:
        for c in pool.client.containers.list(all=True):
            if not c.name:
                continue
            if _NAME_RE.match(c.name):
                out.append((c.name, c.id))
    except docker.errors.DockerException as e:
        _LOG.warning("docker ps failed in reconciler: %s", e)
    return out
