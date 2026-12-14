from __future__ import annotations

import asyncio
import math
import random
from collections.abc import Awaitable, Callable
from typing import Any

MouseSend = Callable[..., Awaitable[Any]]

SPEEDS = {"fast": 0.55, "normal": 1.0, "careful": 1.6}
# speed="human": a fresh scale per action, drawn from this range (fast .. careful).
HUMAN_SPEED_RANGE = (0.6, 1.6)
WHEEL_NOTCH = 100.0
BUTTON_MASKS = {"left": 1, "right": 2, "middle": 4}


def speed_scale(speed: str | None, rng: random.Random | None = None) -> float:
    name = (speed or "normal").strip().lower()
    if name in ("human", "random"):
        lo, hi = HUMAN_SPEED_RANGE
        return (rng or random).triangular(lo, hi, 1.0)
    return SPEEDS.get(name, 1.0)


def button_mask(button: str | None) -> int:
    return BUTTON_MASKS.get((button or "left").strip().lower(), 1)


def mask_button(mask: int) -> str:
    for name, bit in BUTTON_MASKS.items():
        if mask & bit:
            return name
    return "none"


def move_duration(dist: float, width: float, scale: float, rng: random.Random) -> float:
    w = max(float(width), 8.0)
    t = 0.09 + 0.11 * math.log2(dist / w + 1.0)
    t *= scale * rng.uniform(0.85, 1.2)
    return max(0.06, min(t, 1.8))


def _ease(t: float) -> float:
    return t * t * t * (10 - 15 * t + 6 * t * t)


def _bezier(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    t: float,
) -> tuple[float, float]:
    u = 1 - t
    a, b, c, d = u * u * u, 3 * u * u * t, 3 * u * t * t, t * t * t
    return (
        a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0],
        a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1],
    )


def _segment(
    start: tuple[float, float],
    end: tuple[float, float],
    duration: float,
    rng: random.Random,
) -> list[tuple[float, float, float]]:
    sx, sy = start
    ex, ey = end
    dx, dy = ex - sx, ey - sy
    dist = math.hypot(dx, dy)
    if dist < 1.0:
        return [(ex, ey, max(duration, 0.0))]
    px, py = -dy / dist, dx / dist
    spread = min(dist * rng.uniform(0.08, 0.25), 120.0)
    bow1 = rng.uniform(-1, 1) * spread
    bow2 = rng.uniform(-1, 1) * spread * 0.6
    c1 = (
        sx + dx * rng.uniform(0.2, 0.4) + px * bow1,
        sy + dy * rng.uniform(0.2, 0.4) + py * bow1,
    )
    c2 = (
        sx + dx * rng.uniform(0.6, 0.8) + px * bow2,
        sy + dy * rng.uniform(0.6, 0.8) + py * bow2,
    )
    hz = rng.uniform(60, 120)
    steps = max(3, int(duration * hz))
    base = duration / steps
    out = []
    for i in range(1, steps + 1):
        x, y = _bezier((sx, sy), c1, c2, (ex, ey), _ease(i / steps))
        if i < steps:
            x += rng.gauss(0, 0.35)
            y += rng.gauss(0, 0.35)
        out.append((x, y, base * rng.uniform(0.7, 1.3)))
    return out


def plan_path(
    start: tuple[float, float],
    end: tuple[float, float],
    *,
    width: float = 20.0,
    scale: float = 1.0,
    rng: random.Random | None = None,
) -> list[tuple[float, float, float]]:
    rng = rng or random.Random()
    dist = math.hypot(end[0] - start[0], end[1] - start[1])
    total = move_duration(dist, width, scale, rng)
    if dist > 220 and rng.random() < 0.35:
        ux = (end[0] - start[0]) / dist
        uy = (end[1] - start[1]) / dist
        over = min(dist * rng.uniform(0.03, 0.07), 28.0)
        miss = (
            end[0] + ux * over + rng.gauss(0, 3),
            end[1] + uy * over + rng.gauss(0, 3),
        )
        main = _segment(start, miss, total * 0.85, rng)
        fix = _segment(miss, end, max(0.08, total * 0.3), rng)
        return main + fix
    return _segment(start, end, total, rng)


def pick_point(
    x: float,
    y: float,
    w: float,
    h: float,
    rng: random.Random | None = None,
) -> tuple[float, float]:
    rng = rng or random.Random()
    cx, cy = x + w / 2, y + h / 2
    mx, my = max(w * 0.18, 1.0), max(h * 0.18, 1.0)
    px = min(max(rng.gauss(cx, w / 7), x + mx), x + w - mx) if w > 2 else cx
    py = min(max(rng.gauss(cy, h / 7), y + my), y + h - my) if h > 2 else cy
    return px, py


def key_delay(min_delay: float, max_delay: float, ch: str, rng: random.Random) -> float:
    lo, hi = sorted((max(min_delay, 0.0), max(max_delay, 0.0)))
    d = rng.triangular(lo, hi, lo + (hi - lo) * 0.3)
    if ch in " .,;:!?\n" and rng.random() < 0.3:
        d += rng.uniform(0.05, 0.25) * (hi if hi > 0 else 0.3)
    return d


class HumanPointer:
    def __init__(self, rng: random.Random | None = None) -> None:
        self._rng = rng or random.Random()
        self._pos: dict[Any, tuple[float, float]] = {}
        self._held: dict[Any, int] = {}

    def position(self, key: Any) -> tuple[float, float] | None:
        return self._pos.get(key)

    def held(self, key: Any) -> int:
        return self._held.get(key, 0)

    def _start(self, key: Any, vw: float, vh: float) -> tuple[float, float]:
        pos = self._pos.get(key)
        if pos is not None:
            return pos
        # First use on this tab: somewhere plausible, not (0, 0).
        r = self._rng
        return (vw * r.uniform(0.3, 0.7), vh * r.uniform(0.35, 0.75))

    async def move(
        self,
        send: MouseSend,
        key: Any,
        x: float,
        y: float,
        *,
        width: float = 20.0,
        speed: str = "normal",
        viewport: tuple[float, float] = (1280.0, 800.0),
        buttons: int | None = None,
        scale: float | None = None,
    ) -> None:
        if buttons is None:
            buttons = self._held.get(key, 0)
        if scale is None:
            scale = speed_scale(speed, self._rng)
        start = self._start(key, *viewport)
        plan = plan_path(start, (x, y), width=width, scale=scale, rng=self._rng)
        for px, py, delay in plan:
            await asyncio.sleep(delay)
            await send(
                "mouseMoved", px, py, buttons=buttons, button=mask_button(buttons)
            )
            self._pos[key] = (px, py)
        self._pos[key] = (x, y)

    async def down(
        self,
        send: MouseSend,
        key: Any,
        *,
        button: str = "left",
        viewport: tuple[float, float] = (1280.0, 800.0),
    ) -> tuple[float, float]:
        x, y = self._start(key, *viewport)
        self._pos[key] = (x, y)
        mask = self._held.get(key, 0) | button_mask(button)
        await send("mousePressed", x, y, button=button, buttons=mask, click_count=1)
        self._held[key] = mask
        return x, y

    async def up(
        self,
        send: MouseSend,
        key: Any,
        *,
        button: str = "left",
        viewport: tuple[float, float] = (1280.0, 800.0),
    ) -> tuple[float, float]:
        x, y = self._start(key, *viewport)
        self._pos[key] = (x, y)
        mask = self._held.get(key, 0) & ~button_mask(button)
        await send("mouseReleased", x, y, button=button, buttons=mask, click_count=1)
        if mask:
            self._held[key] = mask
        else:
            self._held.pop(key, None)
        return x, y

    async def drag(
        self,
        send: MouseSend,
        key: Any,
        start: tuple[float, float],
        end: tuple[float, float],
        *,
        width: float = 20.0,
        speed: str = "normal",
        viewport: tuple[float, float] = (1280.0, 800.0),
        button: str = "left",
    ) -> float:
        # The button is always released, even if a send fails.
        r = self._rng
        scale = speed_scale(speed, r)
        await self.move(
            send,
            key,
            start[0],
            start[1],
            width=width,
            viewport=viewport,
            buttons=0,
            scale=scale,
        )
        await asyncio.sleep(r.uniform(0.06, 0.2) * scale)
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        await self.down(send, key, button=button, viewport=viewport)
        try:
            await asyncio.sleep(r.uniform(0.09, 0.26) * scale)
            await self.move(
                send,
                key,
                end[0],
                end[1],
                width=width,
                viewport=viewport,
                scale=scale * r.uniform(1.15, 1.45),
            )
            await asyncio.sleep(r.uniform(0.06, 0.2) * scale)
        finally:
            await self.up(send, key, button=button, viewport=viewport)
        return loop.time() - t0

    async def click(
        self,
        send: MouseSend,
        key: Any,
        x: float,
        y: float,
        *,
        width: float = 20.0,
        speed: str = "normal",
        viewport: tuple[float, float] = (1280.0, 800.0),
        button: str = "left",
        click_count: int = 1,
    ) -> None:
        r = self._rng
        scale = speed_scale(speed, r)
        await self.move(send, key, x, y, width=width, viewport=viewport, scale=scale)
        await asyncio.sleep(r.uniform(0.06, 0.22) * scale)
        mask = button_mask(button)
        for n in range(1, max(1, int(click_count)) + 1):
            await send("mousePressed", x, y, button=button, buttons=mask, click_count=n)
            await asyncio.sleep(r.uniform(0.055, 0.14))
            await send("mouseReleased", x, y, button=button, buttons=0, click_count=n)
            if n < click_count:
                await asyncio.sleep(r.uniform(0.08, 0.16))

    async def wheel(
        self,
        send: MouseSend,
        key: Any,
        delta_y: float,
        *,
        viewport: tuple[float, float] = (1280.0, 800.0),
    ) -> None:
        x, y = self._start(key, *viewport)
        self._pos[key] = (x, y)
        r = self._rng
        remaining = float(delta_y)
        while abs(remaining) >= 1:
            step = math.copysign(min(WHEEL_NOTCH, abs(remaining)), remaining)
            await send("mouseWheel", x, y, delta_x=0.0, delta_y=step)
            remaining -= step
            await asyncio.sleep(r.uniform(0.025, 0.07))
