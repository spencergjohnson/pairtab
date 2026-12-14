from __future__ import annotations

import asyncio
import base64
import contextlib
import inspect
import json
import random
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web

import pairtab_api.driver as driver_mod
from pairtab_api import captcha
from pairtab_api.captcha import CapsolverAdapter, build_solver
from pairtab_api.driver import BrowserDriver, DriverError
from pairtab_api.drivers import Driver, Frame, ScriptError
from pairtab_api.drivers import cdp as cdp_mod
from pairtab_api.drivers.cdp import CdpDriver
from pairtab_api.geo_lookup import GeoInfo
from pairtab_api.human_input import HumanPointer
from tests.fake_driver import FakeDriver, jpeg, slot_driver, write_flows

SHOP = "https://shop.example/cart"
CAPTCHA = "https://captcha.example/frame"
_real_sleep = asyncio.sleep


@pytest.fixture
def fast_sleep(monkeypatch: pytest.MonkeyPatch) -> None:

    async def fast(_s: float = 0, result: Any = None) -> Any:
        await _real_sleep(0)
        return result

    monkeypatch.setattr(asyncio, "sleep", fast)


class FakeCdp:
    def __init__(self, chrome: Chrome) -> None:
        self.chrome = chrome
        self.closed = False
        self.sent: list[tuple[str, dict[str, Any], str | None]] = []
        self.listeners: dict[str, list[Callable[..., None]]] = {}

    def on(self, method: str, listener: Callable[..., None]) -> None:
        self.listeners.setdefault(method, []).append(listener)

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        self.closed = True

    async def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        session: str | None = None,
        timeout: float = 10.0,
    ) -> Any:
        params = params or {}
        self.sent.append((method, params, session))
        if method == "Target.attachToTarget":
            info = next(
                t for t in self.chrome.tabs if t["targetId"] == params["targetId"]
            )
            self.fire("Target.attachedToTarget", sessionId="S1", targetInfo=info)
        reply = self.chrome.replies.get(method, {})
        if isinstance(reply, Exception):
            raise reply
        return reply(params) if callable(reply) else reply

    def fire(self, method: str, parent: str | None = None, **params: Any) -> None:
        for fn in self.listeners.get(method, []):
            fn(params, parent)

    def wire(self, method: str) -> list[dict[str, Any]]:
        return [p for m, p, _ in self.sent if m == method]


class Chrome:
    def __init__(self) -> None:
        self.tabs = [{"targetId": "T1", "type": "page", "url": SHOP}]
        self.conns: list[FakeCdp] = []
        self.down = False
        self.replies: dict[str, Any] = {
            "Target.getTargets": {"targetInfos": self.tabs},
            "Page.captureScreenshot": {"data": base64.b64encode(jpeg()).decode()},
            "Page.getLayoutMetrics": {
                "cssContentSize": {"width": 800, "height": 4000},
                "cssLayoutViewport": {"clientWidth": 800, "clientHeight": 600},
            },
            "Page.getFrameTree": {"frameTree": {"frame": {"id": "T1"}}},
        }
        self.answer(None)

    def answer(self, value: Any) -> None:
        self.replies["Runtime.evaluate"] = (
            {"exceptionDetails": {"exception": {"description": str(value)}}}
            if isinstance(value, Exception)
            else {"result": {"value": value}}
        )

    @property
    def conn(self) -> FakeCdp:
        return self.conns[-1]


@pytest.fixture
def chrome(monkeypatch: pytest.MonkeyPatch) -> Chrome:
    c = Chrome()

    def connect(_url: str) -> FakeCdp:
        c.conns.append(FakeCdp(c))
        return c.conn

    async def version(_self: CdpDriver) -> dict[str, Any]:
        if c.down:
            raise ConnectionRefusedError("chrome is restarting")
        return {
            "webSocketDebuggerUrl": "ws://0.0.0.0:9222/devtools/browser/x",
            "Browser": "Chrome/147.0.7727.137",
        }

    monkeypatch.setattr(cdp_mod, "CdpConnection", connect)
    monkeypatch.setattr(CdpDriver, "_json_version", version)
    return c


@dataclass
class Rig:
    drv: Driver
    answer: Callable[[Any], None]
    add_iframe: Callable[[str], Frame]
    set_cookies: Callable[[list[dict[str, Any]]], None]
    keys: Callable[[], list[tuple[str, str]]]
    mouse_at: Callable[[], tuple[float, float]]


def _fake_rig() -> Rig:
    fake = FakeDriver(pages=[Frame("p:T1", SHOP)])

    def answer(value: Any) -> None:
        def script(_js: str, _frame: str | None) -> Any:
            if isinstance(value, Exception):
                raise value
            return value

        fake.script = script

    def add_iframe(url: str) -> Frame:
        fake.frames_list.append(Frame("s:S9", url))
        return fake.frames_list[-1]

    def set_cookies(jar: list[dict[str, Any]]) -> None:
        fake.cookie_jar = jar

    def mouse_at() -> tuple[float, float]:
        last = fake.mouse_events[-1]
        return float(last["x"]), float(last["y"])

    return Rig(fake, answer, add_iframe, set_cookies, lambda: fake.keys, mouse_at)


async def _cdp_rig(chrome: Chrome) -> Rig:
    drv = CdpDriver(9222)
    await drv.connect()

    def answer(value: Any) -> None:
        chrome.answer(
            ScriptError(str(value)) if isinstance(value, Exception) else value
        )

    def add_iframe(url: str) -> Frame:
        info = {"targetId": "F1", "type": "iframe", "url": url}
        chrome.conn.fire(
            "Target.attachedToTarget", "S1", sessionId="S9", targetInfo=info
        )
        return Frame("s:S9", url)

    def set_cookies(jar: list[dict[str, Any]]) -> None:
        chrome.replies["Storage.getCookies"] = {"cookies": jar}

    def keys() -> list[tuple[str, str]]:
        return [
            ("up" if p["type"] == "keyUp" else "down", p["key"])
            for p in chrome.conn.wire("Input.dispatchKeyEvent")
        ]

    def mouse_at() -> tuple[float, float]:
        p = chrome.conn.wire("Input.dispatchMouseEvent")[-1]
        return float(p["x"]), float(p["y"])

    return Rig(drv, answer, add_iframe, set_cookies, keys, mouse_at)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["fake", "cdp"])
async def test_driver_contract(kind: str, chrome: Chrome) -> None:
    rig = _fake_rig() if kind == "fake" else await _cdp_rig(chrome)
    drv = rig.drv

    for name in (m for m in dir(Driver) if not m.startswith("_")):
        want, have = getattr(Driver, name), getattr(type(drv), name, None)
        assert have is not None, name
        assert inspect.iscoroutinefunction(have) == inspect.iscoroutinefunction(want)

    pages = await drv.pages()
    assert [p.url for p in pages] == [SHOP] and drv.page == pages[0].ref
    assert await drv.alive()

    rig.answer(3)
    assert await drv.evaluate("1+2") == 3
    rig.answer(ScriptError("ReferenceError: x is not defined"))
    with pytest.raises(ScriptError, match="ReferenceError"):
        await drv.evaluate("x")

    frame = rig.add_iframe(CAPTCHA)
    assert frame in await drv.frames()

    await drv.mouse("mousePressed", 10.6, 20.2, button="left", buttons=1)
    assert rig.mouse_at() == (11.0, 20.0)
    for step in (drv.key_down("Shift"), drv.key_down("Tab")):
        await step
    for step in (drv.key_up("Tab"), drv.key_up("Shift")):
        await step
    assert rig.keys() == [
        ("down", "Shift"),
        ("down", "Tab"),
        ("up", "Tab"),
        ("up", "Shift"),
    ]

    for full in (False, True):
        assert (await drv.screenshot(full=full)).startswith(b"\xff\xd8")

    jar = [{"name": "sid", "value": "TOKEN99", "domain": "shop.example"}]
    rig.set_cookies(jar)
    assert await drv.cookies() == jar

    if kind != "cdp":
        return
    conn = chrome.conn
    tab = [p for p in conn.wire("Input.dispatchKeyEvent") if p["key"] == "Tab"]
    assert all(p["modifiers"] == 8 for p in tab)
    shot = conn.wire("Page.captureScreenshot")[-1]
    assert (shot["clip"]["width"], shot["clip"]["height"]) == (800, 4000)
    chrome.replies["Storage.getCookies"] = RuntimeError("CDP error")
    chrome.replies["Network.getAllCookies"] = {"cookies": jar}
    assert await drv.cookies() == jar


class DiesMidDrag(FakeDriver):
    async def mouse(
        self,
        type_: str,
        x: float,
        y: float,
        *,
        button: str = "none",
        buttons: int = 0,
        click_count: int | None = None,
        delta_x: float | None = None,
        delta_y: float | None = None,
    ) -> None:
        await super().mouse(type_, x, y, buttons=buttons, delta_y=delta_y)
        held = [
            e for e in self.mouse_events if e["type"] == "mouseMoved" and e["buttons"]
        ]
        if type_ == "mouseMoved" and len(held) == 3:
            raise RuntimeError("tab went away")


def _human(fake: FakeDriver) -> BrowserDriver:
    drv = slot_driver(fake)
    drv._pointer = HumanPointer(random.Random(6))
    return drv


@pytest.mark.asyncio
@pytest.mark.usefixtures("fast_sleep")
async def test_click_path_and_drag() -> None:
    fake = FakeDriver(element_y=2400)
    out = await _human(fake).pointer_action(selector="#buy")
    kinds = [e["type"] for e in fake.mouse_events]
    assert out["scrolled"] == "wheel" and "mouseWheel" in kinds
    assert kinds[-2:] == ["mousePressed", "mouseReleased"]
    press = fake.mouse_events[-2]
    assert 100 <= press["x"] <= 220
    assert fake.element_y <= press["y"] <= fake.element_y + 40 < 800
    assert all(e["x"].is_integer() and e["y"].is_integer() for e in fake.mouse_events)

    framed = FakeDriver(frames=[Frame("s:S2", CAPTCHA)])

    def frame_box(js: str, _frame: str | None) -> Any:
        if js.startswith("(function(){var el="):
            return json.dumps(
                {"x": 500, "y": 100, "vw": 1280, "vh": 800, "src": CAPTCHA}
            )
        return framed.model(js)

    framed.script = frame_box
    out = await _human(framed).pointer_action(selector="#checkbox", frame="captcha")
    press = framed.mouse_events[-2]
    assert 600 <= press["x"] <= 720 and 400 <= press["y"] <= 440
    assert out["target"]["frame"] == CAPTCHA
    framed.frames_list = []
    with pytest.raises(DriverError) as gone:
        await _human(framed).pointer_action(selector="#checkbox", frame="captcha")
    assert gone.value.status == 404

    slider = FakeDriver()
    drv = _human(slider)
    out = await drv.drag_action(x=200, y=300, dx=260, dy=2)
    ev = slider.mouse_events
    i_press = [e["type"] for e in ev].index("mousePressed")
    assert all(e["buttons"] == 1 for e in ev[i_press + 1 : -1])
    assert ev[-1] == {"type": "mouseReleased", "x": 460.0, "y": 302.0, "buttons": 0}
    assert out["to"] == {"x": 460, "y": 302}

    dying = DiesMidDrag()
    drv = _human(dying)
    with pytest.raises(DriverError):
        await drv.drag_action(x=200, y=300, dx=260, dy=2)
    assert dying.mouse_events[-1]["type"] == "mouseReleased"
    assert (await drv.mouse_action("position"))["buttons_held"] == []


class Tabs(FakeDriver):
    def __init__(self) -> None:
        super().__init__(
            pages=[
                Frame("p:pdf", "https://shop.example/terms.pdf"),
                Frame("p:hung", "https://shop.example/stuck"),
                Frame("p:shop", SHOP),
            ],
            script=self.probe,
        )
        self.failing: set[str] = set()

    def probe(self, _js: str, frame: str | None) -> Any:
        if frame == "p:hung":
            return asyncio.Event().wait()
        return "visible\n1" if frame == "p:shop" else "hidden\n0"

    async def screenshot(self, full: bool = False) -> bytes:
        kind = "full" if full else "viewport"
        if kind in self.failing:
            raise RuntimeError(f"{kind} capture timed out")
        return jpeg(color=(0, 0, 255) if full else (255, 0, 0))


@pytest.mark.asyncio
async def test_page_screenshots_fail_soft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(driver_mod, "PROBE_TIMEOUT_S", 0.05)
    monkeypatch.setattr(driver_mod, "CAPTURE_IDLE_S", 0.0)
    flows = tmp_path / "flows.jsonl"
    tabs = Tabs()
    drv = slot_driver(tabs, flows=flows)

    async def page_rows() -> list[dict[str, Any]]:
        await _real_sleep(0.3)
        listed = await drv.network_list(limit=50)
        assert listed["capturing"]
        return [r for r in listed["requests"] if r["request_id"].startswith("page:")]

    await drv.network_start()
    [first] = await page_rows()
    assert first["url"] == SHOP
    viewport = drv.network_screenshot_bytes(first["request_id"])
    full = drv.network_screenshot_bytes(first["request_id"], kind="full")
    assert viewport and full and viewport != full

    tabs.failing = {"viewport"}
    tabs.emit_page("load", SHOP)
    second = (await page_rows())[0]
    assert second["request_id"] != first["request_id"]
    assert drv.network_screenshot_bytes(second["request_id"]) is None
    assert drv.network_screenshot_bytes(second["request_id"], kind="full")

    tabs.failing = {"viewport", "full"}
    tabs.emit_page("load", SHOP)
    write_flows(flows, {"url": "https://shop.example/api/cart", "ts": 1.0})
    assert len(await page_rows()) == 2
    stopped = await drv.network_stop()
    assert stopped["status"] == "stopped"
    urls = [r["url"] for r in (await drv.network_list())["requests"]]
    assert "https://shop.example/api/cart" in urls


@pytest.mark.asyncio
async def test_live_reconnects_and_reapplies_identity(chrome: Chrome) -> None:
    drv = BrowserDriver(1, "pairtab-1", 9222, 101, MagicMock())
    drv.set_geo(
        GeoInfo(
            timezone="America/Chicago",
            latitude=30.27,
            longitude=-97.74,
            locale="en-US",
            languages="en-US",
        )
    )
    chrome.answer("Cart")

    def timezones(conn: FakeCdp) -> list[str]:
        return [p["timezoneId"] for p in conn.wire("Emulation.setTimezoneOverride")]

    await drv.attach()
    assert (await drv.title())["title"] == "Cart"
    assert "America/Chicago" in timezones(chrome.conn)

    chrome.conn.closed = True
    titles = await asyncio.gather(drv.title(), drv.title(), drv.title())
    assert [t["title"] for t in titles] == ["Cart"] * 3
    assert len(chrome.conns) == 2
    assert "America/Chicago" in timezones(chrome.conn)

    chrome.conn.closed = True
    chrome.down = True
    with pytest.raises(DriverError) as down:
        await drv.title()
    assert (down.value.code, down.value.status) == ("CDP_DISCONNECTED", 503)
    chrome.down = False
    assert (await drv.title())["title"] == "Cart"

    await drv.close()
    with pytest.raises(DriverError) as closed:
        await drv.title()
    assert closed.value.status == 410 and chrome.conn.closed


class BlockedPage:
    def __init__(
        self,
        url: str = SHOP,
        title: str = "",
        dom: dict[str, Any] | None = None,
        sitekey: str | None = None,
    ) -> None:
        self.url, self.title, self.dom, self.sitekey = url, title, dom, sitekey
        self.token: str | None = None

    def __call__(self, js: str, _frame: str | None) -> Any:
        if js == "location.href":
            return self.url
        if js == "document.title":
            return self.title
        if js == captcha._DETECT_JS:
            return self.dom
        if js == captcha._SITEKEY_JS:
            return self.sitekey
        if js == captcha._SORRY_JS:
            return {"data_s": "ds-1", "callback": "onSolved", "continue_url": None}
        if "tok-" in js:
            self.token = js.split("'tok-", 1)[1].split("'", 1)[0]
            self.dom, self.title = None, "Shop"
            self.url = self.url.replace("/sorry/index", "/search")
        return None


@contextlib.asynccontextmanager
async def capsolver_stub(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncGenerator[dict[str, dict[str, Any]]]:
    tasks: dict[str, dict[str, Any]] = {}
    polls: dict[str, int] = {}

    async def create(request: web.Request) -> web.Response:
        task = (await request.json())["task"]
        if task["websiteKey"] == "revoked":
            return web.json_response({"errorId": 1, "errorCode": "ERROR_KEY_DENIED"})
        tid = f"t{len(tasks) + 1}"
        tasks[tid] = task
        return web.json_response({"errorId": 0, "taskId": tid})

    async def result(request: web.Request) -> web.Response:
        tid = (await request.json())["taskId"]
        polls[tid] = polls.get(tid, 0) + 1
        if polls[tid] == 1:
            return web.json_response({"errorId": 0, "status": "processing"})
        solution = {"gRecaptchaResponse": f"tok-{tid}"}
        return web.json_response(
            {"errorId": 0, "status": "ready", "solution": solution}
        )

    app = web.Application()
    app.router.add_post("/createTask", create)
    app.router.add_post("/getTaskResult", result)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    port = runner.addresses[0][1]
    monkeypatch.setattr(CapsolverAdapter, "_BASE", f"http://127.0.0.1:{port}")
    try:
        yield tasks
    finally:
        await runner.cleanup()


SORRY = "https://www.google.com/sorry/index?continue=https://www.google.com/search"


@pytest.mark.asyncio
@pytest.mark.usefixtures("fast_sleep")
async def test_captcha_detect_solve_inject(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CAPSOLVER_API_KEY", "csk-live-123456")
    solver = build_solver({"captcha": {"enabled": True}})
    recaptcha = {"kind": "recaptcha_v2", "sitekey": None}
    table: list[tuple[str, BlockedPage, bool, dict[str, Any] | None]] = [
        (
            "recaptcha widget",
            BlockedPage(dom={"kind": "recaptcha_v2", "sitekey": "6Lc-shop"}),
            False,
            {"type": "ReCaptchaV2TaskProxyless", "websiteKey": "6Lc-shop"},
        ),
        (
            "hcaptcha, sitekey read separately",
            BlockedPage(dom={"kind": "hcaptcha", "sitekey": None}, sitekey="hc-key"),
            False,
            {"type": "HCaptchaTaskProxyless", "websiteKey": "hc-key"},
        ),
        (
            "turnstile",
            BlockedPage(dom={"kind": "turnstile", "sitekey": None}, sitekey="0x4AA"),
            False,
            {"type": "AntiTurnstileTaskProxyless", "websiteKey": "0x4AA"},
        ),
        (
            "google sorry page",
            BlockedPage(url=SORRY, sitekey="6Lsorry"),
            False,
            {
                "type": "ReCaptchaV2TaskProxyless",
                "websiteKey": "6Lsorry",
                "recaptchaDataSValue": "ds-1",
            },
        ),
        ("cloudflare interstitial", BlockedPage(title="Just a moment..."), True, None),
        (
            "press and hold",
            BlockedPage(dom={"kind": "press_hold", "sitekey": None}),
            True,
            None,
        ),
        ("solver refuses", BlockedPage(dom=recaptcha, sitekey="revoked"), True, None),
        ("clean page", BlockedPage(title="Cart"), False, None),
    ]
    async with capsolver_stub(monkeypatch) as tasks:
        for name, page, still_blocked, task in table:
            drv = slot_driver(FakeDriver(script=page))
            drv._solver = solver
            before = set(tasks)
            verdict = await drv.solve_block()
            assert verdict["blocked"] is still_blocked, name
            new = [tasks[t] for t in tasks if t not in before]
            if task is None:
                assert new == [] and page.token is None, name
                continue
            [sent] = new
            assert task.items() <= sent.items(), name
            assert page.token == next(t for t in tasks if t not in before), name
