from __future__ import annotations

import atexit
import base64
import io
import json
import os
import signal
import threading
import time
from pathlib import Path
from typing import Any, cast

import httpx
from mcp.server.fastmcp import FastMCP, Image

from pairtab.agent_gate import (
    ensure_agent_profile,
    fetch_profiles,
    filter_browsers_for_mcp,
)
from pairtab.envelope import detail_envelope, envelope, index_capture
from pairtab.goto_url import (
    ELEMENTS_JS,
    FRAMES_JS,
    LINKS_JS,
    MAX_ELEMENTS,
    MAX_LINKS,
    element_selector,
    link_href,
    number_elements,
    number_links,
    page_rows,
    redirect_landed_href,
    same_path_query_mismatch,
    sanitize_url,
)
from pairtab.page_status import classify_page

BASE = (os.environ.get("PAIRTAB_URL") or "http://127.0.0.1:9100").rstrip("/")
TOKEN = (os.environ.get("PAIRTAB_TOKEN") or "").strip()
OPEN_TTL = int(os.environ.get("PAIRTAB_TTL") or 600)
# Agents sit minutes between calls.
MCP_IDLE_SECONDS = int(os.environ.get("PAIRTAB_IDLE_SECONDS") or 600)
STATE_PATH = os.environ.get("PAIRTAB_STATE") or "/tmp/pairtab-last-profile"

TEXT_CAP = 20000
EVAL_CAP = 8000
RECORD_HITS_CAP = 25
RECORD_BODY_CAP = 12000
RECORD_URL_CAP = 180
SCREENSHOT_MAX_WIDTH = 1440
CHECK_SECONDS = 3.0
IDLE_POLL_SECONDS = 5
HB_FAIL_LIMIT = 3
PAGE_LAYERS = ("screenshot", "full")
_HEX = frozenset("0123456789abcdefABCDEF")

LOOK_META_JS = r"""
(function() {
    var body = document.body;
    var textLen = body && body.innerText ? body.innerText.length : 0;
    var contentLen = body && body.textContent ? body.textContent.length : 0;
    var resources = [];
    var entries = [];
    try { entries = performance.getEntriesByType("resource") || []; } catch (e) {}
    for (var i = 0; i < entries.length && resources.length < 15; i++) {
        var e = entries[i];
        var t = e.initiatorType || "";
        if (t !== "xmlhttprequest" && t !== "fetch") continue;
        var name = e.name || "";
        if (/google-analytics|googletagmanager|gstatic|doubleclick|googleads/i.test(name)) continue;
        if (name.length > 180) name = name.slice(0, 180);
        resources.push(name);
    }
    var httpStatus = null;
    try {
        var nav = (performance.getEntriesByType("navigation") || [])[0];
        if (nav && typeof nav.responseStatus === "number" && nav.responseStatus > 0)
            httpStatus = nav.responseStatus;
    } catch (err) {}
    return JSON.stringify({text_len: textLen, content_len: contentLen, resources: resources, http_status: httpStatus});
})()
"""

SCROLL_PROBE_JS = (
    "(function(){var se=document.scrollingElement||document.documentElement;"
    "var y=window.scrollY||(se&&se.scrollTop)||0;"
    "var h=Math.max(document.body?document.body.scrollHeight:0,"
    "document.documentElement?document.documentElement.scrollHeight:0);"
    "return JSON.stringify({y:y,h:h,ih:window.innerHeight||0});})()"
)

# window.pairtabErrors survives in-page navigation, not a reload.
ERROR_COLLECTOR_JS = (
    "(function(){if(window.pairtabErrors){return;}window.pairtabErrors=[];"
    "window.addEventListener('error',function(e){window.pairtabErrors.push(String(e.message||e));"
    "if(window.pairtabErrors.length>10){window.pairtabErrors.shift();}});})()"
)
JS_ERRORS_JS = "JSON.stringify((window.pairtabErrors||[]).slice(-5))"

mcp = FastMCP("pairtab")


def _headers(lease_id: str | None = None) -> dict[str, str]:
    h = {"content-type": "application/json"}
    if TOKEN:
        h["x-pairtab-token"] = TOKEN
    if lease_id:
        h["authorization"] = f"Bearer {lease_id}"
    return h


def _client(timeout: float = 120.0) -> httpx.Client:
    return httpx.Client(base_url=BASE, timeout=timeout)


def _json(r: httpx.Response) -> Any:
    try:
        data = r.json()
    except ValueError:
        return {"status_code": r.status_code, "text": r.text}
    if r.status_code < 400:
        return data
    if isinstance(data, dict):
        return {**data, "status_code": data.get("status_code", r.status_code)}
    return {"status_code": r.status_code, "body": data}


def _http(
    method: str,
    path: str,
    *,
    lease_id: str | None = None,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout: float = 120.0,
) -> tuple[int, Any]:
    with _client(timeout=timeout) as c:
        r = c.request(
            method, path, params=params, json=json_body, headers=_headers(lease_id)
        )
        return r.status_code, _json(r)


def _failed(data: Any) -> bool:
    if not isinstance(data, dict):
        return True
    code = data.get("status_code")
    return bool(data.get("error") or data.get("error_code")) or (
        isinstance(code, int) and code >= 400
    )


# One-shot warnings (Chrome restarted, recording lost) attached to the next reply.
_NOTICES: list[str] = []


def _dumps(data: Any) -> str:
    if _NOTICES and isinstance(data, dict):
        data = {**data, "notice": " ".join(_NOTICES)}
        _NOTICES.clear()
    return json.dumps(data, ensure_ascii=False)


def _err(error: str, status_code: int = 400, hint: str = "") -> str:
    out: dict[str, Any] = {"error": error, "status_code": status_code}
    if hint:
        out["hint"] = hint
    return _dumps(out)


def _api_error(data: Any) -> str:
    d = data if isinstance(data, dict) else {}
    detail = d.get("detail")
    if isinstance(detail, (dict, list)):
        detail = json.dumps(detail, ensure_ascii=False)
    return _dumps(
        {
            "error": d.get("error")
            or d.get("message")
            or d.get("error_code")
            or (str(detail) if detail else "")
            or "request failed",
            "status_code": d.get("status_code") or 400,
        }
    )


def _net_ok(**fields: Any) -> str:
    return _dumps({"ok": True, **fields})


def _net_err(error: str, next_step: str) -> str:
    return _dumps({"ok": False, "error": error, "next": next_step})


def _read_state_profile() -> str | None:
    try:
        return Path(STATE_PATH).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def _write_state_profile(name: str) -> None:
    try:
        Path(STATE_PATH).parent.mkdir(parents=True, exist_ok=True)
        Path(STATE_PATH).write_text(name + "\n", encoding="utf-8")
    except OSError:
        pass


class Session:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.profile: str | None = None
        self.last_profile: str | None = None
        self.ttl = OPEN_TTL
        self.in_flight = 0
        self.last_used = 0.0
        self.checked_at = 0.0
        self.checking = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.clear_lease()
        self.clear_recording()

    def clear_lease(self) -> None:
        self.stop_heartbeat()
        if self.profile:
            self.remember_profile(self.profile)
        self.profile = None
        self.browser_id: int | None = None
        self.lease_id: str | None = None
        # Chrome identity from /network/status; changes on crash or recycle.
        self.epoch: str | None = None
        self.capturing = False
        self.links: list[dict[str, Any]] = []
        self.elements: list[dict[str, Any]] = []
        self.requests: list[dict[str, Any]] = []

    def clear_recording(self) -> None:
        self.recording_id: str | None = None
        self.recording_path: str | None = None
        self.hits: list[dict[str, Any]] = []
        self.search_q = ""
        self.search_id: str | None = None
        self.search_path: str | None = None

    def snapshot(self) -> tuple[int, str] | None:
        if self.browser_id is None or not self.lease_id:
            return None
        return self.browser_id, self.lease_id

    def remember_profile(self, name: str) -> None:
        self.last_profile = name
        _write_state_profile(name)

    def bind(self, *, profile: str, browser_id: int, lease_id: str, ttl: int) -> None:
        prior = self.profile
        self.clear_lease()
        if prior != profile:
            self.clear_recording()
        self.profile, self.browser_id, self.lease_id = profile, browser_id, lease_id
        self.ttl = max(ttl, 5)
        self.remember_profile(profile)
        self.last_used = time.time()
        self.start_heartbeat()

    def idle(self) -> bool:
        with self.lock:
            return (
                MCP_IDLE_SECONDS > 0
                and self.in_flight == 0
                and self.snapshot() is not None
                and self.last_used > 0
                and time.time() - self.last_used >= MCP_IDLE_SECONDS
            )

    def start_heartbeat(self) -> None:
        lease = self.lease_id
        if not lease:
            return
        interval = max(self.ttl // 3, 5)
        stop = self._stop = threading.Event()

        def loop() -> None:
            fails, last_beat = 0, time.time()
            while not stop.wait(IDLE_POLL_SECONDS):
                if self.lease_id != lease:
                    return
                if maybe_idle_release():
                    return
                if time.time() - last_beat < interval:
                    continue
                beat = tick_heartbeat(lease)
                if beat:
                    fails, last_beat = 0, time.time()
                    continue
                fails += 1
                if beat is False or fails >= HB_FAIL_LIMIT:
                    with self.lock:
                        if self.lease_id == lease:
                            self.clear_lease()
                    return

        self._thread = threading.Thread(
            target=loop, name="pairtab-heartbeat", daemon=True
        )
        self._thread.start()

    def stop_heartbeat(self) -> None:
        self._stop.set()
        t, self._thread = self._thread, None
        if t is not None and t.is_alive() and threading.current_thread() is not t:
            t.join(timeout=1.0)


SESSION = Session()


def tick_heartbeat(lease_id: str) -> bool | None:
    try:
        status, _ = _http("POST", f"/v1/leases/{lease_id}/heartbeat")
    except Exception:  # noqa: BLE001
        return None
    if status == 410:
        return False
    return None if status >= 400 else True


def remembered_profile() -> str | None:
    return SESSION.last_profile or _read_state_profile()


def _session_profile() -> str:
    return SESSION.profile or remembered_profile() or ""


def maybe_idle_release() -> bool:
    if not SESSION.idle():
        return False
    _release_now()
    return SESSION.snapshot() is None


def _release_now(*, terminate: bool = False) -> dict[str, Any] | None:
    snap = SESSION.snapshot()
    data: Any = None
    if snap is not None:
        body = {
            "browser_id": snap[0],
            "lease_id": snap[1],
            "force": False,
            "terminate": terminate,
        }
        try:
            _, data = _http("POST", "/v1/release", json_body=body)
        except httpx.HTTPError as e:
            failed: dict[str, Any] = {"error": str(e), "status_code": 500}
            data = failed
    SESSION.clear_lease()
    if isinstance(data, dict) and data.get("status_code", 0) >= 400:
        return data
    return None


def _atexit_release() -> None:
    with SESSION.lock:
        if SESSION.snapshot() is not None:
            _release_now()


atexit.register(_atexit_release)


def _open_account(name: str, ttl: int, proxy: str) -> dict[str, Any]:
    with _client() as c:
        h = _headers()
        blocked = ensure_agent_profile(c, h, name)
        if blocked is not None:
            return blocked

        def find_slot() -> dict[str, Any] | None:
            data = _json(c.get("/v1/browsers", headers=h))
            browsers = data.get("browsers") if isinstance(data, dict) else None
            return next(
                (
                    b
                    for b in browsers or []
                    if b.get("profile") == name and b.get("id") is not None
                ),
                None,
            )

        def claim(slot: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            r = c.post(
                f"/v1/browsers/{slot['id']}/claim",
                json={"ttl": ttl, "leased_by": "mcp"},
                headers=h,
            )
            return r.status_code, {**_json(r), "_resumed": r.status_code < 400}

        # Two tries: a slot can be mid-teardown or briefly busy.
        for attempt in range(2):
            if attempt:
                time.sleep(0.4)
            slot = find_slot()
            terminating = (
                slot is not None
                and str(slot.get("state") or "").lower() == "terminating"
            )
            if slot is not None and not proxy and not terminating:
                status, out = claim(slot)
                if status != 409 or attempt:
                    return out
                continue
            if terminating and not attempt:
                continue
            body: dict[str, Any] = {"profile": name, "ttl": ttl, "leased_by": "mcp"}
            if proxy:
                body["proxy"] = proxy
            r = c.post("/v1/rent", json=body, headers=h)
            if r.status_code != 409:
                return {**_json(r), "_resumed": False}
        # Rent said busy twice: claim whatever slot holds the profile now.
        slot = find_slot()
        if slot is not None:
            return claim(slot)[1]
        return {
            "status_code": 409,
            "error": f'Profile "{name}" is busy but no browser slot was found; try again.',
        }


def _bind_profile(
    name: str, ttl: int, proxy: str = "", hint: str = "retry open"
) -> tuple[str | None, bool]:
    data = _open_account(name, ttl, proxy)
    if data.get("error") or data.get("status_code", 0) >= 400:
        return _dumps(
            {
                "error": data.get("error") or data.get("message") or "open failed",
                "status_code": data.get("status_code") or 400,
                "hint": data.get("hint") or hint,
            }
        ), False
    bid = data.get("id", data.get("browser_id"))
    if bid is None or not data.get("lease_id"):
        return _err("open did not return a lease", 502, "try open again"), False
    SESSION.bind(profile=name, browser_id=int(bid), lease_id=data["lease_id"], ttl=ttl)
    return None, bool(data.get("_resumed"))


def _need_session() -> str | None:
    if SESSION.snapshot() is not None:
        return None
    name = remembered_profile()
    if not name:
        return _err("call open first", 409, "open an Agent profile before drive tools.")
    err = _bind_profile(name, SESSION.ttl)[0]
    if err is None:
        # Reclaimed after a lost lease: the old tape ended with it, as open() would.
        with SESSION.lock:
            ok = _start_recording()
        _NOTICES.append(
            "The lease was lost and reclaimed. Unsaved traffic from before it is gone; "
            + (
                "recording restarted, redo the steps you need captured."
                if ok
                else "recording could not restart: close(terminate=true), then open."
            )
        )
    return err


def _need_open() -> str | None:
    return _net_err("not_open", "open") if _need_session() else None


def _lost() -> str:
    with SESSION.lock:
        SESSION.clear_lease()
    return _err(
        "lease lost, call open", 410, "the lease expired or was stolen; open again."
    )


def _drive(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout: float = 120.0,
) -> tuple[str | None, Any]:
    with SESSION.lock:
        SESSION.in_flight += 1
        SESSION.last_used = time.time()
    try:
        for attempt in range(2):
            missing = _need_session()
            if missing:
                return (_lost() if attempt else missing), None
            _check_browser()
            snap = SESSION.snapshot()
            assert snap is not None
            browser_id, lease_id = snap
            status, data = _http(
                method,
                f"/v1/browsers/{browser_id}{path}",
                lease_id=lease_id,
                params=params,
                json_body=json_body,
                timeout=timeout,
            )
            if status != 410:
                return None, data
            with SESSION.lock:
                SESSION.clear_lease()
        return _lost(), None
    finally:
        with SESSION.lock:
            SESSION.in_flight = max(0, SESSION.in_flight - 1)
            SESSION.last_used = time.time()


def _call(method: str, path: str, **kw: Any) -> tuple[str | None, dict[str, Any]]:
    err, data = _drive(method, path, **kw)
    if err:
        return err, {}
    if _failed(data):
        return _api_error(data), {}
    return None, data


def _get(path: str, key: str) -> str:
    err, data = _drive("GET", path)
    if err:
        return ""
    return str((data.get(key) if isinstance(data, dict) else data) or "")


def _eval(js: str) -> Any:
    err, data = _drive("POST", "/eval", params={"js": js})
    if err:
        return None
    return data.get("result") if isinstance(data, dict) else data


def _eval_json(js: str) -> Any:
    result = _eval(js)
    if isinstance(result, str):
        try:
            return json.loads(result)
        except json.JSONDecodeError:
            return None
    return result


def _peek_url_title() -> tuple[str, str]:
    return _get("/current-url", "url"), _get("/title", "title")


def _page_reply(
    *,
    url: str = "",
    title: str = "",
    text: str = "",
    block: Any = None,
    cf: Any = None,
    requested: str | None = None,
    extra: dict[str, Any] | None = None,
    http_status: int | None = None,
) -> dict[str, Any]:
    verdict = classify_page(
        url=url, title=title, text=text, block=block, cf=cf, http_status=http_status
    )
    out: dict[str, Any] = {"url": url, "title": title, "page": verdict["page"]}
    if verdict.get("hint"):
        out["hint"] = verdict["hint"]
    if requested and requested != url:
        out["requested"] = requested
    out.update(extra or {})
    return out


def _shrink_jpeg(raw: bytes, max_width: int = 1024) -> bytes:
    try:
        from PIL import Image as PILImage
    except ImportError:
        return raw
    try:
        img = PILImage.open(io.BytesIO(raw))
    except OSError:
        return raw
    if img.width > max_width:
        img = img.resize(
            (max_width, int(img.height * max_width / img.width)),
            PILImage.Resampling.LANCZOS,
        )
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=60)
    return buf.getvalue()


def _agent_browsers() -> tuple[list[str], list[dict[str, Any]]]:
    with _client() as c:
        h = _headers()
        names = [
            str(p["name"]) for p in fetch_profiles(c, h, label="agent") if p.get("name")
        ]
        data = _json(c.get("/v1/browsers", headers=h))
    browsers = data.get("browsers") if isinstance(data, dict) else None
    return names, filter_browsers_for_mcp(browsers or [], set(names))


def _is_leased(b: dict[str, Any]) -> bool:
    return bool(b.get("leased")) or str(b.get("state") or "").lower() == "leased"


@mcp.tool()
def profiles() -> str:
    """Agent accounts + busy/free. ``open`` is the bound profile or null.

    If ``open`` is set, that browser is already yours: call look, do not
    open a new name. Busy Agent names are reclaimable via open(name).
    """
    names, browsers = _agent_browsers()
    busy = {
        b["profile"]: b.get("state") or "leased"
        for b in browsers
        if b.get("profile") and _is_leased(b)
    }
    out = [
        {"name": n, "status": "busy", "state": busy[n]}
        if n in busy
        else {"name": n, "status": "free"}
        for n in names
    ]
    return _dumps({"open": SESSION.profile, "profiles": out})


def _resolve_open_profile(profile: str) -> tuple[str | None, str | None]:
    name = profile.strip() or SESSION.profile or remembered_profile()
    if name:
        return name, None
    _, browsers = _agent_browsers()
    running: list[str] = list(
        dict.fromkeys(
            cast(str, b["profile"])
            for b in browsers
            if b.get("profile")
            and (_is_leased(b) or str(b.get("state") or "").lower() == "ready")
        )
    )
    if len(running) == 1:
        return running[0], None
    if not running:
        return None, _err("profile name required", 400, "pass a profile name to open.")
    return None, _err(
        "multiple Agent browsers running", 409, "open one of: " + ", ".join(running)
    )


def _open_ok(name: str, *, resumed: bool) -> str:
    url, title = _peek_url_title()
    return _dumps(
        {
            "profile": name,
            "open": name,
            "status": "open",
            "resumed": resumed,
            "url": url,
            "title": title,
            "recording": SESSION.capturing,
        }
    )


@mcp.tool()
def open(profile: str = "", proxy: str = "", ttl: int = OPEN_TTL) -> str:
    """Open or resume an Agent profile.

    Empty profile resumes the current lease, the last name, or the only
    running Agent slot. Steals a busy slot on this name. New names are
    tagged Agent. If profiles.open is set, that browser is already yours.
    """
    name, err = _resolve_open_profile(profile)
    if err:
        return err
    assert name is not None
    with SESSION.lock:
        with _client() as c:
            blocked = ensure_agent_profile(c, _headers(), name)
        if blocked is not None:
            return _dumps(blocked)
        if SESSION.profile == name and SESSION.snapshot() is not None:
            return _open_ok(name, resumed=True)
        if SESSION.snapshot() is not None:
            rel = _release_now()
            if rel and rel.get("status_code", 0) >= 500:
                return _dumps(rel)
        err, resumed = _bind_profile(name, ttl, proxy.strip(), hint="")
        if err:
            return err
        if not resumed:
            _eval(ERROR_COLLECTOR_JS)
        _start_recording()
        return _open_ok(name, resumed=resumed)


@mcp.tool()
def close(terminate: bool = False) -> str:
    """Always call when the task is done. Ends the recording.

    Default releases the lease; agent Chrome is reaped ~30s after last use.
    terminate=true kills the container now. Returns the session's recording_id
    (the same id since open; the server finalizes it on release).
    """
    with SESSION.lock:
        if SESSION.snapshot() is None:
            return _dumps({"status": "closed", "open": None, "terminate": terminate})
        rel = _release_now(terminate=terminate)
        if rel and rel.get("error"):
            return _dumps(rel)
        return _dumps(
            {
                "status": "closed",
                "open": None,
                "terminate": terminate,
                "recording_id": SESSION.recording_id,
            }
        )


def _js_errors() -> list[str]:
    result = _eval_json(JS_ERRORS_JS)
    if isinstance(result, dict):
        msg = _exception_message(result)
        return [msg] if msg else []
    return (
        [str(x) for x in result[:5] if str(x).strip()]
        if isinstance(result, list)
        else []
    )


def _exception_message(result: Any) -> str:
    if not isinstance(result, dict):
        return ""
    exc = result.get("exception")
    if isinstance(exc, dict):
        return str(exc.get("description") or "").strip()
    if result.get("exception_id") or result.get("stack_trace") is not None:
        return str(result.get("text") or "").strip()
    return ""


@mcp.tool()
def look(offset: int = 0, element_offset: int = 0, link_offset: int = 0) -> str:
    """Page state: url, title, text, page, links[], and elements[].

    text is a window of the page text (20000 chars). If truncated is true,
    call look(offset=next_offset) for the rest.

    elements[] holds up to 100 rows, ordered text inputs and search boxes
    first, then buttons, then other controls and links. links[] holds up to
    50. elements_total and links_total are the full counts;
    elements_truncated / links_truncated say whether rows were left out.
    For the rest call look(element_offset=next_element_offset) or
    look(link_offset=next_link_offset). n is the index in the full list, so
    click(n=...) and goto(n=...) work with n from any page.
    Also text_len (visible innerText) and content_len (textContent, includes
    hidden nodes). When content_len is much larger, the description is in the
    DOM but look.text cannot see it. resources[] is fetch/XHR URLs, not a capture.

    page is ok | maybe | challenge | missing. Only unjam on challenge.
    On a Google SERP, links[] is organic h3 results (/goto), not chrome.
    elements[] is main-column controls first. Prefer click(n=) over a selector.
    Indices refresh on every look.
    """
    with SESSION.lock:
        err, data = _drive("GET", "/current-url")
        if err:
            return err
        url = str((data.get("url") if isinstance(data, dict) else data) or "")
        _eval(ERROR_COLLECTOR_JS)
        title = _get("/title", "title")
        full_text = _get("/content", "content")
        SESSION.links = number_links(_eval(LINKS_JS))
        SESSION.elements = number_elements(_eval(ELEMENTS_JS))
        start = max(offset, 0)
        text = full_text[start : start + TEXT_CAP]
        links_page, links_info = page_rows(SESSION.links, link_offset, MAX_LINKS)
        elements_page, elements_info = page_rows(
            SESSION.elements, element_offset, MAX_ELEMENTS
        )
        out: dict[str, Any] = {
            "text": text,
            "links": links_page,
            "elements": elements_page,
            "links_total": links_info["total"],
            "links_truncated": links_info["truncated"],
            "elements_total": elements_info["total"],
            "elements_truncated": elements_info["truncated"],
        }
        if "offset" in links_info:
            out["link_offset"] = links_info["offset"]
        if "next_offset" in links_info:
            out["next_link_offset"] = links_info["next_offset"]
        if "offset" in elements_info:
            out["element_offset"] = elements_info["offset"]
        if "next_offset" in elements_info:
            out["next_element_offset"] = elements_info["next_offset"]
        truncated = start + len(text) < len(full_text)
        if start or truncated:
            out.update(
                text_offset=start, text_total=len(full_text), truncated=truncated
            )
            if truncated:
                out["next_offset"] = start + len(text)
        meta = _eval_json(LOOK_META_JS)
        http_status = None
        if isinstance(meta, dict) and "text_len" in meta:
            out.update(text_len=meta["text_len"], content_len=meta.get("content_len"))
            if meta.get("resources"):
                out["resources"] = meta["resources"][:15]
            raw_status = meta.get("http_status")
            if isinstance(raw_status, int) and raw_status > 0:
                http_status = raw_status
                out["http_status"] = raw_status
        errors = _js_errors()
        if errors:
            out["js_errors"] = errors
        return _dumps(
            _page_reply(
                url=url, title=title, text=text, extra=out, http_status=http_status
            )
        )


@mcp.tool()
def screenshot(full_page: bool = False, grid: int = 0) -> Any:
    """Capture the open page as an image (viewport by default) you can aim at.

    The viewport image is in CSS pixels and draws numbered boxes: elements[] n
    (blue, same n as look, and refreshes it) and iframes f1.. (magenta, usable
    as frame=src part). reply.scale is image px per CSS px (1.0 unless the
    viewport is wider than 1440 px), so click/hover/drag/mouse take
    x = image_x / scale, y = image_y / scale.
    grid=100 overlays a labelled coordinate grid every 100 CSS px.
    Use on page=challenge or maybe, or when text/elements do not explain
    what is on screen. full_page=true for the whole document, without boxes;
    it resizes the page while capturing, which the site can detect, so prefer
    record_page(n, layer="full") from a recording.
    """
    with SESSION.lock:
        frames: list[dict[str, Any]] = []
        boxes: list[dict[str, Any]] = []
        if not full_page:
            SESSION.elements = number_elements(_eval(ELEMENTS_JS))
            rows = _eval_json(FRAMES_JS)
            frames = [
                {
                    "f": i,
                    "src": f.get("src") or "",
                    "title": f.get("title") or "",
                    "box": f["box"],
                }
                for i, f in enumerate(rows if isinstance(rows, list) else [], start=1)
            ]
            marked = [
                (e["box"], str(e["n"]), "element")
                for e in SESSION.elements
                if e.get("box")
            ]
            marked += [(f["box"], f"f{f['f']}", "frame") for f in frames]
            boxes = [
                {
                    "x": b[0],
                    "y": b[1],
                    "w": b[2],
                    "h": b[3],
                    "label": label,
                    "kind": kind,
                }
                for b, label, kind in marked
            ]
        err, data = _call(
            "POST",
            "/screenshot",
            timeout=60.0,
            json_body={
                "full_page": full_page,
                "boxes": boxes,
                "grid": 0 if full_page else grid,
                "max_width": SCREENSHOT_MAX_WIDTH,
            },
        )
        if err:
            return err
        if not data.get("screenshot_base64"):
            return _err("screenshot returned no image", 502)
        raw = base64.b64decode(data["screenshot_base64"])
        if full_page:
            return Image(data=_shrink_jpeg(raw), format="jpeg")
        meta = data.get("meta") or {}
        info: dict[str, Any] = {
            k: meta[k]
            for k in (
                "scale",
                "image_width",
                "image_height",
                "css_width",
                "css_height",
                "device_pixel_ratio",
                "scroll_x",
                "scroll_y",
                "grid",
            )
            if k in meta
        }
        info["elements"] = [
            {"n": e["n"], "tag": e["tag"], "text": e["text"], "box": e.get("box")}
            for e in SESSION.elements
        ]
        info["frames"] = frames
        return [Image(data=raw, format="jpeg"), _dumps(info)]


def _goto_reply(requested: str, landed: str, title: str, **page: Any) -> str:
    if same_path_query_mismatch(requested, landed):
        # /load ignored a query change on the same path; navigate in-page.
        _eval(
            "(function(){location.href="
            + json.dumps(requested)
            + ";return 'nav-issued';})()"
        )
        forced, forced_title = "", ""
        for _ in range(8):
            time.sleep(0.4)
            forced, forced_title = _peek_url_title()
            if forced and not same_path_query_mismatch(requested, forced):
                break
        if not forced or same_path_query_mismatch(requested, forced):
            return _dumps(
                {
                    "error": "navigation did not land",
                    "status_code": 409,
                    "url": landed,
                    "requested": requested,
                    "hint": "same path, query ignored.",
                }
            )
        landed, title = forced, forced_title or title
    warning = page.pop("warning", "")
    redirects = page.pop("redirects", None)
    extra: dict[str, Any] = {}
    if warning:
        extra["warning"] = warning
    if redirects:
        extra["redirects"] = redirects
    outcome = page.pop("outcome", None)
    if outcome and outcome != "loaded":
        extra["status"] = outcome
    http_status = page.pop("http_status", None)
    if http_status is not None:
        extra["http_status"] = http_status
    error_page = page.pop("error_page", None)
    if error_page is not None:
        extra["error_page"] = error_page
    load_error = page.pop("load_error", None)
    if load_error:
        extra["error"] = load_error
    return _dumps(
        _page_reply(
            url=landed or requested,
            title=title,
            requested=requested,
            extra=extra or None,
            http_status=http_status,
            **page,
        )
    )


@mcp.tool()
def goto(url: str = "", n: int = 0, timeout: int = 30) -> str:
    """Navigate. Pass a URL or n from the last look.links.

    To open a search result, goto a links index; do not invent the path
    from a title. Returns {url, title, page}. page=missing is a bad URL,
    not a captcha. When the site redirected, redirects[] lists the chain
    from the requested URL to the final one; each hop has type request |
    http (server redirect) | js | meta (client-side redirect). JS and meta
    refreshes that fire within 5 s of landing are followed; longer ones are
    not waited on.
    http_status is the final document's real HTTP status. status is
    http_error for an origin 4xx/5xx (error.code, error.reason, and
    error.retry_after when sent) or network_error when the page could not be
    fetched (error.kind: dns_error, connection_refused, tls_error, timeout,
    connection_error, ...; error.source proxy | browser). The page content is
    still readable with look. Bot challenges keep their page=challenge.
    """
    with SESSION.lock:
        if n >= 1:
            url = link_href(SESSION.links, n) or ""
            if not url:
                return _err(
                    "unknown link index", 400, "call look first and goto a links[] n."
                )
        requested, bad = sanitize_url(url)
        if bad:
            return _dumps(bad)
        assert requested is not None
        err, data = _drive(
            "POST",
            "/load",
            params={"url": requested, "timeout": timeout, "land": "url"},
            timeout=180.0,
        )
        if err:
            return err
        # An http_error / network_error load is a result, not an API failure:
        # it carries the page and the error details.
        load_outcome = isinstance(data, dict) and data.get("status") in (
            "http_error",
            "network_error",
        )
        if _failed(data) and not load_outcome:
            # A load-event timeout after the page already redirected away is a landing.
            href = redirect_landed_href(
                str(data.get("message") or data.get("error") or ""), requested
            )
            if not href:
                return _api_error(data)
            live, live_title = _peek_url_title()
            return _goto_reply(
                requested, live or href, live_title, warning="load_event_timeout"
            )
        return _goto_reply(
            requested,
            data.get("url") or requested,
            data.get("title") or "",
            warning=data.get("warning") or "",
            redirects=data.get("redirects"),
            outcome=data.get("status"),
            http_status=data.get("http_status"),
            load_error=data.get("error"),
            error_page=data.get("error_page"),
            block=data.get("block"),
            cf=data.get("cf"),
        )


def _page_requests(rows: list[dict[str, Any]], landed: str) -> list[dict[str, Any]]:

    def norm(u: Any) -> str:
        return str(u or "").split("#", 1)[0].rstrip("/")

    landed = norm(landed)
    if not landed:
        return rows
    matched = [
        r
        for r in rows
        if norm(r.get("page_url")).startswith(landed) or norm(r.get("url")) == landed
    ]
    return matched or rows


@mcp.tool()
def load(url: str, timeout: int = 30) -> str:
    """Load a page. Returns {url, status, headers, body, requests[]}.

    Every open session is already recording.
    requests[].n is the index for request().
    """
    cleaned, bad = sanitize_url(url)
    if bad:
        return _dumps(bad)
    assert cleaned is not None
    with SESSION.lock:
        # Page captures run in the background; load does not wait.
        err, _ = _drive("POST", "/network/start")
        if err:
            return err
        nav = json.loads(goto(cleaned, timeout=timeout))
        if nav.get("error") and not nav.get("url"):
            return _dumps(nav)
        landed = nav.get("url") or cleaned
        err, data = _drive(
            "GET",
            "/network",
            params={"resource_types": "Document,XHR,Fetch", "limit": 40},
        )
        if err:
            return err
        rows = data.get("requests") if isinstance(data, dict) else None
        SESSION.requests = index_capture(_page_requests(rows or [], landed))
        status = nav.get("http_status")
        if status is None:
            status = 200 if nav.get("page") == "ok" or nav.get("warning") else None
        out = envelope(
            url=landed,
            status=status,
            body=_get("/content", "content"),
            requests=SESSION.requests,
        )
        if nav.get("redirects"):
            out["redirects"] = nav["redirects"]
        if nav.get("http_status") is not None:
            out["http_status"] = nav["http_status"]
        if nav.get("status") in ("http_error", "network_error"):
            out["load_status"] = nav["status"]
        if nav.get("error") and "error" not in out:
            out["error"] = nav["error"]
        return _dumps(out)


@mcp.tool()
def request(n: int) -> str:
    """Read requests[] index n from the last load. Same envelope as load."""
    with SESSION.lock:
        hit = next((r for r in SESSION.requests if r["n"] == n), None)
        if hit is None:
            return _err("unknown request index; call load first", 400)
        if not hit["request_id"]:
            return _err("that row has no request_id", 400)
        err, data = _drive("GET", f"/network/{hit['request_id']}")
        if err:
            return err
        if not isinstance(data, dict) or data.get("error_code"):
            return _err("request not on the tape", 404)
        return _dumps(detail_envelope(data))


@mcp.tool()
def unjam() -> str:
    """Re-run detect+solve (POST /solve-block). Only when page is challenge."""
    with SESSION.lock:
        err, data = _drive("POST", "/solve-block", timeout=180.0)
        if err:
            return err
        url, title = _peek_url_title()
        return _dumps(_page_reply(url=url, title=title, block=data, cf=data.get("cf")))


@mcp.tool()
def eval(js: str, offset: int = 0) -> str:
    """Run JS in the page. Long results page via offset.

    Returns {result, total, offset, truncated}. If truncated, call again
    with offset = offset + chunk length to get the next chunk.
    """
    with SESSION.lock:
        err, data = _drive("POST", "/eval", params={"js": js})
        if err:
            return err
        result = data.get("result") if isinstance(data, dict) else data
        if isinstance(result, (dict, list)):
            full = json.dumps(result, ensure_ascii=False)
        else:
            full = "" if result is None else str(result)
        start = max(offset, 0)
        chunk = full[start : start + EVAL_CAP]
        return _dumps(
            {
                "result": chunk,
                "total": len(full),
                "offset": start,
                "truncated": start + len(chunk) < len(full),
            }
        )


@mcp.tool()
def wait_for(text: str = "", selector: str = "", timeout: int = 15) -> str:
    """Wait until text appears in the page or a selector matches.

    Polls ~1/s. Use for lazy-loaded / virtualized content that is not in
    the first look. Returns {ok, found, waited_ms}.
    """
    want_text, want_sel = text.strip(), selector.strip()
    if not want_text and not want_sel:
        return _err("need text or selector", 400)
    js = (
        "(function(){var t="
        + json.dumps(want_text)
        + ";var s="
        + json.dumps(want_sel)
        + ";"
        "var ok=false;if(s){try{ok=!!document.querySelector(s)}catch(e){}}"
        "if(!ok&&t){ok=(document.body.innerText||'').indexOf(t)>=0}return ok?'1':'0';})()"
    )
    started = time.time()
    with SESSION.lock:
        while True:
            err, data = _drive("POST", "/eval", params={"js": js})
            if err:
                return err
            found = isinstance(data, dict) and data.get("result") == "1"
            if found or time.time() - started >= max(timeout, 1):
                break
            time.sleep(1.0)
    return _dumps(
        {"ok": True, "found": found, "waited_ms": int((time.time() - started) * 1000)}
    )


def _page_state_short() -> dict[str, Any]:
    return {
        "url": _get("/current-url", "url"),
        "title": _get("/title", "title"),
        "text_head": _get("/content", "content")[:400],
        "element_count": len(number_elements(_eval(ELEMENTS_JS))),
    }


def _act_then_peek(
    path: str,
    params: dict[str, Any] | None = None,
    keys: tuple[str, ...] = ("target", "hit", "x", "y", "scrolled"),
    *,
    body: dict[str, Any] | None = None,
) -> str:
    """POST an action. Typed text goes in body, never params (URLs get logged)."""
    with SESSION.lock:
        before = _page_state_short()
        err, data = _call("POST", path, params=params, json_body=body)
        if err:
            return err
        time.sleep(0.3)
        after = _page_state_short()
        changed = after != before
        out: dict[str, Any] = {
            "ok": True,
            "url": after["url"],
            "title": after["title"],
            "changed": changed,
        }
        out.update({k: data[k] for k in keys if data.get(k) not in (None, "", {})})
        if changed:
            out["before"] = before
        out["after"] = after
        return _dumps(out)


def _element_or_selector(n: int, selector: str) -> tuple[str | None, str]:
    if n >= 1:
        sel = element_selector(SESSION.elements, n)
        if sel:
            return None, sel
        return _err(
            "unknown element index",
            400,
            "call look first, then click/type/fill an elements[] n.",
        ), ""
    if not selector.strip():
        return _err(
            "need selector or n",
            400,
            "call look, then pass elements[] n or a CSS selector.",
        ), ""
    return None, selector.strip()


def _pointer_params(
    selector: str,
    n: int,
    text: str,
    frame: str,
    x: int,
    y: int,
) -> tuple[str | None, dict[str, Any]]:
    if x >= 0 and y >= 0:
        return None, {"x": x, "y": y}
    if n >= 1 and not frame:
        err, sel = _element_or_selector(n, "")
        return err, ({} if err else {"selector": sel})
    params = {
        k: v.strip()
        for k, v in (("frame", frame), ("selector", selector), ("text", text))
        if v.strip()
    }
    if "selector" not in params and "text" not in params:
        return _err(
            "need a target",
            400,
            "pass n from look, a CSS selector, visible text, or x and y.",
        ), {}
    return None, params


@mcp.tool()
def click(
    selector: str = "",
    n: int = 0,
    text: str = "",
    frame: str = "",
    x: int = -1,
    y: int = -1,
    double: bool = False,
    right: bool = False,
    speed: str = "normal",
) -> str:
    """Human mouse click on elements[] n, a CSS selector, visible text, or x,y.

    The mouse travels a curved path from where it last was, wheels the page
    if the target is off screen, then presses and releases. Real input, so
    it works inside cross-origin iframes: frame= is the iframe's CSS
    selector or part of its src (e.g. frame="hcaptcha", selector="#checkbox").
    x,y are CSS viewport pixels (screenshot() image px / its scale). speed is
    fast|normal|careful|human (human: fresh pace per action). Returns
    {ok, url, title, changed, target, hit};
    hit is what sat under the pointer, so check it matches what you meant.
    """
    err, params = _pointer_params(selector, n, text, frame, x, y)
    if err:
        return err
    if double:
        params["click_count"] = 2
    if right:
        params["button"] = "right"
    params["speed"] = speed
    return _act_then_peek("/click", params)


@mcp.tool()
def hover(
    selector: str = "",
    n: int = 0,
    text: str = "",
    frame: str = "",
    x: int = -1,
    y: int = -1,
) -> str:
    """Move the mouse onto a target without clicking (menus, tooltips).

    Same targets as click. Returns {ok, url, title, changed, target, hit}.
    """
    err, params = _pointer_params(selector, n, text, frame, x, y)
    if err:
        return err
    return _act_then_peek("/mouse", {**params, "action": "hover", "speed": "normal"})


@mcp.tool()
def drag(
    selector: str = "",
    n: int = 0,
    text: str = "",
    frame: str = "",
    x: int = -1,
    y: int = -1,
    to_x: int = -1,
    to_y: int = -1,
    dx: int | None = None,
    dy: int | None = None,
    to_selector: str = "",
    to_text: str = "",
    to_frame: str = "",
    speed: str = "human",
    button: str = "left",
) -> str:
    """Human drag: grab a target, hold the button, carry it, release.

    Grab: elements[] n, selector, visible text (+frame for iframes), or x,y.
    Drop: to_x,to_y (absolute), dx,dy (relative to the grab point, e.g. a
    slider: dx=260), or to_selector/to_text (+to_frame), which must already be
    on screen. Element grabs aim at the exact centre. Coordinates are CSS
    viewport px (screenshot() image px / scale). speed is
    fast|normal|careful|human (default human: fresh pace per drag; the carry
    is slower than a free move). Returns {ok, changed, from, to, held_ms,
    target, hit, hit_end}; check hit is the handle you meant.
    """
    err, params = _pointer_params(selector, n, text, frame, x, y)
    if err:
        return err
    if to_x >= 0 and to_y >= 0:
        params.update(to_x=to_x, to_y=to_y)
    elif dx is not None or dy is not None:
        params.update(dx=dx or 0, dy=dy or 0)
    elif to_selector.strip() or to_text.strip():
        params.update(
            {
                k: v.strip()
                for k, v in (
                    ("to_selector", to_selector),
                    ("to_text", to_text),
                    ("to_frame", to_frame),
                )
                if v.strip()
            }
        )
    else:
        return _err(
            "need a drop point",
            400,
            "pass to_x and to_y, dx/dy, or to_selector/to_text.",
        )
    params.update(action="drag", speed=speed, button=button)
    return _act_then_peek(
        "/mouse",
        params,
        keys=(
            "from",
            "to",
            "held_ms",
            "target",
            "destination",
            "hit",
            "hit_end",
            "scrolled",
        ),
    )


@mcp.tool()
def mouse(
    action: str, x: int = -1, y: int = -1, button: str = "left", speed: str = "human"
) -> str:
    """Low-level mouse for anything click/drag do not cover.

    action: move (needs x,y; keeps any held button) | down | up (at the
    pointer, after an optional move to x,y) | position (where the pointer is).
    A manual drag is mouse(down), mouse(move, …) as often as needed, mouse(up).
    Coordinates are CSS viewport px. Returns {ok, x, y, buttons_held, hit}.
    """
    act = action.strip().lower()
    params: dict[str, Any] = {"action": act, "button": button, "speed": speed}
    if x >= 0 and y >= 0:
        params.update(x=x, y=y)
    keys = ("x", "y", "buttons_held", "hit")
    if act != "position":
        return _act_then_peek("/mouse", params, keys=keys)
    with SESSION.lock:
        err, data = _call("POST", "/mouse", params=params)
        return err or _dumps({"ok": True, **{k: data.get(k) for k in keys}})


@mcp.tool()
def viewport() -> str:
    """Screen map in CSS px: viewport width/height, device_pixel_ratio,
    scroll_x/scroll_y, page_width/page_height, outer window, screen size,
    pinch-zoom (visual_viewport), the pointer position and held buttons.
    Pointer tools take viewport coordinates: 0 <= x < width, 0 <= y < height.
    """
    with SESSION.lock:
        err, data = _call("GET", "/viewport")
        return err or _dumps({"ok": True, **data})


@mcp.tool()
def press(keys: str, count: int = 1) -> str:
    """Press a key or combo on whatever has focus: Enter, Tab, Shift+Tab,
    Escape, Space, Backspace, ArrowDown, PageDown, Control+a, …

    count repeats it (max 50). Returns {ok, url, title, changed}.
    """
    return _act_then_peek("/press", body={"keys": keys, "count": max(1, count)})


@mcp.tool()
def type(
    selector: str = "",
    text: str = "",
    n: int = 0,
    min_delay: float = 0.2,
    max_delay: float = 0.5,
    click_first: bool = True,
    frame: str = "",
) -> str:
    """Human-paced type into an element: elements[] n or CSS selector.

    Clicks the field with the mouse first (click_first). frame= types into
    a field inside an iframe. Returns {ok, url, title, changed}.
    """
    err, sel = _element_or_selector(n, selector) if not frame else (None, selector)
    if err:
        return err
    return _act_then_peek(
        "/type",
        body={
            "selector": sel,
            "text": text,
            "min_delay": min_delay,
            "max_delay": max_delay,
            "click_first": click_first,
            "frame": frame,
        },
    )


@mcp.tool()
def fill(selector: str = "", value: str = "", n: int = 0, frame: str = "") -> str:
    """Replace a field's value: clicks it, selects all, deletes, types fast.

    elements[] n or CSS selector; frame= for a field inside an iframe.
    Returns {ok, url, title, changed}.
    """
    err, sel = _element_or_selector(n, selector) if not frame else (None, selector)
    if err:
        return err
    return _act_then_peek(
        "/fill", body={"selector": sel, "value": value, "frame": frame}
    )


@mcp.tool()
def scroll(amount: str = "page", px: int = 0) -> str:
    """Scroll with the mouse wheel: amount=down|page (one screen down),
    up (one screen up), top, bottom; or px=N (N > 0 down, N < 0 up).

    ok is true only if scroll position moved, or the page is not scrollable
    (or amount=top and it is at the top). changed matches that. A HTTP 200
    with scrollY unchanged is ok false.
    """
    kind = amount.strip().lower() or "page"
    params: dict[str, Any] = {"amount": "page" if kind == "down" else kind}
    if px:
        kind = "px"
        params = {"amount": "px", "px": px}
    with SESSION.lock:
        before = _eval_json(SCROLL_PROBE_JS)
        err, _ = _call("POST", "/scroll", params=params)
        if err:
            return err
        after = _eval_json(SCROLL_PROBE_JS)
        before = before if isinstance(before, dict) else None
        after = after if isinstance(after, dict) else None
        moved = bool(before and after and after.get("y") != before.get("y"))
        probe = after or before
        scrollable = bool(probe and (probe.get("h") or 0) > (probe.get("ih") or 0) + 80)
        at_top = bool(after and not after.get("y"))
        ok = (
            moved
            or (probe is not None and not scrollable)
            or (kind == "top" and at_top)
        )
        url, title = _peek_url_title()
        out: dict[str, Any] = {"ok": ok, "url": url, "title": title, "changed": moved}
        if after:
            out.update(scroll_y=after.get("y"), scroll_height=after.get("h"))
        if not ok:
            out["hint"] = "scroll position did not move"
        return _dumps(out)


def _is_hex8(value: str) -> bool:
    return len(value) == 8 and all(c in _HEX for c in value)


def _recording_id_token(raw: str) -> str | None:
    tail = raw.strip().replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    token = tail.rsplit("_", 1)[-1]
    return token.lower() if _is_hex8(token) else None


def _id_from_saved(saved: dict[str, Any]) -> str | None:
    snap = str(saved.get("snapshot_id") or "")[:8]
    if _is_hex8(snap):
        return snap.lower()
    return _recording_id_token(str(saved.get("relative") or saved.get("path") or ""))


def _short_url(url: str, cap: int = RECORD_URL_CAP) -> str:
    if len(url) <= cap:
        return url
    head = (cap - 1) // 2
    return url[:head] + "…" + url[-(cap - 1 - head) :]


def _adopt_saved(saved: Any) -> str | None:
    if not isinstance(saved, dict):
        return None
    rid = _id_from_saved(saved)
    path = str(saved.get("relative") or saved.get("path") or "").replace("\\", "/")
    if not (rid and path):
        return None
    SESSION.recording_id, SESSION.recording_path = rid, path
    return rid


def _browser_status() -> dict[str, Any] | None:
    snap = SESSION.snapshot()
    if snap is None:
        return None
    try:
        status, data = _http(
            "GET",
            f"/v1/browsers/{snap[0]}/network/status",
            lease_id=snap[1],
            timeout=10.0,
        )
    except httpx.HTTPError:
        return None
    return data if status < 400 and isinstance(data, dict) else None


def _live_request_count() -> int | None:
    # /network/status counts the buffer as is; GET /network pulls in new flows first.
    snap = SESSION.snapshot()
    if snap is None:
        return None
    try:
        _http(
            "GET",
            f"/v1/browsers/{snap[0]}/network",
            lease_id=snap[1],
            params={"limit": 1},
            timeout=10.0,
        )
    except httpx.HTTPError:
        return None
    entries = (_browser_status() or {}).get("entries")
    return entries if isinstance(entries, int) and entries >= 0 else None


def _start_recording() -> bool:
    if SESSION.capturing:
        return True
    err, data = _drive("POST", "/recording/start")
    if err or _failed(data) or not _adopt_saved(data):
        return False
    SESSION.capturing = True
    st = _browser_status()
    SESSION.epoch = str(st.get("epoch") or "") if st else None
    return True


def _check_browser() -> None:
    now = time.time()
    if (
        SESSION.checking
        or not SESSION.capturing
        or not SESSION.epoch
        or now - SESSION.checked_at < CHECK_SECONDS
    ):
        return
    SESSION.checking, SESSION.checked_at = True, now
    try:
        st = _browser_status()
        if st is None:
            return
        epoch = str(st.get("epoch") or "")
        if epoch and epoch != SESSION.epoch:
            reason = "Chrome was restarted under this session (crash or recycle)"
        elif not st.get("capturing"):
            reason = "Recording had stopped"
        else:
            return
        SESSION.capturing = False
        ok = _start_recording()
        _NOTICES.append(
            f"{reason}. Pages and unsaved traffic from before it are gone; "
            + (
                "recording restarted, redo the steps you need captured."
                if ok
                else "recording could not restart: close(terminate=true), then open."
            )
        )
    finally:
        SESSION.checking = False


def _checkpoint() -> str | None:
    with SESSION.lock:
        if not SESSION.capturing:
            return None
        err, data = _drive("POST", "/session-bundle/save")
        return None if err or _failed(data) else _adopt_saved(data)


def _recording_rows(profile: str = "", limit: int = 1000) -> list[dict[str, Any]]:
    with _client() as c:
        agents = {
            p["name"]
            for p in fetch_profiles(c, _headers(), label="agent")
            if p.get("name")
        }
    if profile and profile not in agents:
        return []
    params: dict[str, Any] = {"limit": limit}
    if profile:
        params["profile"] = profile
    _, data = _http("GET", "/v1/recordings", params=params)
    rows = data.get("recordings") if isinstance(data, dict) else None
    return [r for r in rows or [] if r.get("profile") in agents]


def _row_matches_id(row: dict[str, Any], rid: str) -> bool:
    name = str(row["relative"]).replace("\\", "/").rsplit("/", 1)[-1].lower()
    return (
        name.endswith("_" + rid) or str(row.get("snapshot_id") or "")[:8].lower() == rid
    )


def _lookup_recording_path(rid: str) -> str | None:
    name = _session_profile()
    for scope in ([name] if name else []) + [""]:
        hits: set[str] = {
            row["relative"].replace("\\", "/")
            for row in _recording_rows(scope)
            if row.get("relative") and _row_matches_id(row, rid)
        }
        if len(hits) == 1:
            return hits.pop()
    return None


def _resolve_recording(
    recording_id: str = "",
) -> tuple[str | None, str | None, str | None]:
    if not recording_id.strip():
        if SESSION.capturing:
            _checkpoint()
        if SESSION.recording_id and SESSION.recording_path:
            return SESSION.recording_id, SESSION.recording_path, None
        return None, None, _net_err("no_recording", "record_save")
    token = _recording_id_token(recording_id)
    if token and token == SESSION.recording_id and SESSION.recording_path:
        return token, SESSION.recording_path, None
    path = _lookup_recording_path(token) if token else None
    if not path:
        return None, None, _net_err("not_found", "record_search")
    return token, path, None


def _detail(path: str) -> dict[str, Any]:
    _, data = _http("GET", "/v1/recordings/detail", params={"path": path})
    return data if isinstance(data, dict) else {}


@mcp.tool()
def record_save() -> str:
    """Checkpoint everything recorded so far. Recording keeps going.

    Every open session is one recording with one id, from open to close.
    Returns that recording_id for record_search.
    """
    with SESSION.lock:
        missing = _need_open()
        if missing:
            return missing
        if not SESSION.capturing:
            return _net_err(
                "nothing_recorded" if _start_recording() else "not_recording",
                "record_save",
            )
        rid = _checkpoint()
        if not rid:
            return _net_err("not_saved", "record_save")
        saved_path = SESSION.recording_path
        assert saved_path is not None
        net = _detail(saved_path).get("network") or {}
        return _net_ok(
            recording_id=rid, count=net.get("count") or 0, next="record_search"
        )


@mcp.tool()
def record_search(q: str = "", recording_id: str = "") -> str:
    """Search a recording. q is the text to find. Then record_read(n).

    Without recording_id, saves the live recording first and searches that.
    """
    needle = q.strip()
    if not needle:
        return _net_err("q_required", "record_search")
    with SESSION.lock:
        if not _session_profile() and not SESSION.recording_path:
            return _net_err("not_open", "open")
        rid, path, fail = _resolve_recording(recording_id)
        if fail:
            return fail
        assert path is not None
        _, data = _http(
            "GET",
            "/v1/recordings/network/search",
            params={"path": path, "text_contains": needle},
        )
        ids = data.get("request_ids") if not _failed(data) else None
        ordered = [str(i) for i in reversed(ids or []) if str(i).strip()]
        reqs = (_detail(path).get("network") or {}).get("requests") or []
        rows = {str(e["request_id"]): e for e in reqs if e.get("request_id")}
        hits = [
            {
                "n": i,
                "request_id": r,
                "method": rows.get(r, {}).get("method") or "",
                "status": rows.get(r, {}).get("status"),
                "url": _short_url(rows.get(r, {}).get("url") or ""),
            }
            for i, r in enumerate(ordered[:RECORD_HITS_CAP], 1)
        ]
        SESSION.hits, SESSION.search_q, SESSION.search_id, SESSION.search_path = (
            hits,
            needle,
            rid,
            path,
        )
        out: dict[str, Any] = {
            "recording_id": rid,
            "count": len(ordered),
            "hits": [{k: h[k] for k in ("n", "method", "status", "url")} for h in hits],
            "next": "record_read" if ordered else "record_search",
        }
        if len(ordered) > len(hits):
            out["truncated"] = True
        return _net_ok(**out)


def _content_type(entry: dict[str, Any]) -> str:
    mime = entry.get("mime_type") or next(
        (
            v
            for k, v in (entry.get("response_headers") or {}).items()
            if k.lower() == "content-type"
        ),
        "",
    )
    return str(mime or "").split(";")[0].strip()


def _body_side(entry: dict[str, Any], side: str) -> tuple[str, str]:
    if side == "request":
        text = cast(str, entry.get("post_data") or "")
        if "\x00" in text:
            return base64.b64encode(text.encode("latin-1", "replace")).decode(
                "ascii"
            ), "base64"
        return text, "text"
    text = cast(str, entry.get("response_body") or "")
    return text, "base64" if text and entry.get("response_body_base64") else "text"


def _window_around(text: str, q: str, cap: int = RECORD_BODY_CAP) -> tuple[str, bool]:
    if len(text) <= cap:
        return text, False
    idx = text.lower().find(q.lower()) if q else -1
    if idx < 0:
        return text[:cap], True
    start = max(0, idx - max(cap - len(q), 0) // 2)
    end = min(len(text), start + cap)
    start = max(0, end - cap)
    return text[start:end], start > 0 or end < len(text)


@mcp.tool()
def record_read(n: int, side: str = "", offset: int = 0) -> str:
    """Read hit n from the last record_search.

    side=request|response picks a body (default: where q matched, else the
    response). Binary bodies come back base64 (encoding says which). Long
    bodies are windowed; pass offset to page through the rest.
    """
    with SESSION.lock:
        if not SESSION.hits:
            return _net_err("no_search", "record_search")
        hit = next((h for h in SESSION.hits if h["n"] == n), None)
        if hit is None:
            return _net_err("bad_n", "record_search")
        _, data = _http(
            "GET",
            "/v1/recordings/network",
            params={"path": SESSION.search_path, "request_id": hit["request_id"]},
        )
        if _failed(data):
            return _net_err("not_found", "record_search")
        q = SESSION.search_q
        req_text, _ = _body_side(data, "request")
        resp_text, _ = _body_side(data, "response")
        chosen = side.strip().lower()
        if chosen not in ("request", "response"):
            needle = q.lower()
            if needle and needle in resp_text.lower():
                chosen = "response"
            elif needle and needle in req_text.lower():
                chosen = "request"
            else:
                chosen = "response" if resp_text or not req_text else "request"
        body, encoding = _body_side(data, chosen)
        if offset > 0:
            window, truncated = (
                body[offset : offset + RECORD_BODY_CAP],
                offset + RECORD_BODY_CAP < len(body),
            )
        else:
            window, truncated = _window_around(body, q if encoding == "text" else "")
        status = data.get("status")
        return _net_ok(
            n=n,
            recording_id=SESSION.search_id,
            method=data.get("method") or hit["method"],
            status=status if status is not None else hit["status"],
            url=_short_url(data.get("url") or ""),
            content_type=_content_type(data),
            side=chosen,
            encoding=encoding,
            body=window,
            truncated=truncated,
            request_body_chars=len(req_text),
            response_body_chars=len(resp_text),
        )


@mcp.tool()
def record_list(profile: str = "", limit: int = 20) -> str:
    """Saved tapes, newest first. profile=all for every Agent profile.

    Empty profile is the open profile. recording_id feeds record_search.
    """
    scope = profile.strip()
    if scope.lower() == "all":
        scope = ""
    elif not scope:
        scope = _session_profile()
        if not scope:
            return _net_err("not_open", "open")
    rows = sorted(
        _recording_rows(scope, max(1, min(limit, 200))),
        key=lambda r: r.get("created_at") or 0,
        reverse=True,
    )
    out = [
        {
            "recording_id": rid,
            "profile": row.get("profile"),
            "created_at": row.get("created_at"),
            "finished_at": row.get("finished_at"),
            "requests": row.get("request_count"),
            "bytes": row.get("bytes"),
        }
        for row in rows
        if (rid := _id_from_saved(row))
    ]
    # request_count only moves at checkpoints; a running tape reads the live buffer.
    live: int | None = None
    asked = False
    for row in out:
        if row["finished_at"] or row["profile"] != (SESSION.profile or None):
            continue
        if SESSION.recording_id not in (None, row["recording_id"]):
            continue
        if not asked:
            live, asked = _live_request_count(), True
        if live is not None:
            row["requests"] = live
    return _net_ok(count=len(out), recordings=out, next="record_search")


def _recording_pages(path: str) -> list[dict[str, Any]]:
    pages: list[dict[str, Any]] = []
    for row in _detail(path).get("screenshots") or []:
        if not row.get("request_id"):
            continue
        layers = (["screenshot"] if row.get("has_viewport") else []) + (
            ["full"] if row.get("has_full") else []
        )
        if not layers:
            continue
        pages.append(
            {
                "n": len(pages) + 1,
                "url": _short_url(row.get("url") or ""),
                "at": row.get("wall_time"),
                "layers": layers,
                "_rid": str(row["request_id"]),
            }
        )
    return pages


@mcp.tool()
def record_pages(recording_id: str = "") -> str:
    """Pages captured in a recording, in visit order. Then record_page(n).

    Each page lists its layers: screenshot (viewport JPEG) and full (whole
    page).
    Without recording_id, saves the live recording first.
    """
    with SESSION.lock:
        rid, path, fail = _resolve_recording(recording_id)
        if fail:
            return fail
        assert path is not None
        public = [
            {k: v for k, v in pg.items() if k != "_rid"}
            for pg in _recording_pages(path)
        ]
        return _net_ok(
            recording_id=rid,
            count=len(public),
            pages=public,
            next="record_page" if public else "record_search",
        )


def _export_path(name: str, dest: str = "") -> Path:
    if dest.strip():
        path = Path(dest).expanduser()
    else:
        root = os.environ.get("PAIRTAB_EXPORT_DIR", "").strip()
        folder = (
            Path(root).expanduser() if root else Path.home() / "Downloads" / "pairtab"
        )
        path = folder / f"{_session_profile() or 'pairtab'}-{name}"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


@mcp.tool()
def record_page(n: int, layer: str = "screenshot", recording_id: str = "") -> Any:
    """Image of page n from record_pages: layer=screenshot (viewport) or full."""
    want = layer.strip().lower()
    if want not in PAGE_LAYERS:
        return _net_err("bad_layer", "record_pages")
    with SESSION.lock:
        _, path, fail = _resolve_recording(recording_id)
        if fail:
            return fail
        assert path is not None
        page = next((pg for pg in _recording_pages(path) if pg["n"] == n), None)
        if page is None:
            return _net_err("bad_n", "record_pages")
        if want not in page["layers"]:
            return _net_err("layer_missing", "record_pages")
        kind = "viewport" if want == "screenshot" else want
        with _client() as c:
            r = c.get(
                "/v1/recordings/screenshot",
                params={"path": path, "request_id": page["_rid"], "kind": kind},
                headers=_headers(),
            )
        if r.status_code >= 400 or not r.content:
            return _net_err("not_found", "record_pages")
        return Image(data=_shrink_jpeg(r.content), format="jpeg")


@mcp.tool()
def record_export(format: str = "har", recording_id: str = "", dest: str = "") -> str:
    """Export a recording, unredacted, as a .har file.

    Writes the whole tape (the live one is saved first) to a file you can
    open in Chrome DevTools, Charles or Proxyman, and returns the path.
    har is the only format. dest overrides the output path.
    """
    if format.strip().lower() != "har":
        return _net_err("bad_format", "record_export")
    with SESSION.lock:
        rid, path, fail = _resolve_recording(recording_id)
        if fail:
            return fail
        status, har = _http(
            "GET", "/v1/recordings/har", params={"path": path}, timeout=300.0
        )
        if status >= 400 or not isinstance(har, dict) or "log" not in har:
            return _net_err("export_failed", "record_list")
        out_path = _export_path(f"{rid}.har", dest)
        out_path.write_text(json.dumps(har, ensure_ascii=False), encoding="utf-8")
        return _net_ok(
            recording_id=rid,
            path=str(out_path),
            entries=len(har["log"].get("entries") or []),
            bytes=out_path.stat().st_size,
        )


def main() -> None:
    def stop(_signum: int, _frame: Any) -> None:
        _atexit_release()
        raise SystemExit(0)

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, stop)
    mcp.run()


if __name__ == "__main__":
    main()
