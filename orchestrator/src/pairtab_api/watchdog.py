from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from pairtab_api.config import Settings
from pairtab_api.driver import DriverError
from pairtab_api.pool import BrowserPool, Slot, SlotState

_LOG = logging.getLogger(__name__)

EventSink = Callable[[dict[str, Any]], Awaitable[None]]


async def watchdog_loop(
    pool: BrowserPool,
    settings: Settings,
    event_sink: EventSink | None = None,
) -> None:
    sink = event_sink or (lambda evt: asyncio.sleep(0))
    interval = settings.watchdog_interval_seconds
    strikes_threshold = settings.watchdog_strikes

    while True:
        try:
            await asyncio.sleep(interval)
            await _watchdog_pass(pool, strikes_threshold, sink)
        except asyncio.CancelledError:
            break
        except Exception as e:  # noqa: BLE001
            _LOG.exception("watchdog pass crashed: %s", e)


async def _watchdog_pass(
    pool: BrowserPool,
    strikes_threshold: int,
    sink: EventSink,
) -> None:
    slots = [s for s in pool.list_active() if s.driver is not None]
    if not slots:
        return

    coros = [_probe_one(s) for s in slots]
    results = await asyncio.gather(*coros, return_exceptions=True)

    for slot, ok in zip(slots, results, strict=True):
        is_alive = ok is True
        if is_alive:
            if slot.unhealthy_strikes > 0:
                slot.unhealthy_strikes = 0
                _LOG.info("Slot %d recovered", slot.id)
                await _safe_emit(
                    sink,
                    {
                        "type": "browser.recovered",
                        "browser_id": slot.id,
                    },
                )
        else:
            slot.unhealthy_strikes += 1
            err = ok if isinstance(ok, BaseException) else "probe returned False"
            _LOG.warning(
                "Slot %d unhealthy (strike %d/%d): %s",
                slot.id,
                slot.unhealthy_strikes,
                strikes_threshold,
                err,
            )
            if slot.unhealthy_strikes >= strikes_threshold:
                _LOG.error(
                    "Slot %d evicted after %d unhealthy probes",
                    slot.id,
                    strikes_threshold,
                )
                await pool.mark_failed(slot, "watchdog_unhealthy")


async def _probe_one(slot: Slot) -> bool:
    if slot.state not in (SlotState.READY, SlotState.LEASED):
        return True
    if slot.driver is None:
        return True
    try:
        await slot.driver._live()
        return True
    except DriverError as e:
        _LOG.debug("Slot %d _live() raised: %s", slot.id, e)
        return False
    except Exception as e:  # noqa: BLE001
        _LOG.debug("Slot %d probe error: %s", slot.id, e)
        return False


async def _safe_emit(sink: EventSink, event: dict[str, Any]) -> None:
    try:
        await sink(event)
    except Exception as e:  # noqa: BLE001
        _LOG.debug("watchdog emit failed: %s", e)
