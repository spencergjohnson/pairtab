# The lock is held only during reconnect, not around normal calls.

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import random
import re
import time
from collections.abc import Awaitable, Callable, Coroutine, Generator
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from pairtab_api.annotate import annotate_screenshot
from pairtab_api.browser_files import (
    UPLOADS_DIRNAME,
    BrowserFileError,
    container_path,
    ensure_staged,
    sanitize_filename,
)
from pairtab_api.captcha import BlockVerdict, detect_block, wait_for_sitekey
from pairtab_api.drivers import (
    Driver,
    DriverGone,
    FileChooser,
    NoPage,
    PageEvent,
    ScriptError,
    StagedFile,
    make_driver,
)
from pairtab_api.drivers.base import FRAME_FIND_FN, MODIFIER_KEYS
from pairtab_api.fingerprint_profile import FingerprintInfo
from pairtab_api.geo_lookup import (
    DEFAULT_BROWSERLEAKS_URL,
    GeoInfo,
    parse_browserleaks_html,
)
from pairtab_api.human_input import HumanPointer, key_delay, pick_point
from pairtab_api.landing import href_landed, moved_off, urls_equal
from pairtab_api.navtrace import classify_document
from pairtab_api.navtrace import header_value as _header_value
from pairtab_api.navtrace import is_proxy_generated as _proxy_generated
from pairtab_api.network_capture import (
    NetworkBuffer,
    is_non_html_page_url,
)
from pairtab_api.session_export import normalize_cookies

if TYPE_CHECKING:
    import docker

    from pairtab_api.captcha import CaptchaSolver
    from pairtab_api.session_bundle import SessionRecorder

AttentionHook = Callable[[str, str], Awaitable[None]]

_LOG = logging.getLogger(__name__)

HUMAN_WAIT_SECS = 180.0
HUMAN_WAIT_POLL_SECS = 1.0

STOP_CAPTURE_TIMEOUT_S = 8.0
# Wait after load (or an SPA URL change) so late paint lands in the capture.
CAPTURE_IDLE_S = 1.0
# href can match before document.title is set; re-read the title this long.
TITLE_SETTLE_S = 1.5
REDIRECT_STABLE_S = 0.5
# Client-side redirects: follow ones scheduled within this many seconds.
CLIENT_REDIRECT_MAX_S = 5.0
# Extra time after a scheduled redirect's delay for the new document to start.
CLIENT_REDIRECT_SLACK_S = 2.0
# How long to watch a landed page for a JS redirect when none is scheduled.
CLIENT_REDIRECT_GRACE_S = 0.5
# Max extra wait for readyState complete once href matches the request.
MATCH_COMPLETE_WAIT_S = 3.0
META_REFRESH_JS = (
    "(document.querySelector('meta[http-equiv=refresh i]') || {getAttribute: () => ''})"
    ".getAttribute('content') || ''"
)
_META_REFRESH_RE = re.compile(
    r"""^\s*([0-9]*\.?[0-9]+)?\s*(?:[;,]\s*(?:url\s*=\s*)?['"]?([^'"]*))?""",
    re.IGNORECASE,
)
PROBE_TIMEOUT_S = 2.0  # A reconnect can exceed this; one chance before a strike.

_FILE_INPUT_PICK_JS = r"""
(() => {
  const collect = (root) => {
    const out = [];
    if (!root) return out;
    try { out.push(...root.querySelectorAll('input[type="file"]')); } catch (e) {}
    let all;
    try { all = root.querySelectorAll('*'); } catch (e) { all = []; }
    for (const el of all) {
      if (el.shadowRoot) out.push(...collect(el.shadowRoot));
    }
    let frames;
    try { frames = root.querySelectorAll('iframe'); } catch (e) { frames = []; }
    for (const frame of frames) {
      try { if (frame.contentDocument) out.push(...collect(frame.contentDocument)); } catch (e) {}
    }
    return out;
  };
  const inputs = collect(document);
  if (!inputs.length) return null;
  return inputs.find((el) => /csv/i.test(String(el.accept || ''))) || inputs[0];
})()
"""


def scroll_js(amount: str = "page", px: int | None = None) -> str:
    # window.scrollTo misses scrollers that are not the viewport.
    kind = (amount or "page").strip().lower() or "page"
    screen = "Math.max(Math.floor((window.innerHeight||800)*0.9),400)"
    if kind == "px":
        try:
            delta = str(int(px if px is not None else 800) or 800)
        except (TypeError, ValueError):
            delta = "800"
    else:
        delta = f"-{screen}" if kind == "up" else screen
    upward = kind == "top" or delta.startswith("-")
    if kind in ("bottom", "top"):
        move = "apply(h);" if kind == "bottom" else "apply(0);"
    else:
        move = f"window.scrollBy(0, {delta}); apply(Math.max(0, before + {delta}));"
    if kind == "top":
        box = "best.scrollTop=0;"
    elif upward:
        box = f"best.scrollTop=Math.max(0,best.scrollTop+{delta});"
    else:
        box = "best.scrollTop=best.scrollHeight;"
    return (
        "(function(){var se=document.scrollingElement||document.documentElement;"
        "var before=window.scrollY||(se&&se.scrollTop)||0;"
        "var h=Math.max(document.body?document.body.scrollHeight:0,"
        "document.documentElement?document.documentElement.scrollHeight:0,se?se.scrollHeight:0);"
        "function apply(top){try{window.scrollTo(0, top);}catch(e){}"
        "try{if(se)se.scrollTop=top;}catch(e){}"
        "try{document.documentElement.scrollTop=top;}catch(e){}"
        "try{if(document.body)document.body.scrollTop=top;}catch(e){}}"
        + move
        + "var best=null,room=0;"
        "var nodes=document.querySelectorAll('main,[role=main],#rcnt,#center_col,div');"
        "for(var i=0;i<nodes.length&&i<400;i++){var el=nodes[i];"
        "var r=(el.scrollHeight||0)-(el.clientHeight||0);if(r>room+40){room=r;best=el;}}"
        "if(best&&room>80){" + box + "}"
        "var after=window.scrollY||(se&&se.scrollTop)||0;"
        + ("" if upward else "if(best&&best.scrollTop>after)after=best.scrollTop;")
        + "return JSON.stringify({before:before,after:after,height:h,moved:after!==before});})()"
    )


EVAL_AWAIT_TIMEOUT_S = 30.0


# mode "" measures; "scroll" and "focus" act first.
FIND_FN = r"""function(doc, sel, text, mode) {
  var win = doc.defaultView || window;
  function vis(el) {
    var r = el.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) return false;
    var st = win.getComputedStyle(el);
    return st.visibility !== 'hidden' && st.display !== 'none';
  }
  function label(el) {
    if (el.tagName === 'SELECT') {
      var opt = el.options && el.options[el.selectedIndex];
      return String((opt && (opt.text || opt.label)) || el.value || '')
        .replace(/\s+/g, ' ').trim();
    }
    return String(el.innerText || el.value || el.getAttribute('aria-label') ||
      el.getAttribute('title') || el.getAttribute('alt') || el.getAttribute('placeholder') || '')
      .replace(/\s+/g, ' ').trim();
  }
  var el = null, how = '', optionValue = null;
  if (sel) {
    try { el = doc.querySelector(sel); how = 'css'; } catch (e) { el = null; }
    if (!el && !text) text = sel;  // an invalid/unmatched selector is tried as text
  }
  if (!el && text) {
    var t = String(text).replace(/\s+/g, ' ').trim().toLowerCase();
    var cands = doc.querySelectorAll('a,button,input,select,textarea,label,summary,option,[role],[onclick],[tabindex],li,span,div,td,th,p,h1,h2,h3,h4,h5,h6,img');
    var best = null, bestScore = Infinity;
    var hot = 'a,button,input,select,textarea,summary,label,[role=button],[role=link],[role=checkbox],[role=tab],[role=menuitem],[role=option],[onclick]';
    for (var i = 0; i < cands.length; i++) {
      var c = cands[i];
      var l = label(c).toLowerCase();
      if (!l || l.length > t.length * 4 + 40) continue;
      var exact = l === t;
      if (!exact && l.indexOf(t) < 0) continue;
      if (!vis(c)) continue;
      var r = c.getBoundingClientRect();
      var score = (exact ? 0 : 1e12) + (c.matches(hot) ? 0 : 1e9) + r.width * r.height;
      if (score < bestScore) { best = c; bestScore = score; }
    }
    el = best; how = 'text';
    // Native <option> nodes are usually hidden until the dropdown opens.
    // Match their text and aim at the parent <select>.
    if (!el) {
      var opts = doc.querySelectorAll('select option');
      for (var j = 0; j < opts.length; j++) {
        var o = opts[j];
        var ol = String(o.text || o.label || o.value || '').replace(/\s+/g, ' ').trim().toLowerCase();
        if (!ol || ol !== t) continue;
        var selEl = o.parentElement;
        if (!selEl || selEl.tagName !== 'SELECT' || !vis(selEl)) continue;
        el = selEl; how = 'text'; optionValue = o.value; break;
      }
    }
  }
  if (!el) return JSON.stringify({found: false});
  if (mode === 'scroll') { try { el.scrollIntoView({block: 'center', inline: 'center'}); } catch (e) {} }
  if (mode === 'focus') { try { el.focus(); } catch (e) {} }
  var b = el.getBoundingClientRect();
  var found = {found: true, how: how, x: b.left, y: b.top, w: b.width, h: b.height,
    vw: win.innerWidth, vh: win.innerHeight, tag: el.tagName.toLowerCase(),
    label: label(el).slice(0, 80), visible: vis(el)};
  if (optionValue !== null) found.option_value = optionValue;
  return JSON.stringify(found);
}"""


FRAME_BOX_FN = r"""function(mode) {
  if (mode === 'scroll') { try { this.scrollIntoView({block: 'center', inline: 'center'}); } catch (e) {} }
  var r = this.getBoundingClientRect(), st = window.getComputedStyle(this);
  var same = false;
  try { same = !!(this.contentDocument && this.contentDocument.documentElement); } catch (e) {}
  return JSON.stringify({x: r.left + this.clientLeft + (parseFloat(st.paddingLeft) || 0),
    y: r.top + this.clientTop + (parseFloat(st.paddingTop) || 0), w: r.width, h: r.height,
    vw: window.innerWidth, vh: window.innerHeight, src: String(this.src || '').slice(0, 200),
    same_origin: same});
}"""

HIT_FN = r"""function(x, y) {
  var e = document.elementFromPoint(x, y);
  if (!e) return JSON.stringify(null);
  var l = String(e.innerText || e.value || e.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim().slice(0, 80);
  var out = {tag: e.tagName.toLowerCase(), label: l};
  if (e.id) out.id = e.id;
  if (e.tagName === 'IFRAME' || e.tagName === 'FRAME') out.src = String(e.src || '').slice(0, 160);
  return JSON.stringify(out);
}"""

SCROLL_SIG_FN = r"""function(x, y) {
  var se = document.scrollingElement || document.documentElement;
  var parts = [Math.round(window.scrollX), Math.round(window.scrollY), Math.round(se ? se.scrollTop : 0)];
  var e = document.elementFromPoint(x, y);
  while (e && e !== se) { if (e.scrollTop || e.scrollLeft) parts.push(Math.round(e.scrollTop), Math.round(e.scrollLeft)); e = e.parentElement; }
  return JSON.stringify({sig: parts.join(','), y: Math.round(window.scrollY || (se ? se.scrollTop : 0)),
    vw: window.innerWidth, vh: window.innerHeight,
    h: Math.max(document.body ? document.body.scrollHeight : 0, se ? se.scrollHeight : 0)});
}"""

VIEWPORT_FN = r"""(function() {
  var se = document.scrollingElement || document.documentElement;
  var vv = window.visualViewport;
  return JSON.stringify({
    width: window.innerWidth, height: window.innerHeight,
    device_pixel_ratio: window.devicePixelRatio || 1,
    scroll_x: Math.round(window.scrollX || 0),
    scroll_y: Math.round(window.scrollY || (se ? se.scrollTop : 0) || 0),
    page_width: Math.max(document.body ? document.body.scrollWidth : 0, se ? se.scrollWidth : 0),
    page_height: Math.max(document.body ? document.body.scrollHeight : 0, se ? se.scrollHeight : 0),
    outer_width: window.outerWidth, outer_height: window.outerHeight,
    screen: {width: screen.width, height: screen.height,
             avail_width: screen.availWidth, avail_height: screen.availHeight},
    visual_viewport: vv ? {scale: vv.scale, offset_left: vv.offsetLeft, offset_top: vv.offsetTop,
                           width: vv.width, height: vv.height} : null
  });
})()"""


# The inner card steals the click; pick the shallowest card.
_FIND_TARGET_JS = r"""
JSON.stringify((function() {
    var resp = document.querySelector('input[id^="cf-chl-widget"][id$="_response"]');
    if (!resp) return {error: 'no_response_input'};
    var widget = document.querySelector('div[id^="cf-chl-widget"]');
    var cs = widget ? getComputedStyle(widget) : null;
    var anchor = resp.parentElement;
    while (anchor && anchor !== document.body && anchor.parentElement &&
           anchor.getBoundingClientRect().width <= 800) {
        anchor = anchor.parentElement;
    }
    if (!anchor) return {error: 'no_anchor'};
    var matches = [];
    function walk(node, depth) {
        if (!node || node.nodeType !== 1) return;
        var r = node.getBoundingClientRect();
        if (r.width >= 50 && r.width <= 600 && r.height >= 30 && r.height <= 200) {
            matches.push({tag: node.tagName, depth: depth, x: r.left, y: r.top, w: r.width, h: r.height,
                inViewport: r.top >= 0 && r.left >= 0 && r.bottom <= window.innerHeight &&
                            r.right <= window.innerWidth});
        }
        for (var i = 0; i < node.children.length; i++) walk(node.children[i], depth + 1);
    }
    walk(anchor, 0);
    if (matches.length === 0) return {error: 'no_card_matches'};
    // In-viewport first, then shallowest, then largest.
    matches.sort(function(a, b) {
        if (a.inViewport !== b.inViewport) return a.inViewport ? -1 : 1;
        if (a.depth !== b.depth) return a.depth - b.depth;
        return (b.w*b.h) - (a.w*a.h);
    });
    return {
        target: matches[0], candidates: matches.length,
        widgetOpacity: cs ? parseFloat(cs.opacity) : 1,
        widgetVisible: cs ? cs.visibility !== 'hidden' && cs.display !== 'none' : true,
        viewportW: window.innerWidth, viewportH: window.innerHeight,
        hasFocus: document.hasFocus(), visibility: document.visibilityState
    };
})())
"""


_KEY_ALIASES = {
    k.lower(): k
    for k in (
        "Enter",
        "Tab",
        "Escape",
        "Backspace",
        "Delete",
        "ArrowUp",
        "ArrowDown",
        "ArrowLeft",
        "ArrowRight",
        "Home",
        "End",
        "PageUp",
        "PageDown",
    )
}
_KEY_ALIASES.update(
    {
        "return": "Enter",
        "esc": "Escape",
        "up": "ArrowUp",
        "down": "ArrowDown",
        "left": "ArrowLeft",
        "right": "ArrowRight",
        "space": " ",
    }
)
_MODIFIER_ALIASES = {
    "alt": "Alt",
    "control": "Control",
    "ctrl": "Control",
    "meta": "Meta",
    "cmd": "Meta",
    "shift": "Shift",
}
assert set(_MODIFIER_ALIASES.values()) == set(MODIFIER_KEYS)

_ACTIVE_PAGE_PROBE = (
    "(document.visibilityState || '') + '\\n' + (document.hasFocus() ? '1' : '0')"
)


def parse_key_combo(combo: str) -> tuple[list[str], str]:
    raw = (combo or "").strip()
    if not raw:
        raise ValueError("empty key")
    if raw == "+":
        return [], "+"
    parts = [p for p in raw.split("+") if p != ""]
    if raw.endswith("++"):
        parts.append("+")
    *mods, key = parts
    out_mods = []
    for m in mods:
        name = _MODIFIER_ALIASES.get(m.strip().lower())
        if name is None:
            raise ValueError(f"unknown modifier: {m.strip().lower()}")
        out_mods.append(name)
    key = key.strip() or key
    if len(key) != 1:
        named = _KEY_ALIASES.get(key.lower())
        if named is None:
            raise ValueError(f"unknown key: {key}")
        key = named
    return out_mods, key


CHALLENGE_STATUSES = frozenset({403, 429, 503})


def _is_challenge(block: Any, cf: Any) -> bool:
    block = block if isinstance(block, dict) else {}
    cf = cf if isinstance(cf, dict) else {}
    if block.get("blocked"):
        return True
    return str(cf.get("status") or "").lower() in ("unresolved", "timeout", "solved")


class DriverError(Exception):
    def __init__(self, code: str, message: str, status: int = 500) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status

    def __repr__(self) -> str:
        return f"DriverError({self.code!r}, {self.message!r}, status={self.status})"


@contextlib.contextmanager
def _driver_errors(what: str, code: str = "EVAL_FAILED") -> Generator[None]:
    try:
        yield
    except DriverError:
        raise
    except NoPage as e:
        raise DriverError("NO_TAB", str(e)) from e
    except DriverGone as e:
        raise DriverError("CDP_DISCONNECTED", f"{what}: {e}", 503) from e
    except Exception as e:
        raise DriverError(code, f"{what}: {e or type(e).__name__}") from e


def _json(val: Any) -> Any:
    if isinstance(val, str):
        try:
            return json.loads(val)
        except ValueError:
            return val
    return val


def _hash_only_change(prev: str, nxt: str) -> bool:
    try:
        a, b = urlparse(prev or ""), urlparse(nxt or "")
    except ValueError:
        return False
    return a._replace(fragment="") == b._replace(fragment="") and a != b


def _spawn(coro: Coroutine[Any, Any, Any]) -> None:
    try:
        asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        coro.close()


class BrowserDriver:
    def __init__(
        self,
        slot_id: int,
        container_name: str,
        port: int,
        display_num: int,
        docker_client: docker.DockerClient,
        solver: CaptchaSolver | None = None,
        user_data_dir: str = "",
        driver: str = "cdp",
        flows_path: Path | None = None,
    ) -> None:
        self.slot_id = slot_id
        self.container_name = container_name
        self.port = port
        self.display_num = display_num
        self._docker = docker_client
        self.user_data_dir = user_data_dir
        self._solver = solver
        self.d: Driver = make_driver(driver, port=port, slot_id=slot_id)
        self.d.on_page_event(self._on_page_event)
        self._connected = False
        # Held only inside _live()'s reconnect branch.
        self._reconnect_lock = asyncio.Lock()
        self._closed = False
        self._flows_path = flows_path
        self._network: NetworkBuffer | None = None
        self._session_recorder: SessionRecorder | None = None
        self._geo: GeoInfo | None = None
        self._fingerprint: FingerprintInfo | None = None
        # Fired when a block is first detected, before any CapSolver wait.
        self._attention_hook: AttentionHook | None = None
        # At most one page-capture job runs at a time.
        self._capture_task: asyncio.Task[Any] | None = None
        self._capture_last_url = ""
        # Page events schedule captures only while this is on.
        self._capture_pages = False
        # Pool Settings (PAIRTAB_RECORD_* knobs); None means all on.
        self.settings: Any = None
        self._staged_names: list[str] = []
        self._chooser_intercept_on = False
        self._pending_chooser: FileChooser | None = None
        # One mouse per slot; remembers position per page.
        self._pointer = HumanPointer()

    def set_geo(self, geo: GeoInfo | None) -> None:
        self._geo = geo

    def set_fingerprint(self, fp: FingerprintInfo | None) -> None:
        self._fingerprint = fp

    def set_attention_hook(self, hook: AttentionHook | None) -> None:
        self._attention_hook = hook

    async def _attention(self, kind: str = "", message: str = "") -> None:
        if self._attention_hook is not None:
            await self._quiet(self._attention_hook(kind, message), "attention hook")

    async def _quiet(self, aw: Awaitable[Any], what: str) -> Any:
        try:
            return await aw
        except Exception as e:  # noqa: BLE001
            _LOG.debug("[driver:%d] %s: %s", self.slot_id, what, e)
            return None

    async def attach(self) -> None:
        async with self._reconnect_lock:
            if not self._connected:
                await self._connect()

    async def _connect(self) -> None:
        await self.d.connect()
        await self.d.apply_identity(self._geo, self._fingerprint)
        self._connected = True
        _LOG.info(
            "[driver:%d] %s connected on port %d", self.slot_id, self.d.name, self.port
        )

    async def _live(self) -> Driver:
        if self._closed:
            raise DriverError("CDP_DISCONNECTED", "driver is closed", 410)
        if self._connected and await self.d.alive():
            return self.d
        async with self._reconnect_lock:
            if self._connected and await self.d.alive():
                return self.d
            _LOG.warning(
                "[driver:%d] browser connection lost, reconnecting", self.slot_id
            )
            self._connected = False
            await self._quiet(self.d.close(), "close stale connection")
            try:
                await self._connect()
            except Exception as e:
                raise DriverError(
                    "CDP_DISCONNECTED", f"failed to reattach to the browser: {e}", 503
                ) from e
            return self.d

    async def quit_chrome(self, *, flush_wait: float = 0.5) -> None:
        # A clean exit avoids the crash-restore bubble.
        if self._closed or not self._connected:
            return
        await self._quiet(self.d.quit(), "quit")
        await asyncio.sleep(flush_wait)

    async def close(self) -> None:
        self._closed = True
        self._cancel_capture_job()
        if self._network is not None:
            await self._quiet(self._network.stop(), "network stop")
            self._network = None
        await self._quiet(asyncio.wait_for(self.d.close(), timeout=2.0), "driver close")
        self._connected = False

    def _skip_url(self, url: str) -> bool:
        if is_non_html_page_url(url):
            return True
        return bool(
            url
            and self._network is not None
            and self._network.has_binary_document_for_url(url)
        )

    async def _page(self) -> Driver:
        # A visible tab counts; the dashboard can steal OS focus.
        d = await self._live()
        with _driver_errors("page list"):
            pages = await d.pages()
        if not pages:
            raise DriverError("NO_TAB", "browser has no page tabs")
        if len(pages) > 1:
            focused, visible, usable = [], [], []
            for p in pages:
                if self._skip_url(p.url):
                    continue
                usable.append(p)
                try:
                    vis, _, has_focus = str(
                        await d.evaluate(
                            _ACTIVE_PAGE_PROBE,
                            frame=p.ref,
                            timeout=PROBE_TIMEOUT_S,
                        )
                        or ""
                    ).partition("\n")
                except Exception:  # noqa: BLE001
                    continue
                if vis.strip() == "visible":
                    (focused if has_focus.strip() == "1" else visible).append(p)
            chosen = (focused or visible or usable or pages)[0]
            d.use_page(chosen.ref)
        return d

    async def _eval(
        self, d: Driver, js: str, frame: str | None = None, timeout: float = 30.0
    ) -> Any:
        try:
            return await d.evaluate(js, frame=frame, timeout=timeout)
        except ScriptError as e:
            raise DriverError("EVAL_FAILED", f"page script error: {e}") from e

    async def _eval_json(self, d: Driver, js: str, frame: str | None = None) -> Any:
        return _json(await self._eval(d, js, frame))

    async def _eval_str(self, d: Driver, js: str) -> str:
        val = await self._eval(d, js)
        if val is None:
            return ""
        if isinstance(val, (str, int, float, bool)):
            return str(val)
        raise DriverError(
            "EVAL_FAILED", f"evaluate returned {type(val).__name__}, expected string"
        )

    async def _href_title(self, d: Driver) -> tuple[str, str]:
        raw = await d.evaluate(
            "(location.href || '') + '\\n' + (document.title || '')", timeout=5.0
        )
        href, _, title = str(raw or "").partition("\n")
        return href.strip(), title

    async def _viewport(self, d: Driver) -> tuple[float, float]:
        try:
            v = await self._eval_json(
                d, "JSON.stringify([window.innerWidth, window.innerHeight])"
            )
            return float(v[0]), float(v[1])
        except Exception:  # noqa: BLE001
            return 1280.0, 800.0

    async def apply_geo_spoof(self, geo: GeoInfo | None = None) -> None:
        if geo is not None:
            self._geo = geo
        if not self._connected:
            _LOG.warning("[driver:%d] apply_geo_spoof: not connected yet", self.slot_id)
            return
        d = await self._live()
        with _driver_errors("identity"):
            await d.apply_identity(self._geo, self._fingerprint)

    async def reinject_stealth(self) -> None:
        await self.apply_geo_spoof(None)

    async def detect_browserleaks_geo(
        self,
        url: str = DEFAULT_BROWSERLEAKS_URL,
        *,
        proxy: str | None = None,
        timeout: float = 60.0,
    ) -> GeoInfo:
        _LOG.info(
            "[driver:%d] GEO DETECT start url=%s timeout=%.0fs",
            self.slot_id,
            url,
            timeout,
        )
        try:
            await self.load(url, timeout=int(timeout))
        except Exception as e:
            raise DriverError(
                "GEO_DETECT_FAILED", f"navigate to browserleaks failed: {e}", status=502
            ) from e
        deadline = time.monotonic() + max(5.0, timeout)
        last_err: Exception | None = None
        while time.monotonic() < deadline:
            try:
                d = await self._page()
                if await d.evaluate(_BROWSERLEAKS_READY_JS):
                    geo = parse_browserleaks_html(
                        str((await self.html()).get("html") or ""), proxy=proxy
                    )
                    _LOG.info(
                        "[driver:%d] GEO DETECT ok ip=%s city=%s region=%s country=%s tz=%s",
                        self.slot_id,
                        geo.ip,
                        geo.city,
                        geo.region,
                        geo.country_code,
                        geo.timezone,
                    )
                    return geo
            except Exception as e:  # noqa: BLE001
                last_err = e
            await asyncio.sleep(0.5)
        msg = f"browserleaks page not ready / unparseable: {last_err or 'timeout'}"
        _LOG.warning("[driver:%d] GEO DETECT failed: %s", self.slot_id, msg)
        raise DriverError("GEO_DETECT_FAILED", msg, status=502)

    def _xdotool_focus(self) -> bool:
        env = {"DISPLAY": f":{self.display_num}"}
        try:
            container = self._docker.containers.get(self.container_name)
            search = container.exec_run(
                ["xdotool", "search", "--name", self.d.window_name], environment=env
            )
            out = (search.output or b"").decode("utf-8", "replace").split()
            if search.exit_code != 0 or not out:
                return False
            activate = container.exec_run(
                ["xdotool", "windowactivate", "--sync", out[-1]], environment=env
            )
            return bool(activate.exit_code == 0)
        except Exception as e:  # noqa: BLE001
            _LOG.debug("xdotool focus failed on slot %d: %s", self.slot_id, e)
            return False

    async def _ensure_focus(self, d: Driver) -> None:
        await self._quiet(
            d.evaluate(
                "(function(){try{window.focus();if(document.body)document.body.focus();}catch(e){}})()",
                timeout=5.0,
            ),
            "window.focus()",
        )
        await self._quiet(d.bring_to_front(), "bring to front")
        await self._quiet(
            asyncio.get_running_loop().run_in_executor(None, self._xdotool_focus),
            "xdotool focus",
        )
        await asyncio.sleep(0.15)

    async def _has_focus(self, d: Driver) -> bool | None:
        raw = await self._quiet(
            d.evaluate("document.hasFocus()", timeout=5.0), "hasFocus"
        )
        return None if raw is None else bool(raw)

    async def _locate(
        self,
        d: Driver,
        *,
        selector: str = "",
        text: str = "",
        frame: str = "",
        mode: str = "",
    ) -> dict[str, Any]:
        args = f"{json.dumps(selector or '')}, {json.dumps(text or '')}, {json.dumps(mode)}"
        expr = f"({FIND_FN})(document, {args})"
        box: dict[str, Any] | None = None
        ref: str | None = None
        if frame:
            box = await self._eval_json(
                d,
                (
                    f"(function(){{var el=({FRAME_FIND_FN})({json.dumps(frame)});"
                    f"return el ? ({FRAME_BOX_FN}).call(el, {json.dumps(mode)}) : null;}})()"
                ),
            )
            if not isinstance(box, dict):
                raise DriverError(
                    "ELEMENT_NOT_FOUND", f"frame did not match: {frame}", status=404
                )
            ref = await d.iframe_ref(frame)
            if ref is None:
                raise DriverError(
                    "ELEMENT_NOT_FOUND",
                    f"frame not reachable yet: {box.get('src') or frame}",
                    status=404,
                )
        info = await self._eval_json(d, expr, frame=ref)
        if not isinstance(info, dict) or not info.get("found"):
            where = f" in frame {frame!r}" if frame else ""
            raise DriverError(
                "ELEMENT_NOT_FOUND",
                f"no element matched {selector or text!r}{where}",
                status=404,
            )
        if box is not None:
            info["x"] = float(info["x"]) + float(box["x"])
            info["y"] = float(info["y"]) + float(box["y"])
            info["vw"], info["vh"] = box["vw"], box["vh"]
            info["frame"] = box.get("src") or frame
        return info

    @staticmethod
    def _in_view(info: dict[str, Any]) -> bool:
        cx = float(info["x"]) + float(info["w"]) / 2
        cy = float(info["y"]) + float(info["h"]) / 2
        vw, vh = float(info.get("vw") or 0), float(info.get("vh") or 0)
        return 0 <= cx <= vw and vh * 0.06 <= cy <= vh * 0.94

    async def _scroll_into_view(
        self, d: Driver, info: dict[str, Any], **find: str
    ) -> tuple[dict[str, Any], str]:
        if self._in_view(info):
            return info, ""
        stuck = 0
        for _ in range(25):
            vh = float(info.get("vh") or 800)
            vw = float(info.get("vw") or 1280)
            cy = float(info["y"]) + float(info["h"]) / 2
            dy = cy - vh * random.uniform(0.38, 0.55)
            step = max(-vh * 0.9, min(vh * 0.9, dy))
            await self._pointer.wheel(d.mouse, d.page, step, viewport=(vw, vh))
            await asyncio.sleep(random.uniform(0.15, 0.3))
            prev_y = float(info["y"])
            info = await self._locate(d, **find)
            if self._in_view(info):
                return info, "wheel"
            stuck = stuck + 1 if abs(float(info["y"]) - prev_y) < 2 else 0
            if stuck >= 2:
                break
        info = await self._locate(d, mode="scroll", **find)
        await asyncio.sleep(0.15)
        info = await self._locate(d, **find)
        return info, "js"

    async def _hit_at(self, d: Driver, x: float, y: float) -> Any:
        try:
            return await self._eval_json(d, f"({HIT_FN})({float(x)}, {float(y)})")
        except Exception:  # noqa: BLE001
            return None

    async def _resolve_point(
        self,
        d: Driver,
        *,
        selector: str = "",
        text: str = "",
        frame: str = "",
        x: float | None = None,
        y: float | None = None,
        scroll: bool = True,
        exact: bool = False,
    ) -> tuple[float, float, float, tuple[float, float], dict[str, Any], str]:
        if x is not None and y is not None:
            vw, vh = await self._viewport(d)
            return (
                float(x),
                float(y),
                10.0,
                (vw, vh),
                {"x": float(x), "y": float(y)},
                "",
            )
        if not (selector or text):
            raise DriverError(
                "BAD_REQUEST", "need selector, text, or x and y", status=400
            )
        find = {"selector": selector, "text": text, "frame": frame}
        info = await self._locate(d, **find)
        scrolled = ""
        if scroll:
            info, scrolled = await self._scroll_into_view(d, info, **find)
        bx, by, bw, bh = (float(info[k]) for k in ("x", "y", "w", "h"))
        if bw < 1 or bh < 1:
            raise DriverError(
                "ELEMENT_NOT_VISIBLE",
                f"element has no size (hidden?): {selector or text!r}",
                status=409,
            )
        px, py = (bx + bw / 2, by + bh / 2) if exact else pick_point(bx, by, bw, bh)
        target = {k: info[k] for k in ("tag", "label", "how", "frame") if info.get(k)}
        target["box"] = [round(bx), round(by), round(bw), round(bh)]
        return (
            px,
            py,
            min(bw, bh),
            (float(info["vw"]), float(info["vh"])),
            target,
            scrolled,
        )

    async def pointer_action(
        self,
        *,
        selector: str = "",
        text: str = "",
        frame: str = "",
        x: float | None = None,
        y: float | None = None,
        action: str = "click",
        speed: str = "normal",
        button: str = "left",
        click_count: int = 1,
    ) -> dict[str, Any]:
        d = await self._page()
        with _driver_errors(f"{action} error"):
            px, py, width, vp, target, scrolled = await self._resolve_point(
                d,
                selector=selector,
                text=text,
                frame=frame,
                x=x,
                y=y,
            )
            target.pop("box", None)
            hit = await self._hit_at(d, px, py)
            if action == "hover":
                await self._pointer.move(
                    d.mouse, d.page, px, py, width=width, speed=speed, viewport=vp
                )
            else:
                await self._pointer.click(
                    d.mouse,
                    d.page,
                    px,
                    py,
                    width=width,
                    speed=speed,
                    viewport=vp,
                    button=button,
                    click_count=click_count,
                )
                # Clicking a closed native <select> does not pick an option.
                if text:
                    await self._choose_native_option(d, text, frame)
        out: dict[str, Any] = {
            "status": "hovered" if action == "hover" else "clicked",
            "x": round(px),
            "y": round(py),
            "target": target,
            "hit": hit,
        }
        if selector:
            out["selector"] = selector
        if scrolled:
            out["scrolled"] = scrolled
        return out

    async def drag_action(
        self,
        *,
        selector: str = "",
        text: str = "",
        frame: str = "",
        x: float | None = None,
        y: float | None = None,
        to_selector: str = "",
        to_text: str = "",
        to_frame: str = "",
        to_x: float | None = None,
        to_y: float | None = None,
        dx: float | None = None,
        dy: float | None = None,
        speed: str = "human",
        button: str = "left",
    ) -> dict[str, Any]:
        d = await self._page()
        with _driver_errors("drag error"):
            sx, sy, width, vp, source, scrolled = await self._resolve_point(
                d,
                selector=selector,
                text=text,
                frame=frame,
                x=x,
                y=y,
                exact=True,
            )
            if to_x is not None and to_y is not None:
                ex, ey = float(to_x), float(to_y)
                dest: dict[str, Any] = {"x": ex, "y": ey}
            elif dx is not None or dy is not None:
                ex, ey = sx + float(dx or 0), sy + float(dy or 0)
                dest = {"dx": float(dx or 0), "dy": float(dy or 0)}
            elif to_selector or to_text:
                # No scrolling mid-drag: the drop target must already be visible.
                ex, ey, _, _, dest, _ = await self._resolve_point(
                    d,
                    selector=to_selector,
                    text=to_text,
                    frame=to_frame,
                    scroll=False,
                )
            else:
                raise DriverError(
                    "BAD_REQUEST",
                    "need to_x and to_y, dx/dy, or to_selector/to_text",
                    status=400,
                )
            hit_start = await self._hit_at(d, sx, sy)
            held = await self._pointer.drag(
                d.mouse,
                d.page,
                (sx, sy),
                (ex, ey),
                width=width,
                speed=speed,
                viewport=vp,
                button=button,
            )
            hit_end = await self._hit_at(d, ex, ey)
        out: dict[str, Any] = {
            "status": "dragged",
            "from": {"x": round(sx), "y": round(sy)},
            "to": {"x": round(ex), "y": round(ey)},
            "held_ms": round(held * 1000),
            "target": source,
            "destination": dest,
            "hit": hit_start,
            "hit_end": hit_end,
        }
        if scrolled:
            out["scrolled"] = scrolled
        return out

    def _buttons_held(self, key: str) -> list[str]:
        held = self._pointer.held(key)
        return [b for b, m in (("left", 1), ("right", 2), ("middle", 4)) if held & m]

    async def mouse_action(
        self,
        action: str,
        *,
        x: float | None = None,
        y: float | None = None,
        button: str = "left",
        speed: str = "human",
    ) -> dict[str, Any]:
        act = (action or "").strip().lower()
        if act not in ("move", "down", "up", "position"):
            raise DriverError(
                "BAD_REQUEST",
                f"action must be move, down, up, or position (got {action!r})",
                status=400,
            )
        if act == "move" and (x is None or y is None):
            raise DriverError("BAD_REQUEST", "move needs x and y", status=400)
        d = await self._page()
        key = d.page
        with _driver_errors(f"mouse {act} error"):
            vp = await self._viewport(d)
            if act != "position" and x is not None and y is not None:
                await self._pointer.move(
                    d.mouse, key, float(x), float(y), speed=speed, viewport=vp
                )
            if act == "down":
                await self._pointer.down(d.mouse, key, button=button, viewport=vp)
            elif act == "up":
                await self._pointer.up(d.mouse, key, button=button, viewport=vp)
            pos = self._pointer.position(key)
            hit = await self._hit_at(d, pos[0], pos[1]) if pos else None
        return {
            "status": act,
            "x": round(pos[0]) if pos else None,
            "y": round(pos[1]) if pos else None,
            "buttons_held": self._buttons_held(key),
            "hit": hit,
        }

    async def scroll(
        self,
        amount: str = "page",
        px: int | None = None,
    ) -> dict[str, Any]:
        kind = (amount or "page").strip().lower() or "page"
        if kind == "down":
            kind = "page"
        if kind not in ("page", "up", "top", "bottom", "px"):
            raise DriverError(
                "BAD_REQUEST",
                f"scroll amount must be page, down, up, top, bottom, or px (got {amount!r})",
                status=400,
            )
        d = await self._page()
        key = d.page

        async def sig() -> dict[str, Any]:
            vw, vh = await self._viewport(d)
            pos = self._pointer.position(key) or (vw / 2, vh / 2)
            return await self._eval_json(d, f"({SCROLL_SIG_FN})({pos[0]}, {pos[1]})")

        with _driver_errors("scroll error"):
            before = await sig()
            vw, vh = float(before["vw"]), float(before["vh"])
            if kind in ("bottom", "top"):
                sign = 1.0 if kind == "bottom" else -1.0
                now = before
                for _ in range(40):
                    if kind == "top" and not now.get("y"):
                        break
                    await self._pointer.wheel(
                        d.mouse,
                        key,
                        sign * vh * random.uniform(0.8, 0.95),
                        viewport=(vw, vh),
                    )
                    await asyncio.sleep(random.uniform(0.2, 0.4))
                    last, now = now, await sig()
                    if now["sig"] == last["sig"]:
                        break
            else:
                if kind == "px":
                    delta = float(px if px is not None else 800)
                else:
                    delta = max(vh * random.uniform(0.75, 0.9), 400.0) * (
                        -1 if kind == "up" else 1
                    )
                await self._pointer.wheel(d.mouse, key, delta, viewport=(vw, vh))
                await asyncio.sleep(random.uniform(0.2, 0.35))
            after = await sig()
        if after.get("sig") == before.get("sig") and not (kind == "px" and not px):
            out = await self.eval(scroll_js(kind, px))
            return {
                "status": "scrolled",
                "amount": kind,
                "how": "js",
                "result": out.get("result"),
            }
        result = json.dumps(
            {
                "before": before.get("y"),
                "after": after.get("y"),
                "height": after.get("h"),
                "moved": True,
            }
        )
        return {"status": "scrolled", "amount": kind, "how": "wheel", "result": result}

    async def viewport_info(self) -> dict[str, Any]:
        d = await self._page()
        with _driver_errors("viewport error"):
            info = await self._eval_json(d, VIEWPORT_FN)
        if not isinstance(info, dict):
            raise DriverError("EVAL_FAILED", "viewport probe returned nothing")
        pos = self._pointer.position(d.page)
        info["pointer"] = {"x": round(pos[0]), "y": round(pos[1])} if pos else None
        info["buttons_held"] = self._buttons_held(d.page)
        return info

    async def press(self, keys: str, count: int = 1) -> dict[str, Any]:
        try:
            mods, key = parse_key_combo(keys)
        except ValueError as e:
            raise DriverError("BAD_REQUEST", str(e), status=400) from e
        d = await self._page()
        with _driver_errors("press error"):
            for _ in range(max(1, min(int(count or 1), 50))):
                for m in mods:
                    await d.key_down(m)
                    await asyncio.sleep(random.uniform(0.03, 0.08))
                await d.key_down(key)
                await asyncio.sleep(random.uniform(0.05, 0.12))
                await d.key_up(key)
                for m in reversed(mods):
                    await asyncio.sleep(random.uniform(0.02, 0.06))
                    await d.key_up(m)
                await asyncio.sleep(random.uniform(0.08, 0.2))
        return {"status": "pressed", "keys": keys, "count": count}

    async def _choose_native_option(self, d: Driver, text: str, frame: str) -> None:
        want = json.dumps(text)
        js = (
            "(function(want){want=String(want||'').replace(/\\s+/g,' ').trim().toLowerCase();"
            "if(!want)return '0';var opts=document.querySelectorAll('select option');"
            "for(var i=0;i<opts.length;i++){var o=opts[i];"
            "var l=String(o.text||o.label||o.value||'').replace(/\\s+/g,' ').trim().toLowerCase();"
            "if(l!==want)continue;var s=o.parentElement;"
            "if(!s||s.tagName!=='SELECT')continue;s.value=o.value;o.selected=true;"
            "s.dispatchEvent(new Event('input',{bubbles:true}));"
            "s.dispatchEvent(new Event('change',{bubbles:true}));"
            "return s.value===o.value?'1':'0';}return '0';})(" + want + ")"
        )
        ref = await d.iframe_ref(frame) if frame else None
        try:
            await self._eval(d, js, ref)
        except Exception:  # noqa: BLE001
            return

    async def _type_chars(
        self, d: Driver, text: str, min_delay: float, max_delay: float
    ) -> None:
        rng = random.Random()
        for ch in text:
            key = "Enter" if ch in ("\n", "\r") else ch
            if key == "Enter" or " " <= ch <= "~":
                await d.key_down(key)
                await d.key_up(key)
            else:
                await d.insert_text(ch)
            await asyncio.sleep(key_delay(min_delay, max_delay, ch, rng))

    async def _focus_target(
        self, selector: str, frame: str, click_first: bool
    ) -> Driver:
        if click_first:
            await self.pointer_action(selector=selector, frame=frame)
            await asyncio.sleep(random.uniform(0.08, 0.2))
        else:
            # Keep focus on the field after a prior click.
            await self._locate(
                await self._page(), selector=selector, frame=frame, mode="focus"
            )
        return await self._page()

    async def fill(self, selector: str, value: str, frame: str = "") -> dict[str, Any]:
        with _driver_errors("Fill error"):
            d = await self._focus_target(selector, frame, True)
            await self.press("Control+a")
            await self.press("Backspace")
            if len(value) > 200:
                await d.insert_text(value)
            else:
                await self._type_chars(d, value, 0.03, 0.12)
        return {"status": "filled", "selector": selector}

    async def type(
        self,
        selector: str,
        text: str,
        min_delay: float = 0.2,
        max_delay: float = 0.5,
        click_first: bool = True,
        frame: str = "",
    ) -> dict[str, Any]:
        with _driver_errors("Type error"):
            d = await self._focus_target(selector, frame, click_first)
            await self._type_chars(d, text, min_delay, max_delay)
        _LOG.info(
            "[driver:%d] Typed %d chars into %s", self.slot_id, len(text), selector
        )
        return {"status": "typed", "selector": selector, "chars": len(text)}

    async def _find_cf_target(self, d: Driver, timeout: int) -> dict[str, Any] | None:
        deadline = time.monotonic() + timeout
        last_err = None
        while time.monotonic() < deadline:
            try:
                info = json.loads(await d.evaluate(_FIND_TARGET_JS, timeout=5.0))
            except (TimeoutError, json.JSONDecodeError, TypeError, ScriptError):
                info = None
            if info and "error" in info:
                last_err = info["error"]
            elif info:
                target = info.get("target", {})
                if (
                    info.get("widgetOpacity", 0) >= 0.99
                    and info.get("widgetVisible")
                    and target.get("inViewport")
                ):
                    return info
                last_err = (
                    f"not_ready(opacity={info.get('widgetOpacity')},"
                    f"inViewport={target.get('inViewport')})"
                )
            await asyncio.sleep(0.2)
        _LOG.debug("CF target poll exhausted, last state: %s", last_err)
        return None

    async def solve_cf_turnstile(self, d: Driver, timeout: int = 15) -> dict[str, Any]:
        # The widget checks hasFocus when it initializes.
        title = str(await d.evaluate("document.title", timeout=5.0) or "")
        if "Just a moment" not in title:
            return {"status": "skipped", "reason": "no_challenge"}
        find_timeout = max(5, timeout // 2)
        resolve_timeout = max(5, timeout - find_timeout)

        await self._ensure_focus(d)
        info = await self._find_cf_target(d, find_timeout)
        if not info:
            _LOG.warning("CF SOLVE timeout phase=find initial_title=%r", title)
            return {"status": "timeout", "phase": "find"}
        await self._ensure_focus(d)
        post_focus = await self._has_focus(d)

        target = info["target"]
        cx = int(target["x"] + target["w"] / 2 + random.uniform(-8, 8))
        cy = int(target["y"] + target["h"] / 2 + random.uniform(-5, 5))
        _LOG.info(
            "CF SOLVE click=(%d,%d) tag=%s depth=%d size=%dx%d viewport=%dx%d "
            "opacity=%.2f visibility=%s focus_pre=%s focus_post=%s candidates=%d",
            cx,
            cy,
            target["tag"],
            target["depth"],
            int(target["w"]),
            int(target["h"]),
            info["viewportW"],
            info["viewportH"],
            info["widgetOpacity"],
            info["visibility"],
            info["hasFocus"],
            post_focus,
            info["candidates"],
        )
        await self._pointer.click(
            d.mouse, d.page, cx, cy, width=24, viewport=await self._viewport(d)
        )

        deadline = time.monotonic() + resolve_timeout
        while time.monotonic() < deadline:
            await asyncio.sleep(0.5)
            title = str(
                await self._quiet(d.evaluate("document.title", timeout=5.0), "title")
                or ""
            )
            if "Just a moment" not in title:
                _LOG.info("CF SOLVE done new_title=%r", title)
                return {"status": "done", "target": target, "diagnostics": info}
        _LOG.warning(
            "CF SOLVE unresolved click=(%d,%d) tag=%s depth=%d focus_pre=%s focus_post=%s title_after=%r",
            cx,
            cy,
            target["tag"],
            target["depth"],
            info["hasFocus"],
            post_focus,
            title,
        )
        return {"status": "unresolved", "target": target, "diagnostics": info}

    async def _wait_for_human_block(
        self,
        d: Driver,
        *,
        kind: str = "press_hold",
        timeout: float = HUMAN_WAIT_SECS,
        interval: float = HUMAN_WAIT_POLL_SECS,
    ) -> dict[str, Any]:
        last = await detect_block(d)
        deadline = time.monotonic() + max(0.0, float(timeout))
        while time.monotonic() < deadline:
            if not last.blocked or last.kind != kind:
                await self._attention()
                break
            await asyncio.sleep(max(0.01, float(interval)))
            last = await detect_block(d)
        return last.as_dict()

    async def _solve(self, d: Driver, verdict: BlockVerdict) -> BlockVerdict:
        solver = self._solver
        enabled = getattr(solver, "enabled_kinds", set()) if solver else set()
        if solver is None or verdict.kind not in enabled:
            _LOG.info(
                "[driver:%d] Block kind=%s not solvable (solver=%s enabled_kinds=%s)",
                self.slot_id,
                verdict.kind,
                bool(solver),
                sorted(enabled),
            )
            return verdict
        # The widget sitekey often renders after the URL/title signals.
        if not verdict.sitekey:
            verdict = await wait_for_sitekey(d, verdict, timeout=5.0)
        if not verdict.sitekey:
            _LOG.info(
                "[driver:%d] No sitekey for kind=%s after wait",
                self.slot_id,
                verdict.kind,
            )
            return verdict
        token = await solver.solve(
            kind="recaptcha_v2" if verdict.kind == "google_sorry" else verdict.kind,
            sitekey=verdict.sitekey,
            page_url=verdict.page_url,
            data_s=verdict.data_s,
        )
        if not token:
            _LOG.warning(
                "[driver:%d] CapSolver returned no token kind=%s sitekey=%s...",
                self.slot_id,
                verdict.kind,
                verdict.sitekey[:16],
            )
            return verdict
        if not await solver.inject_token(
            d,
            verdict.kind,
            token,
            data_s=verdict.data_s,
            callback=verdict.sorry_callback,
        ):
            _LOG.warning(
                "[driver:%d] Token inject failed kind=%s", self.slot_id, verdict.kind
            )
            return verdict
        recheck = await detect_block(d)
        if recheck.blocked:
            _LOG.warning(
                "[driver:%d] still blocked after solve (kind=%s)",
                self.slot_id,
                recheck.kind,
            )
            return verdict
        _LOG.info("[driver:%d] block cleared after solve", self.slot_id)
        return recheck

    async def _detect_and_solve(self, d: Driver, url: str) -> dict[str, Any]:
        verdict = await detect_block(d)
        if not verdict.blocked:
            return verdict.as_dict()
        _LOG.info(
            "[driver:%d] Block detected kind=%s signal=%s url=%s",
            self.slot_id,
            verdict.kind,
            verdict.signal,
            url[:80],
        )
        # Tell the dashboard now; a CapSolver solve can take up to 120s.
        await self._attention(
            verdict.kind or "captcha",
            f"Block detected ({verdict.kind}), solving or waiting for a human",
        )
        verdict = await self._solve(d, verdict)
        if not verdict.blocked:
            await self._attention()
        return verdict.as_dict()

    async def solve_block(self, url: str = "") -> dict[str, Any]:
        d = await self._page()
        page_url = url or str(
            await self._quiet(d.evaluate("location.href", timeout=5.0), "location.href")
            or ""
        )
        return await self._detect_and_solve(d, page_url or "about:blank")

    def _network_capturing(self) -> bool:
        return bool(self._network is not None and self._network.enabled)

    async def _settle_title(self, d: Driver) -> str:
        end = time.monotonic() + TITLE_SETTLE_S
        while time.monotonic() < end:
            await asyncio.sleep(0.1)
            try:
                _, title = await self._href_title(d)
            except Exception:  # noqa: BLE001
                continue
            if title.strip():
                return title
        return ""

    async def _trace_navigation(self, d: Driver) -> Any:
        start = getattr(d, "trace_navigation", None)
        if start is None:
            return None
        try:
            if not await start():
                return None
        except Exception:  # noqa: BLE001
            return None
        get = getattr(d, "navigation_trace", None)
        return get() if get is not None else None

    async def _href_title_ready(self, d: Driver) -> tuple[str, str, str]:
        raw = await d.evaluate(
            "(location.href || '') + '\\n' + (document.readyState || '') + '\\n'"
            " + (document.title || '')",
            timeout=5.0,
        )
        href, _, rest = str(raw or "").partition("\n")
        ready, _, title = rest.partition("\n")
        return href.strip(), title, ready.strip()

    async def _meta_refresh(self, d: Driver) -> tuple[float, str] | None:
        """Delay and target of a meta refresh on the page, if any."""
        try:
            raw = await d.evaluate(META_REFRESH_JS, timeout=5.0)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(raw, str) or not raw:
            return None
        m = _META_REFRESH_RE.match(raw)
        if not m:
            return None
        try:
            delay = float(m.group(1) or 0)
        except ValueError:
            return None
        target = str(m.group(2) or "")
        return delay, target.strip()

    @staticmethod
    def _refresh_header(trace: Any) -> tuple[float, str] | None:
        """Delay and target of an HTTP Refresh response header, if any."""
        doc = trace.last() if trace is not None else None
        raw = _header_value(getattr(doc, "headers", None), "refresh") if doc else ""
        if not raw:
            return None
        m = _META_REFRESH_RE.match(raw)
        if not m:
            return None
        try:
            delay = float(m.group(1) or 0)
        except ValueError:
            return None
        return delay, str(m.group(2) or "").strip()

    async def _await_document(
        self,
        d: Driver,
        trace: Any,
        deadline: float,
        target: Any,
        href: str,
        title: str,
    ) -> tuple[str, str]:
        # Wait for the new document to commit and finish loading. Until it
        # commits, the old document still reports readyState complete.
        while time.monotonic() < deadline:
            try:
                href, title, ready = await self._href_title_ready(d)
            except Exception:  # noqa: BLE001
                ready = ""
            last = trace.last()
            if last is not None and last is not target and target is not None:
                target = last
            committed = (
                target is None
                or bool(target.failed)
                or (
                    bool(target.chain)
                    and (
                        urls_equal(target.chain[-1], href)
                        or href.startswith("chrome-error://")
                    )
                )
            )
            if (
                ready == "complete"
                and committed
                and (target is None or target.final_status is not None or target.failed)
            ):
                break
            await asyncio.sleep(0.05)
        if not title.strip():
            title = await self._settle_title(d)
        return href, title

    async def _follow_client_redirects(
        self, d: Driver, trace: Any, deadline: float, href: str, title: str
    ) -> tuple[str, str]:
        """Follow JS / meta-refresh redirects that fire soon after the page landed.

        A scheduled navigation reported by CDP (Page.frameScheduledNavigation) is
        followed when its delay is at most CLIENT_REDIRECT_MAX_S. Otherwise the
        page is watched for CLIENT_REDIRECT_GRACE_S for a redirect to start; a
        meta refresh with a longer delay is not waited on.
        """
        if trace is None:
            return href, title
        # A client redirect may already have started a newer document before the
        # first one was seen as landed; wait for that document instead.
        last = trace.last()
        if (
            last is not None
            and last.via
            and last.chain
            and not urls_equal(last.chain[-1], href)
            and not last.failed
        ):
            href, title = await self._await_document(
                d, trace, deadline, last, href, title
            )
        while True:
            now = time.monotonic()
            if now >= deadline:
                return href, title
            docs = trace.document_count()
            sched = trace.scheduled
            wait_until: float | None = None
            if sched is not None:
                if sched.delay > CLIENT_REDIRECT_MAX_S:
                    return href, title
                wait_until = sched.at + sched.delay + CLIENT_REDIRECT_SLACK_S
            else:
                meta = await self._meta_refresh(d)
                if meta is None:
                    meta = self._refresh_header(trace)
                if meta is not None and meta[0] > CLIENT_REDIRECT_MAX_S:
                    return href, title
                if meta is not None:
                    wait_until = now + meta[0] + CLIENT_REDIRECT_SLACK_S
                else:
                    wait_until = now + CLIENT_REDIRECT_GRACE_S
            wait_until = min(wait_until, deadline)
            started = False
            while time.monotonic() < wait_until:
                if trace.document_count() > docs:
                    started = True
                    break
                if sched is None and trace.scheduled is not None:
                    sched = trace.scheduled
                    if sched.delay > CLIENT_REDIRECT_MAX_S:
                        return href, title
                    wait_until = min(
                        max(
                            wait_until, sched.at + sched.delay + CLIENT_REDIRECT_SLACK_S
                        ),
                        deadline,
                    )
                await asyncio.sleep(0.05)
            if not started and trace.document_count() > docs:
                started = True
            if not started:
                return href, title
            href, title = await self._await_document(
                d, trace, deadline, trace.last(), href, title
            )
            if not title.strip():
                title = await self._settle_title(d)

    async def _wait_landed(
        self,
        d: Driver,
        want: str,
        *,
        timeout: float,
        land: str = "path",
        before: str = "",
        trace: Any = None,
    ) -> tuple[str, str, str]:
        # load_event_timeout when href moved but the requested URL never matched.
        deadline = time.monotonic() + max(0.5, float(timeout))
        href, title = "", ""
        stable_href, stable_since = "", time.monotonic()
        landed = False
        matched_since: float | None = None
        while time.monotonic() < deadline:
            ready = ""
            try:
                href, title, ready = await self._href_title_ready(d)
            except Exception:  # noqa: BLE001
                href, title = "", ""
            now = time.monotonic()
            if href != stable_href:
                stable_href, stable_since = href, now
            if href and href_landed(href, want, land):
                # Let the document finish so a meta refresh or script redirect is
                # visible, but never longer than MATCH_COMPLETE_WAIT_S.
                if matched_since is None:
                    matched_since = time.monotonic()
                if (
                    ready == "complete"
                    or trace is None
                    or time.monotonic() - matched_since >= MATCH_COMPLETE_WAIT_S
                ):
                    landed = True
                    break
                await asyncio.sleep(0.05)
                continue
            # Chrome replaces an empty 4xx/5xx document with its own error page.
            if href.startswith("chrome-error://") and trace is not None:
                last = trace.last()
                if last is not None and (last.final_status or last.failed):
                    landed = True
                    break
            # The tab may already show the redirect target (a reload of it), so a
            # CDP chain that starts at the requested URL counts even if href == before.
            chain: list[str] = (
                trace.redirects_to(href, urls_equal) if trace and href else []
            )
            from_want = bool(chain) and urls_equal(chain[0], want)
            if (
                href
                and ready == "complete"
                and (moved_off(before, href) or from_want)
                and href.startswith(("http://", "https://"))
            ):
                # Server redirect: CDP saw the main document's 3xx chain end here.
                if chain:
                    landed = True
                    break
                # JS or meta-refresh redirect: no 3xx, but the new document finished
                # and the address stopped changing.
                if now - stable_since >= REDIRECT_STABLE_S and not urls_equal(
                    href, want
                ):
                    landed = True
                    break
            await asyncio.sleep(0.1)
        if landed:
            if not title.strip():
                title = await self._settle_title(d)
            if not href.startswith("chrome-error://"):
                href, title = await self._follow_client_redirects(
                    d, trace, deadline, href, title
                )
            return href, title, ""
        if moved_off(before, href):
            _LOG.warning(
                "[driver:%d] load timed out but href moved %s -> %s",
                self.slot_id,
                before[:80],
                href[:80],
            )
            return href, title, "load_event_timeout"
        last = trace.last() if trace is not None else None
        if last is not None and last.failed:
            return href, title, "network_failed:" + str(last.failed)
        raise DriverError(
            "LOAD_TIMEOUT",
            f"Failed to load {want}: location.href still {href or '-'}",
            status=408,
        )

    async def load(
        self,
        url: str,
        timeout: int = 30,
        land: str = "path",
        solve: bool = True,
    ) -> dict[str, Any]:
        # Query strings and fragments can carry tokens; log only the path.
        _LOG.info(
            "[driver:%d] NAVIGATE -> %s",
            self.slot_id,
            url.split("?", 1)[0].split("#", 1)[0],
        )
        d = await self._page()
        cf_result: dict[str, Any] = {"status": "skipped", "reason": "solve_off"}
        block: dict[str, Any] = {"blocked": False}
        nav_warning = ""
        redirects: list[dict[str, Any]] = []
        trace: Any = None
        try:
            try:
                href, title = await self._href_title(d)
            except Exception:  # noqa: BLE001
                href, title = "", ""
            if href and href_landed(href, url, land):
                _LOG.info(
                    "[driver:%d] NAVIGATE skip, already at %s", self.slot_id, href[:80]
                )
            else:
                trace = await self._trace_navigation(d)
                await d.goto(url)
                href, title, nav_warning = await self._wait_landed(
                    d,
                    url,
                    timeout=float(timeout),
                    land=land,
                    before=href,
                    trace=trace,
                )
            if solve:
                cf_result = await self.solve_cf_turnstile(d, timeout=min(timeout, 30))
                block = await self._detect_and_solve(d, url)
        except DriverError:
            raise
        except Exception as e:
            _LOG.error(
                "[driver:%d] NAVIGATE FAILED -> %s: %s",
                self.slot_id,
                url,
                e,
                exc_info=True,
            )
            raise DriverError("LOAD_TIMEOUT", f"Failed to load {url}: {e}") from e
        if block.get("blocked") and block.get("kind") == "press_hold":
            block = await self._wait_for_human_block(d)
        _LOG.info(
            "[driver:%d] NAVIGATED -> %s (href=%s title=%s, cf=%s, blocked=%s)",
            self.slot_id,
            url,
            href,
            title,
            cf_result.get("status"),
            block.get("blocked"),
        )
        out: dict[str, Any] = {
            "status": "loaded",
            "url": href or url,
            "title": title or "<unknown>",
            "cf": cf_result,
            "block": block,
        }
        if nav_warning.startswith("network_failed:"):
            nav_warning = ""
        if nav_warning:
            out["warning"] = nav_warning
        if trace is not None:
            hops = trace.hops()
            if len(hops) > 1:
                redirects = hops
            doc = trace.final_document(href, urls_equal)
            detail = ""
            if doc is not None and _proxy_generated(doc):
                detail = await self._page_text(d)
            # Only a challenge status (403/429/503) keeps a blocked page "loaded";
            # Cloudflare error pages (e.g. 522) are also flagged cf_interstitial.
            challenge = _is_challenge(block, cf_result) and (
                doc is None or doc.final_status in CHALLENGE_STATUSES
            )
            outcome = classify_document(doc, detail, challenge=challenge)
            out.update(outcome)
            if outcome.get("status") in (
                "http_error",
                "network_error",
            ) and href.startswith("chrome-error://"):
                # Report the document that failed, which may be a redirect target.
                final = doc.chain[-1] if doc is not None and doc.chain else url
                out["url"] = final or url
                out["error_page"] = href
        if redirects:
            out["redirects"] = redirects
        return out

    async def _page_text(self, d: Driver) -> str:
        try:
            raw = await d.evaluate(
                "document.body ? document.body.innerText.slice(0, 2000) : ''",
                timeout=5.0,
            )
        except Exception:  # noqa: BLE001
            return ""
        return str(raw or "")

    async def _page_str(self, expression: str, what: str) -> str:
        d = await self._page()
        with _driver_errors(f"Error getting {what}"):
            return await self._eval_str(d, expression)

    async def title(self) -> dict[str, Any]:
        return {
            "title": await self._page_str("document.title || ''", "title"),
        }

    async def content(self) -> dict[str, Any]:
        content = await self._page_str(
            "(() => { const b = document.body;"
            " if (b && typeof b.innerText === 'string') return b.innerText;"
            " const d = document.documentElement;"
            " return d ? (d.innerText || d.textContent || '') : ''; })()",
            "content",
        )
        return {"content": content[:200000]}

    async def html(self) -> dict[str, Any]:
        html = await self._page_str(
            "document.documentElement ? document.documentElement.outerHTML : ''",
            "HTML",
        )
        return {"html": html}

    async def current_url(self) -> dict[str, Any]:
        return {
            "url": await self._page_str("location.href", "URL"),
        }

    async def eval(self, js: str) -> dict[str, Any]:
        d = await self._page()
        try:
            # Promises are awaited, bounded so one that never settles cannot wedge the tab.
            result = await d.evaluate(js, timeout=EVAL_AWAIT_TIMEOUT_S)
        except TimeoutError:
            raise DriverError(
                "EVAL_TIMEOUT",
                f"JS promise did not settle within {EVAL_AWAIT_TIMEOUT_S:.0f}s",
                status=504,
            ) from None
        except DriverError:
            raise
        except Exception as e:
            raise DriverError("EVAL_FAILED", f"JS eval error: {e}") from e
        return {"result": result}

    async def jpeg(self, *, full_page: bool = False) -> bytes:
        d = await self._page()
        with _driver_errors("Screenshot failed"):
            return await d.screenshot(full=bool(full_page))

    async def screenshot(
        self,
        *,
        full_page: bool = False,
        boxes: list[dict[str, Any]] | None = None,
        grid: int = 0,
        max_width: int = 1600,
    ) -> dict[str, Any]:
        if full_page:
            data = await self.jpeg(full_page=True)
            return {
                "screenshot_base64": base64.b64encode(data).decode("ascii"),
                "size": len(data),
                "full_page": True,
            }
        d = await self._page()
        with _driver_errors("Screenshot failed"):
            vp = await self._eval_json(d, VIEWPORT_FN)
            vp = vp if isinstance(vp, dict) else {}
            data, meta = annotate_screenshot(
                await d.screenshot(),
                css_width=float(vp.get("width") or 0),
                css_height=float(vp.get("height") or 0),
                boxes=boxes,
                grid=grid,
                max_width=max_width,
            )
        if vp:
            meta["scroll_x"] = vp.get("scroll_x")
            meta["scroll_y"] = vp.get("scroll_y")
        return {
            "screenshot_base64": base64.b64encode(data).decode("ascii"),
            "size": len(data),
            "full_page": False,
            "meta": meta,
        }

    def chooser_status(self) -> dict[str, Any]:
        return {
            "chooser_pending": self._pending_chooser is not None,
            "intercept": self._chooser_intercept_on,
            "staged": list(self._staged_names),
        }

    def _staged(self, name: str) -> StagedFile:
        return StagedFile(
            host_path=str(
                Path(self.user_data_dir) / UPLOADS_DIRNAME / sanitize_filename(name)
            ),
            browser_path=container_path(name),
        )

    async def sync_file_chooser_intercept(
        self,
        names: list[str] | None = None,
        *,
        intercept: bool | None = None,
    ) -> dict[str, Any]:
        # An empty list turns the intercept off.
        if names is not None:
            self._staged_names = [n for n in names if n]
        if not self._staged_names:
            intercept = False
            self._pending_chooser = None
        if intercept is None:
            return self.chooser_status()
        try:
            d = await self._live()
        except DriverError:
            return self.chooser_status()
        await self._quiet(
            d.intercept_file_chooser(self._on_file_chooser if intercept else None),
            "chooser intercept",
        )
        self._chooser_intercept_on = intercept
        return self.chooser_status()

    async def _on_file_chooser(self, chooser: FileChooser) -> None:
        names = list(self._staged_names)
        _LOG.info("[driver:%d] file chooser opened staged=%s", self.slot_id, names)
        if len(names) == 1:
            try:
                await chooser.set_files([self._staged(names[0])])
                self._pending_chooser = None
                await self.sync_file_chooser_intercept(
                    self._staged_names, intercept=False
                )
                return
            except Exception as e:  # noqa: BLE001
                _LOG.warning(
                    "[driver:%d] chooser auto-attach failed: %s", self.slot_id, e
                )
        if names:
            self._pending_chooser = chooser

    async def set_input_files(
        self,
        filename: str,
        selector: str | None = None,
    ) -> dict[str, Any]:
        name = sanitize_filename(filename)
        if not self.user_data_dir:
            raise DriverError("BAD_REQUEST", "browser has no profile data dir", 503)
        try:
            ensure_staged(self.user_data_dir, name)
        except BrowserFileError as e:
            raise DriverError("NOT_FOUND", e.message, e.status) from e
        d = await self._page()
        used_selector = (selector or "").strip() or None
        files = [self._staged(name)]
        with _driver_errors("set input files"):
            if self._pending_chooser is not None:
                await self._pending_chooser.set_files(files)
                done = True
            else:
                element = (
                    f"document.querySelector({json.dumps(used_selector)})"
                    if used_selector
                    else _FILE_INPUT_PICK_JS
                )
                done = await d.set_input_files(element, files)
        if not done:
            if used_selector:
                raise DriverError(
                    "ELEMENT_NOT_FOUND",
                    f"selector did not match: {used_selector}",
                    status=404,
                )
            if name not in self._staged_names:
                self._staged_names.append(name)
            await self.sync_file_chooser_intercept(self._staged_names, intercept=True)
            return {
                "status": "awaiting_chooser",
                "filename": name,
                "message": (
                    "File is staged. Click the site's upload control and "
                    "the file will attach (no file dialog opens)."
                ),
            }
        self._pending_chooser = None
        await self.sync_file_chooser_intercept(self._staged_names, intercept=False)
        return {
            "status": "set",
            "filename": name,
            "selector": used_selector,
            "container_path": container_path(name),
        }

    async def cookies(self) -> dict[str, Any]:
        d = await self._live()
        try:
            raw = await asyncio.wait_for(d.cookies(), timeout=20.0)
        except TimeoutError as e:
            raise DriverError(
                "EVAL_FAILED", f"Cookie fetch timed out: {e}", status=504
            ) from e
        except Exception as e:
            raise DriverError("EVAL_FAILED", f"Cookie fetch error: {e}") from e
        return {"cookies": normalize_cookies(raw)}

    def _rec(self, name: str) -> bool:
        return bool(getattr(self.settings, f"record_{name}", True))

    def _cancel_capture_job(self) -> None:
        task, self._capture_task = self._capture_task, None
        if task is not None and not task.done():
            task.cancel()

    async def capture_page(self, *, reason: str = "manual") -> dict[str, Any]:
        # Never raises.
        kinds = [
            kind
            for kind, knob in (("viewport", "screenshots"), ("full", "fullpage"))
            if self._rec(knob)
        ]
        if not kinds:
            return {"ok": False, "skipped": True}
        try:
            d = await self._page()
            url = next((p.url for p in await d.pages() if p.ref == d.page), "")
            if self._skip_url(url):
                return {"ok": False, "skipped": True}
            shots: dict[str, bytes] = {}
            for kind in kinds:
                shot = await self._quiet(
                    d.screenshot(full=kind == "full"), f"{kind} screenshot"
                )
                if shot:
                    shots[kind] = shot
            self._capture_last_url = url
            if not shots:
                return {"ok": False, "error": "no screenshot"}
            row = await self._network_buffer().add_page_row(
                url=url,
                viewport_jpeg=shots.get("viewport"),
                full_jpeg=shots.get("full"),
            )
            return {"ok": True, "reason": reason, **row}
        except Exception as e:  # noqa: BLE001
            _LOG.warning(
                "[driver:%d] capture_page(%s) failed: %s", self.slot_id, reason, e
            )
            return {"ok": False, "reason": reason, "error": str(e)}

    def _schedule_capture(self, *, reason: str, delay: float = 0.0) -> None:
        self._cancel_capture_job()

        async def _run() -> None:
            await asyncio.sleep(delay)
            await self._quiet(self.capture_page(reason=reason), "page capture")

        with contextlib.suppress(RuntimeError):
            self._capture_task = asyncio.get_running_loop().create_task(_run())

    def _on_page_event(self, ev: PageEvent) -> None:
        if not self._capture_pages or not self._network_capturing():
            return
        if ev.kind == "navigated":
            self._cancel_capture_job()
        elif ev.kind == "load":
            self._schedule_capture(reason="load", delay=CAPTURE_IDLE_S)
        elif ev.kind == "spa" and not _hash_only_change(self._capture_last_url, ev.url):
            # Rescheduling on each event debounces a burst of SPA URL changes.
            self._schedule_capture(reason="spa", delay=CAPTURE_IDLE_S)

    def _network_buffer(self) -> NetworkBuffer:
        if self._network is None:
            self._network = NetworkBuffer(self.slot_id, self._flows_path)
        return self._network

    async def _tab_count(self) -> int:
        try:
            return len(await self.d.pages())
        except Exception:  # noqa: BLE001
            return 0

    async def network_start(self) -> dict[str, Any]:
        self._capture_pages = self._rec("screenshots") or self._rec("fullpage")
        self._cancel_capture_job()
        buf = self._network_buffer()
        buf.start()
        tabs = await self._tab_count()
        _LOG.info(
            "[network:%d] start captures=%s tabs=%d",
            self.slot_id,
            self._capture_pages,
            tabs,
        )
        if self._capture_pages:
            self._schedule_capture(reason="record_start")
        return {"status": "capturing", "enabled": buf.enabled, "tabs": tabs}

    async def network_stop(self) -> dict[str, Any]:
        buf = self._network_buffer()
        self._cancel_capture_job()
        if self._capture_pages:
            try:
                await asyncio.wait_for(
                    self.capture_page(reason="record_stop"),
                    STOP_CAPTURE_TIMEOUT_S,
                )
            except TimeoutError:
                _LOG.warning(
                    "[driver:%d] stop capture timed out, saving without it",
                    self.slot_id,
                )
        self._capture_pages = False
        await buf.stop()
        return {
            "status": "stopped",
            "enabled": buf.enabled,
            "tabs": await self._tab_count(),
        }

    async def network_clear(self) -> dict[str, Any]:
        buf = self._network_buffer()
        await buf.clear()
        return {"status": "cleared", "enabled": buf.enabled, "count": 0}

    def network_screenshot_bytes(
        self, request_id: str | None = None, *, kind: str = "viewport"
    ) -> bytes | None:
        buf = self._network_buffer()
        k = (kind or "").lower()
        kind = "full" if k in ("full", "fullpage", "full_page") else "viewport"
        rid = (request_id or "").strip()
        if not rid:
            shots = buf.dump_screenshots()
            rid = str(shots[-1].get("request_id") or "") if shots else ""
        return buf.get_screenshot_bytes(rid, kind=kind) if rid else None

    async def network_list(
        self,
        *,
        url_contains: str | None = None,
        text_contains: str | None = None,
        text_side: str | None = None,
        text_in: str | None = None,
        method: str | None = None,
        resource_types: list[str] | None = None,
        exclude_resource_types: list[str] | None = None,
        html_only: bool = False,
        limit: int = 50,
    ) -> dict[str, Any]:
        buf = self._network_buffer()
        await buf.ingest()

        def types(raw: list[str] | None) -> set[str] | None:
            return None if raw is None else {str(t) for t in raw if str(t).strip()}

        items = await buf.list_requests(
            url_contains=url_contains,
            text_contains=text_contains,
            text_side=text_side,
            text_in=text_in,
            method=method,
            resource_types=types(resource_types),
            exclude_resource_types=types(exclude_resource_types),
            html_only=html_only,
            limit=limit,
        )
        return {"requests": items, "capturing": buf.enabled, "count": len(items)}

    async def network_get(self, request_id: str) -> dict[str, Any]:
        buf = self._network_buffer()
        await buf.ingest()
        detail = await buf.get_request(request_id)
        if detail is None:
            raise DriverError(
                "ELEMENT_NOT_FOUND",
                f"network request not found: {request_id}",
                status=404,
            )
        return detail

    def session_recorder(
        self, *, profile: str | None = None, browser_id: int | None = None
    ) -> SessionRecorder:
        from pairtab_api.session_bundle import SessionRecorder

        if self._session_recorder is None:
            self._session_recorder = SessionRecorder(
                self,
                profile=profile,
                browser_id=browser_id if browser_id is not None else self.slot_id,
            )
        else:
            if profile is not None:
                self._session_recorder.profile = profile
            if browser_id is not None:
                self._session_recorder.browser_id = browser_id
        return self._session_recorder


_BROWSERLEAKS_READY_JS = """(() => {
  const ip = document.querySelector('#client-ipv4');
  const coords = document.querySelector('#coords-data');
  const ipOk = ip && (ip.getAttribute('data-ip') || '').trim();
  const lat = coords && (coords.getAttribute('data-lat') || '').trim();
  const lon = coords && (coords.getAttribute('data-lon') || '').trim();
  return !!(ipOk && lat && lon);
})()"""
