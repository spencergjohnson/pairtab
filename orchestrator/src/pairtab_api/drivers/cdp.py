# Runtime.enable is never sent; pages can detect it.

from __future__ import annotations

import asyncio
import base64
import contextlib
import itertools
import json
import logging
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass
from typing import Any

import aiohttp
import websockets

from pairtab_api.drivers.base import (
    FRAME_FIND_FN,
    ChooserHandler,
    DriverGone,
    Frame,
    NoPage,
    PageEvent,
    PageHandler,
    ScriptError,
    StagedFile,
)
from pairtab_api.drivers.chrome_identity import (
    DEFAULT_CHROME_FULL_VERSION,
    chrome_ua_metadata,
    chrome_user_agent,
    chrome_version_from_product,
    render_stealth_js,
)
from pairtab_api.fingerprint_profile import FingerprintInfo
from pairtab_api.geo_lookup import GeoInfo
from pairtab_api.navtrace import NavTrace

_LOG = logging.getLogger(__name__)

# Must exist inside the Chrome container (start.sh mkdir).
DOWNLOADS_DIR = "/home/chrome/Downloads"
MAX_SHOT_SIDE = 16384
SEND_TIMEOUT_S = 10.0
SHOT_TIMEOUT_S = 20.0
# New iframes must not wait for the debugger: a waiting frame never paints.
_AUTO_ATTACH = {"autoAttach": True, "waitForDebuggerOnStart": False, "flatten": True}
_FRAME_TYPES = frozenset({"page", "iframe"})
# Maps needs an origin-scoped grant; the global setPermission is not enough.
_GEO_PERMISSION_ORIGINS = (
    "https://www.google.com",
    "https://maps.google.com",
    "https://maps.googleapis.com",
)

_NAMED = {
    "Enter": ("Enter", 13, "\r"),
    "Tab": ("Tab", 9, ""),
    "Escape": ("Escape", 27, ""),
    "Backspace": ("Backspace", 8, ""),
    "Delete": ("Delete", 46, ""),
    "ArrowUp": ("ArrowUp", 38, ""),
    "ArrowDown": ("ArrowDown", 40, ""),
    "ArrowLeft": ("ArrowLeft", 37, ""),
    "ArrowRight": ("ArrowRight", 39, ""),
    "Home": ("Home", 36, ""),
    "End": ("End", 35, ""),
    "PageUp": ("PageUp", 33, ""),
    "PageDown": ("PageDown", 34, ""),
    " ": ("Space", 32, " "),
}
_MODIFIERS = {
    "Alt": (1, "AltLeft", 18),
    "Control": (2, "ControlLeft", 17),
    "Meta": (4, "MetaLeft", 91),
    "Shift": (8, "ShiftLeft", 16),
}
_SHIFT = 8


def key_params(key: str, held: int) -> dict[str, Any]:
    if key in _MODIFIERS:
        _bit, code, vk = _MODIFIERS[key]
        out = {"key": key, "code": code, "windowsVirtualKeyCode": vk}
    elif key in _NAMED:
        code, vk, text = _NAMED[key]
        out = {"key": key, "code": code, "windowsVirtualKeyCode": vk, "text": text}
    elif len(key) == 1:
        if "a" <= key <= "z":
            code, vk = f"Key{key.upper()}", ord(key.upper())
        elif "A" <= key <= "Z":
            code, vk, held = f"Key{key}", ord(key), held | _SHIFT
        elif "0" <= key <= "9":
            code, vk = f"Digit{key}", ord(key)
        else:
            # Punctuation and other characters: no key code, the text inserts.
            code, vk = "", ord(key) if ord(key) <= 0xFFFF else 0
        out = {"key": key, "code": code, "windowsVirtualKeyCode": vk, "text": key}
    else:
        raise ValueError(f"unknown key: {key}")
    out["nativeVirtualKeyCode"] = out["windowsVirtualKeyCode"]
    if not out["code"]:
        del out["code"]
    if held & 7 or not out.get("text"):  # Alt/Ctrl/Meta combos type no text
        out.pop("text", None)
    else:
        out["unmodifiedText"] = out["text"]
    if held:
        out["modifiers"] = held
    return out


def full_page_clip(metrics: dict[str, Any]) -> dict[str, Any]:
    content = metrics.get("cssContentSize") or metrics.get("contentSize") or {}
    layout = metrics.get("cssLayoutViewport") or metrics.get("layoutViewport") or {}
    width = max(
        float(content.get("width") or 0), float(layout.get("clientWidth") or 0), 1.0
    )
    height = max(
        float(content.get("height") or 0), float(layout.get("clientHeight") or 0), 1.0
    )
    if width > MAX_SHOT_SIDE or height > MAX_SHOT_SIDE:
        _LOG.warning("full-page clip clamped from %.0fx%.0f", width, height)
    return {
        "x": 0,
        "y": 0,
        "width": min(width, MAX_SHOT_SIDE),
        "height": min(height, MAX_SHOT_SIDE),
        "scale": 1,
    }


def _spawn(coro: Coroutine[Any, Any, Any]) -> None:
    try:
        asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        coro.close()


class CdpConnection:
    # Listeners run in the reader loop and must not block.

    def __init__(self, ws_url: str) -> None:
        self._url = ws_url
        self._ws: Any = None
        self._reader: asyncio.Task[None] | None = None
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._listeners: dict[
            str, list[Callable[[dict[str, Any], str | None], None]]
        ] = {}

    @property
    def closed(self) -> bool:
        return self._ws is None or self._reader is None or self._reader.done()

    def on(
        self, method: str, listener: Callable[[dict[str, Any], str | None], None]
    ) -> None:
        self._listeners.setdefault(method, []).append(listener)

    async def open(self) -> None:
        self._ws = await websockets.connect(
            self._url,
            ping_interval=None,
            ping_timeout=None,
            max_size=2**28,
        )
        self._reader = asyncio.get_running_loop().create_task(self._read())

    async def close(self) -> None:
        if self._reader is not None:
            self._reader.cancel()
            with contextlib.suppress(BaseException):
                await self._reader
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close()
        self._fail_pending("connection closed")

    async def send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        session: str | None = None,
        timeout: float = SEND_TIMEOUT_S,
    ) -> dict[str, Any]:
        if self.closed:
            raise DriverGone(f"{method}: CDP connection is closed")
        msg_id = next(self._ids)
        msg: dict[str, Any] = {"id": msg_id, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        fut = asyncio.get_running_loop().create_future()
        self._pending[msg_id] = fut
        try:
            await self._ws.send(json.dumps(msg))
            return await asyncio.wait_for(fut, timeout)
        except TimeoutError:
            raise TimeoutError(f"{method} timed out after {timeout}s") from None
        except websockets.ConnectionClosed as e:
            raise DriverGone(f"{method}: {e}") from e
        finally:
            self._pending.pop(msg_id, None)

    async def _read(self) -> None:
        try:
            async for raw in self._ws:
                msg = json.loads(raw)
                if "id" in msg:
                    fut = self._pending.get(msg["id"])
                    if fut is None or fut.done():
                        continue
                    if "error" in msg:
                        fut.set_exception(RuntimeError(f"CDP error {msg['error']}"))
                    else:
                        fut.set_result(msg.get("result") or {})
                    continue
                for listener in self._listeners.get(msg.get("method", ""), ()):
                    try:
                        listener(msg.get("params") or {}, msg.get("sessionId"))
                    except Exception as e:  # noqa: BLE001
                        _LOG.debug("CDP listener %s failed: %s", msg.get("method"), e)
        except (websockets.ConnectionClosed, asyncio.CancelledError):
            pass
        finally:
            self._fail_pending("connection lost")

    def _fail_pending(self, why: str) -> None:
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(DriverGone(why))
        self._pending.clear()


@dataclass
class _Target:
    session: str
    target_id: str
    type: str
    url: str
    parent: str | None = None


class _Chooser:
    def __init__(self, driver: CdpDriver, session: str, backend_node_id: int) -> None:
        self._driver, self._session, self._node = driver, session, backend_node_id

    async def set_files(self, files: list[StagedFile]) -> None:
        send = self._driver._send
        with contextlib.suppress(Exception):
            await send("DOM.getDocument", {"pierce": True}, self._session)
        await send(
            "DOM.setFileInputFiles",
            {
                "files": [f.browser_path for f in files],
                "backendNodeId": self._node,
            },
            self._session,
        )


class CdpDriver:
    name = "cdp"
    window_name = "Chrome"

    def __init__(self, port: int, *, host: str = "127.0.0.1", slot_id: int = 0) -> None:
        self._host, self._port, self._slot = host, port, slot_id
        self._cdp: CdpConnection | None = None
        self._targets: dict[str, _Target] = {}
        self._page_id = ""
        self._product = ""
        self._chrome_version = DEFAULT_CHROME_FULL_VERSION
        self._script_ids: dict[tuple[str, str], str | None] = {}
        self._worlds: dict[tuple[str, str], int] = {}
        self._mods = 0
        self._geo: GeoInfo | None = None
        self._fp: FingerprintInfo | None = None
        self._page_events: PageHandler | None = None
        self._chooser: ChooserHandler | None = None
        self._nav = NavTrace()
        self._network_sessions: set[str] = set()

    async def connect(self) -> None:
        info = await self._json_version()
        ws_url = str(info.get("webSocketDebuggerUrl") or "")
        if not ws_url:
            raise DriverGone("CDP /json/version has no webSocketDebuggerUrl")
        ws_url = ws_url.replace("0.0.0.0", self._host).replace("localhost", self._host)
        self._product = str(info.get("Browser") or "")
        self._chrome_version = (
            chrome_version_from_product(self._product) or DEFAULT_CHROME_FULL_VERSION
        )
        self._targets.clear()
        self._script_ids.clear()
        self._worlds.clear()
        self._mods = 0
        cdp = self._cdp = CdpConnection(ws_url)
        for method, fn in (
            ("Target.attachedToTarget", self._on_attached),
            ("Target.detachedFromTarget", self._on_detached),
            ("Target.targetInfoChanged", self._on_target_info),
            ("Page.frameNavigated", self._on_frame_navigated),
            ("Page.navigatedWithinDocument", self._on_same_document),
            ("Page.loadEventFired", lambda p, s: self._page_event("load", s)),
            ("Page.fileChooserOpened", self._on_file_chooser),
            ("Network.requestWillBeSent", self._on_net_request),
            ("Network.responseReceived", self._on_net_response),
            ("Network.loadingFailed", self._on_net_failed),
            ("Page.frameScheduledNavigation", self._on_scheduled),
            ("Page.frameClearedScheduledNavigation", self._on_cleared),
        ):
            cdp.on(method, fn)
        await cdp.open()
        await self._send("Target.setDiscoverTargets", {"discover": True})
        await self._send("Target.setAutoAttach", _AUTO_ATTACH)
        await self._quiet(
            self._send(
                "Browser.setDownloadBehavior",
                {
                    "behavior": "allow",
                    "downloadPath": DOWNLOADS_DIR,
                },
            ),
            "setDownloadBehavior",
        )
        # Auto-attach covers open pages too; attach any it has not reached.
        targets = (await self._send("Target.getTargets")).get("targetInfos") or []
        attached = {t.target_id for t in self._targets.values()}
        for t in targets:
            if t.get("type") == "page" and t.get("targetId") not in attached:
                await self._quiet(
                    self._send(
                        "Target.attachToTarget",
                        {
                            "targetId": t["targetId"],
                            "flatten": True,
                        },
                    ),
                    "attachToTarget",
                )
        _LOG.info(
            "[cdp:%d] connected to %s (%d pages)",
            self._slot,
            self._product,
            len(self._page_targets()),
        )

    async def close(self) -> None:
        if self._cdp is not None:
            await self._cdp.close()
            self._cdp = None

    async def quit(self) -> None:
        await self._quiet(self._send("Browser.close", timeout=5.0), "Browser.close")

    async def alive(self) -> bool:
        if self._cdp is None or self._cdp.closed:
            return False
        try:
            await self._send("Browser.getVersion", timeout=2.0)
            return True
        except Exception:  # noqa: BLE001
            return False

    async def version(self) -> str:
        return self._product

    async def pages(self) -> list[Frame]:
        return [Frame(f"p:{t.target_id}", t.url) for t in self._page_targets()]

    @property
    def page(self) -> str:
        return f"p:{self._current().target_id}"

    def use_page(self, ref: str) -> None:
        self._page_id = ref.removeprefix("p:")

    async def trace_navigation(self) -> bool:
        """Start recording main-frame document requests; False if CDP Network is unavailable."""
        try:
            session = self._current().session
            if session not in self._network_sessions:
                await self._send("Network.enable", {}, session)
                self._network_sessions.add(session)
        except Exception as e:  # noqa: BLE001
            _LOG.debug("[cdp:%d] Network.enable failed: %s", self._slot, e)
            return False
        self._nav.reset()
        # For a page target the main frame id is the target id.
        self._nav.main_frame = self._current().target_id
        return True

    def navigation_trace(self) -> NavTrace | None:
        return self._nav

    def _traced(self, session: str | None) -> bool:
        t = self._targets.get(session or "")
        if t is None or t.type != "page":
            return False
        try:
            return t.session == self._current().session
        except NoPage:
            return False

    def _on_scheduled(self, params: dict[str, Any], session: str | None) -> None:
        if self._traced(session):
            self._nav.on_scheduled(params)

    def _on_cleared(self, params: dict[str, Any], session: str | None) -> None:
        if self._traced(session):
            self._nav.on_schedule_cleared(params)

    def _on_net_request(self, params: dict[str, Any], session: str | None) -> None:
        if self._traced(session):
            self._nav.on_request(params)

    def _on_net_response(self, params: dict[str, Any], session: str | None) -> None:
        if self._traced(session):
            self._nav.on_response(params)

    def _on_net_failed(self, params: dict[str, Any], session: str | None) -> None:
        if self._traced(session):
            self._nav.on_failed(params)

    async def goto(self, url: str) -> None:
        try:
            await self._send("Page.navigate", {"url": url}, self._current().session)
        except TimeoutError:
            _LOG.warning(
                "[cdp:%d] Page.navigate timeout %s; waiting for it to land",
                self._slot,
                url[:80],
            )

    async def reload(self) -> None:
        await self._send("Page.reload", {"ignoreCache": True}, self._current().session)

    async def bring_to_front(self) -> None:
        await self._send("Page.bringToFront", {}, self._current().session)

    async def evaluate(
        self, js: str, frame: str | None = None, timeout: float = 30.0
    ) -> Any:
        params: dict[str, Any] = {
            "expression": js,
            "returnByValue": True,
            "awaitPromise": True,
        }
        session, frame_id = self._resolve(frame)
        for attempt in range(2):
            if frame_id:
                params["contextId"] = await self._world(
                    session, frame_id, fresh=bool(attempt)
                )
            try:
                res = await self._send(
                    "Runtime.evaluate", params, session, timeout=timeout
                )
            except RuntimeError as e:
                # The isolated world died with a navigation; make a new one.
                if frame_id and not attempt and "context" in str(e).lower():
                    continue
                raise ScriptError(str(e)) from e
            return _value(res)
        return None

    async def frames(self) -> list[Frame]:
        page = self._current()
        tree = (await self._send("Page.getFrameTree", {}, page.session)).get(
            "frameTree"
        ) or {}
        out: list[Frame] = []
        seen: set[str] = set()
        stack = list(tree.get("childFrames") or [])
        while stack:
            node = stack.pop(0)
            fr = node.get("frame") or {}
            ref = self._frame_ref(page.session, str(fr.get("id") or ""))
            if ref:
                seen.add(ref)
                out.append(Frame(ref, str(fr.get("url") or "")))
            stack.extend(node.get("childFrames") or [])
        for t in self._targets.values():
            ref = f"s:{t.session}"
            if t.type == "iframe" and ref not in seen:
                out.append(Frame(ref, t.url))
        return out

    async def iframe_ref(self, selector: str) -> str | None:
        session = self._current().session
        res = await self._send(
            "Runtime.evaluate",
            {
                "expression": f"({FRAME_FIND_FN})({json.dumps(selector)})",
            },
            session,
        )
        oid = (res.get("result") or {}).get("objectId")
        if res.get("exceptionDetails") or not oid:
            return None
        try:
            node = (
                await self._send("DOM.describeNode", {"objectId": oid}, session)
            ).get("node") or {}
        finally:
            await self._quiet(
                self._send("Runtime.releaseObject", {"objectId": oid}, session),
                "releaseObject",
            )
        return self._frame_ref(session, str(node.get("frameId") or ""))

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
        # Whole CSS pixels: a real mouse at DPR 1 never reports 182.98.
        params: dict[str, Any] = {
            "type": type_,
            "x": float(round(x)),
            "y": float(round(y)),
            "button": button,
            "buttons": buttons,
            "pointerType": "mouse",
        }
        for key, val in (
            ("clickCount", click_count),
            ("deltaX", delta_x),
            ("deltaY", delta_y),
            ("modifiers", self._mods or None),
        ):
            if val is not None:
                params[key] = val
        await self._send("Input.dispatchMouseEvent", params, self._current().session)

    async def key_down(self, key: str) -> None:
        if key in _MODIFIERS:
            self._mods |= _MODIFIERS[key][0]
        params = key_params(key, self._mods)
        params["type"] = "keyDown" if params.get("text") else "rawKeyDown"
        await self._send("Input.dispatchKeyEvent", params, self._current().session)

    async def key_up(self, key: str) -> None:
        if key in _MODIFIERS:
            self._mods &= ~_MODIFIERS[key][0]
        params = key_params(key, self._mods)
        params.pop("text", None)
        params.pop("unmodifiedText", None)
        params["type"] = "keyUp"
        await self._send("Input.dispatchKeyEvent", params, self._current().session)

    async def insert_text(self, text: str) -> None:
        await self._send("Input.insertText", {"text": text}, self._current().session)

    async def screenshot(self, full: bool = False) -> bytes:
        session = self._current().session
        params: dict[str, Any] = {"format": "jpeg"}
        if full:
            metrics = await self._send(
                "Page.getLayoutMetrics", {}, session, timeout=SHOT_TIMEOUT_S
            )
            params.update(clip=full_page_clip(metrics), captureBeyondViewport=True)
        data = (
            await self._send(
                "Page.captureScreenshot", params, session, timeout=SHOT_TIMEOUT_S
            )
        ).get("data")
        if not data:
            raise RuntimeError("Page.captureScreenshot returned no data")
        return base64.b64decode(data)

    async def cookies(self) -> list[dict[str, Any]]:
        try:
            cookies = (await self._send("Storage.getCookies")).get("cookies")
            if isinstance(cookies, list):
                return cookies
        except (TimeoutError, RuntimeError) as e:
            _LOG.warning(
                "[cdp:%d] Storage.getCookies failed (%s); trying Network.getAllCookies",
                self._slot,
                e,
            )
        cookies = (
            await self._send("Network.getAllCookies", {}, self._current().session)
        ).get("cookies")
        if not isinstance(cookies, list):
            raise RuntimeError("CDP cookie methods returned no cookies list")
        return cookies

    def on_page_event(self, handler: PageHandler | None) -> None:
        self._page_events = handler

    async def set_input_files(self, element_js: str, files: list[StagedFile]) -> bool:
        session = self._current().session
        res = await self._send(
            "Runtime.evaluate",
            {
                "expression": element_js,
                "userGesture": True,
                "allowUnsafeEvalBlockedByCSP": True,
            },
            session,
        )
        obj = res.get("result") or {}
        if (
            res.get("exceptionDetails")
            or obj.get("subtype") != "node"
            or not obj.get("objectId")
        ):
            return False
        try:
            await self._send(
                "DOM.setFileInputFiles",
                {
                    "files": [f.browser_path for f in files],
                    "objectId": obj["objectId"],
                },
                session,
            )
        finally:
            await self._quiet(
                self._send(
                    "Runtime.releaseObject", {"objectId": obj["objectId"]}, session
                ),
                "releaseObject",
            )
        return True

    async def intercept_file_chooser(self, handler: ChooserHandler | None) -> None:
        self._chooser = handler
        for t in self._page_targets():
            await self._quiet(
                self._send(
                    "Page.setInterceptFileChooserDialog",
                    {
                        "enabled": handler is not None,
                    },
                    t.session,
                ),
                "setInterceptFileChooserDialog",
            )

    async def apply_identity(
        self, geo: GeoInfo | None, fp: FingerprintInfo | None
    ) -> None:
        self._geo, self._fp = geo, fp
        if geo is not None:
            await self._grant_geolocation()
        pages = self._page_targets()
        results = await asyncio.gather(
            *[asyncio.wait_for(self._apply_identity_to(t), timeout=5.0) for t in pages],
            return_exceptions=True,
        )
        for t, result in zip(pages, results, strict=True):
            if isinstance(result, Exception):
                _LOG.warning(
                    "[cdp:%d] identity on %s failed: %s",
                    self._slot,
                    t.target_id,
                    result,
                )
        # A geo change reaches the open document now; other tabs on their next load.
        if pages and geo is not None:
            await self._quiet(
                self.evaluate(render_stealth_js(geo, fp), timeout=5.0),
                "evaluate stealth",
            )
        _LOG.info(
            "[cdp:%d] identity tz=%s locale=%s coords=%s pages=%d",
            self._slot,
            geo.timezone if geo else "",
            geo.locale if geo else "",
            geo is not None,
            len(pages),
        )

    async def _apply_identity_to(self, t: _Target) -> None:
        g = self._geo
        meta = chrome_ua_metadata(self._chrome_version)
        s = t.session
        ua: dict[str, Any] = {
            "userAgent": chrome_user_agent(self._chrome_version),
            "platform": meta["platform"],
            "userAgentMetadata": meta,
        }
        if g is not None:
            await self._send(
                "Emulation.setTimezoneOverride", {"timezoneId": g.timezone}, s
            )
            await self._send("Emulation.setLocaleOverride", {"locale": g.locale}, s)
            ua["acceptLanguage"] = ",".join(g.language_list())
        await self._send("Network.setUserAgentOverride", ua, s)
        if g is not None:
            await self._send(
                "Emulation.setGeolocationOverride",
                {
                    "latitude": g.latitude,
                    "longitude": g.longitude,
                    "accuracy": g.accuracy,
                },
                s,
            )
        await self._remove_script("stealth", s)
        await self._add_script("stealth", render_stealth_js(self._geo, self._fp), s)

    async def _grant_geolocation(self) -> None:
        origins = list(_GEO_PERMISSION_ORIGINS)
        origin = await self._quiet(
            self.evaluate("location.origin", timeout=1.5), "location.origin"
        )
        if (
            isinstance(origin, str)
            and origin.startswith("http")
            and origin not in origins
        ):
            origins.append(origin)
        for o in origins:
            await self._quiet(
                self._send(
                    "Browser.grantPermissions",
                    {
                        "origin": o,
                        "permissions": ["geolocation"],
                    },
                ),
                f"grantPermissions {o}",
            )
        await self._quiet(
            self._send(
                "Browser.setPermission",
                {
                    "permission": {"name": "geolocation"},
                    "setting": "granted",
                },
            ),
            "setPermission",
        )

    def _on_attached(self, params: dict[str, Any], parent: str | None) -> None:
        info = params.get("targetInfo") or {}
        session, target_id = (
            params.get("sessionId") or "",
            str(info.get("targetId") or ""),
        )
        if any(t.target_id == target_id for t in self._targets.values()):
            _spawn(
                self._quiet(
                    self._send("Target.detachFromTarget", {"sessionId": session}),
                    "detach dup",
                )
            )
            return
        t = _Target(
            session,
            target_id,
            str(info.get("type") or ""),
            str(info.get("url") or ""),
            parent,
        )
        self._targets[session] = t
        _spawn(self._setup_target(t))

    async def _setup_target(self, t: _Target) -> None:
        s = t.session
        if t.type == "page":
            await self._quiet(
                self._send("Page.enable", {"enableFileChooserOpenedEvent": True}, s),
                "Page.enable",
            )
            if self._chooser is not None:
                await self._quiet(
                    self._send(
                        "Page.setInterceptFileChooserDialog", {"enabled": True}, s
                    ),
                    "setInterceptFileChooserDialog",
                )
            await self._quiet(self._apply_identity_to(t), f"identity on {t.target_id}")
        if t.type in _FRAME_TYPES:
            await self._quiet(
                self._send("Target.setAutoAttach", _AUTO_ATTACH, s), "setAutoAttach"
            )
        await self._quiet(
            self._send("Runtime.runIfWaitingForDebugger", {}, s),
            "runIfWaitingForDebugger",
        )

    def _on_detached(self, params: dict[str, Any], _parent: str | None) -> None:
        session = params.get("sessionId") or ""
        self._targets.pop(session, None)
        for key in [k for k in self._worlds if k[0] == session]:
            del self._worlds[key]
        for key in [k for k in self._script_ids if k[1] == session]:
            del self._script_ids[key]

    def _on_target_info(self, params: dict[str, Any], _session: str | None) -> None:
        info = params.get("targetInfo") or {}
        for t in self._targets.values():
            if t.target_id == info.get("targetId"):
                t.url = str(info.get("url") or t.url)

    def _page_targets(self) -> list[_Target]:
        return [t for t in self._targets.values() if t.type == "page"]

    def _current(self) -> _Target:
        pages = self._page_targets()
        if not pages:
            raise NoPage("browser has no page tabs")
        for t in pages:
            if t.target_id == self._page_id:
                return t
        self._page_id = pages[0].target_id
        return pages[0]

    def _frame_ref(self, page_session: str, frame_id: str) -> str | None:
        if not frame_id:
            return None
        for t in self._targets.values():
            if t.type == "iframe" and t.target_id == frame_id:
                return f"s:{t.session}"
        return f"f:{page_session}:{frame_id}"

    def _resolve(self, ref: str | None) -> tuple[str, str]:
        if not ref:
            return self._current().session, ""
        kind, _, rest = ref.partition(":")
        if kind == "p":
            for t in self._page_targets():
                if t.target_id == rest:
                    return t.session, ""
        elif kind == "s" and rest in self._targets:
            return rest, ""
        elif kind == "f":
            session, _, frame_id = rest.partition(":")
            if session in self._targets:
                return session, frame_id
        raise ScriptError(f"frame is gone: {ref}")

    async def _world(self, session: str, frame_id: str, *, fresh: bool = False) -> int:
        key = (session, frame_id)
        if fresh or key not in self._worlds:
            res = await self._send(
                "Page.createIsolatedWorld",
                {
                    "frameId": frame_id,
                    "worldName": "pairtab",
                },
                session,
            )
            self._worlds[key] = res["executionContextId"]
        return self._worlds[key]

    async def _add_script(self, handle: str, js: str, session: str) -> None:
        res = await self._send(
            "Page.addScriptToEvaluateOnNewDocument", {"source": js}, session
        )
        self._script_ids[(handle, session)] = res.get("identifier")

    async def _remove_script(self, handle: str, session: str) -> None:
        ident = self._script_ids.pop((handle, session), None)
        if ident is not None:
            await self._quiet(
                self._send(
                    "Page.removeScriptToEvaluateOnNewDocument",
                    {
                        "identifier": ident,
                    },
                    session,
                ),
                "removeScriptToEvaluateOnNewDocument",
            )

    def _page_event(self, kind: str, session: str | None, url: str = "") -> None:
        t = self._targets.get(session or "")
        if t is None or t.type != "page" or self._page_events is None:
            return
        self._page_events(PageEvent(kind, url or t.url))

    def _on_frame_navigated(self, params: dict[str, Any], session: str | None) -> None:
        frame = params.get("frame") or {}
        for key in [k for k in self._worlds if k == (session, frame.get("id"))]:
            del self._worlds[key]
        if frame.get("parentId"):
            return
        t = self._targets.get(session or "")
        if t is not None:
            t.url = str(frame.get("url") or t.url)
            for key in [k for k in self._worlds if k[0] == session]:
                del self._worlds[key]
        self._page_event("navigated", session)

    def _on_same_document(self, params: dict[str, Any], session: str | None) -> None:
        t = self._targets.get(session or "")
        if t is not None and params.get("frameId") == t.target_id:
            t.url = str(params.get("url") or t.url)
            self._page_event("spa", session)

    def _on_file_chooser(self, params: dict[str, Any], session: str | None) -> None:
        if (
            self._chooser is not None
            and session
            and params.get("backendNodeId") is not None
        ):
            _spawn(
                self._quiet(
                    self._chooser(
                        _Chooser(self, session, int(params["backendNodeId"]))
                    ),
                    "file chooser",
                )
            )

    async def _send(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        session: str | None = None,
        timeout: float = SEND_TIMEOUT_S,
    ) -> dict[str, Any]:
        if self._cdp is None:
            raise DriverGone(f"{method}: not connected")
        return await self._cdp.send(method, params, session, timeout)

    async def _quiet(self, aw: Awaitable[Any], what: str) -> Any:
        try:
            return await aw
        except Exception as e:  # noqa: BLE001
            _LOG.debug("[cdp:%d] %s: %s", self._slot, what, e)
            return None

    async def _json_version(self) -> dict[str, Any]:
        try:
            async with (
                aiohttp.ClientSession() as http,
                http.get(
                    f"http://{self._host}:{self._port}/json/version",
                    timeout=aiohttp.ClientTimeout(total=5),
                ) as resp,
            ):
                resp.raise_for_status()
                return await resp.json()
        except Exception as e:
            raise DriverGone(f"CDP /json/version on port {self._port}: {e}") from e


def _value(res: dict[str, Any]) -> Any:
    if exc := res.get("exceptionDetails"):
        detail = (
            (exc.get("exception") or {}).get("description")
            or exc.get("text")
            or "script error"
        )
        raise ScriptError(str(detail))
    obj = res.get("result") or {}
    if "value" in obj:
        return obj["value"]
    if "unserializableValue" in obj:
        return str(obj["unserializableValue"])
    return None
