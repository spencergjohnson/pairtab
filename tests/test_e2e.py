# Opt-in via PAIRTAB_E2E=1. Rents browsers on the running stack.
#
# Main browser smoke / demo (one flow, named steps):
#   make python/test/e2e
#   ./tests/run_e2e.sh
# Needs a live stack (`./build_and_run.sh`). Each step fails with its name
# and the raw tool reply, so a break tells you where it happened.

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, NoReturn
from urllib.parse import urlparse

import httpx
import pytest

BASE_URL = os.environ.get("PAIRTAB_URL", "http://127.0.0.1:9100").rstrip("/")
PAGE = "data:text/html,<title>pairtab-e2e</title><p>hello</p>"
FIXTURE_HTML = Path(__file__).parent / "fixtures" / "smoke.html"
SMOKE_PROFILE = "e2e-smoke"
OTHER_PROFILE = "e2e-smoke-b"
REAL_SITE = "https://example.com/"

pytestmark = pytest.mark.skipif(
    os.environ.get("PAIRTAB_E2E") != "1",
    reason="set PAIRTAB_E2E=1 to run against a live stack",
)


@pytest.fixture
def client() -> Iterator[httpx.Client]:
    token = os.environ.get("PAIRTAB_API_TOKEN", "")
    headers = {"X-Pairtab-Token": token} if token else {}
    with httpx.Client(base_url=BASE_URL, timeout=120.0, headers=headers) as c:
        try:
            ready = c.get("/ready")
        except httpx.HTTPError as e:
            pytest.skip(f"no Pairtab API at {BASE_URL}: {e}")
        if ready.status_code != 200:
            pytest.skip(f"Pairtab API at {BASE_URL} is not ready: {ready.text}")
        yield c


def _rent(client: httpx.Client, **body: Any) -> tuple[dict[str, Any], dict[str, str]]:
    r = client.post("/v1/rent", json={"ttl": 300, "leased_by": "e2e", **body})
    assert r.status_code == 200, r.text
    info = r.json()
    return info, {"Authorization": f"Bearer {info['lease_id']}"}


def _release(client: httpx.Client, info: dict[str, Any]) -> None:
    client.post("/v1/release", json={"lease_id": info["lease_id"], "terminate": True})


def test_rent_load_eval_record_release(client: httpx.Client) -> None:
    info, auth = _rent(client)
    base = info["base"]
    try:
        r = client.post(f"{base}/network/start", headers=auth)
        assert r.status_code == 200, r.text

        r = client.post(
            f"{base}/load", params={"url": PAGE, "timeout": 30}, headers=auth
        )
        assert r.status_code == 200, r.text
        r = client.post(f"{base}/eval", params={"js": "document.title"}, headers=auth)
        assert r.json()["result"] == "pairtab-e2e"

        status = client.get(f"{base}/network/status", headers=auth).json()
        assert status["capturing"] is True
        r = client.post(f"{base}/network/stop", headers=auth)
        assert r.status_code == 200, r.text

        r = client.get("/v1/recordings")
        assert r.status_code == 200, r.text

        r = client.post(f"/v1/leases/{info['lease_id']}/heartbeat")
        assert r.json()["expires_at"] > time.time()
    finally:
        _release(client, info)
    assert info["id"] not in [
        b["id"] for b in client.get("/v1/browsers").json()["browsers"]
    ]


def test_every_browser_goes_through_mitm(client: httpx.Client) -> None:
    info = client.post("/v1/rent", json={"ttl": 60}).json()
    try:
        assert [h["role"] for h in info["connection_path"]["hops"]][:2] == [
            "browser",
            "mitm",
        ]
    finally:
        _release(client, info)


def test_bad_requests_are_rejected(client: httpx.Client) -> None:
    assert client.post("/v1/rent", json={"profile": "../etc"}).status_code == 400
    assert client.post("/v1/release", json={}).status_code == 400
    assert client.get("/v1/browsers/99999/title").status_code == 404


# --- one live browser demo: open, act, close, reopen, prove the page ----------

GONE_HTML = (
    "<!DOCTYPE html><html><head><title>Gone fishing</title></head><body>"
    "<h1>Nothing at this address</h1>"
    + (
        "<p>This fixture 404 has a long body and a title that never says missing. </p>"
        * 20
    )
    + "</body></html>"
)


class _FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *_args: Any) -> None:
        return

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path in ("/", "/smoke.html"):
            self._send(200, FIXTURE_HTML.read_bytes(), "text/html; charset=utf-8")
            return
        if path == "/gone":
            self._send(404, GONE_HTML.encode(), "text/html; charset=utf-8")
            return
        if path == "/forbidden":
            self._send(403, b"", "text/html; charset=utf-8")
            return
        self._send(404, b"missing", "text/plain; charset=utf-8")

    def do_HEAD(self) -> None:
        self.do_GET()


@pytest.fixture
def fixture_origin() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FixtureHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[:2]
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        thread.join(timeout=2)


def _raw(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for item in value:
            data = getattr(item, "data", None)
            if isinstance(data, (bytes, bytearray)):
                parts.append(f"<image {len(data)} bytes>")
            else:
                parts.append(repr(item)[:500])
        return "[" + ", ".join(parts) + "]"
    data = getattr(value, "data", None)
    if isinstance(data, (bytes, bytearray)):
        return f"<image {len(data)} bytes>"
    return repr(value)


def _parse(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return {"_raw": raw}
        return data if isinstance(data, dict) else {"_raw": raw, "_parsed": data}
    return {"_raw": _raw(raw)}


class Demo:
    """Named steps. The first failure prints the step and the raw tool reply."""

    def __init__(self) -> None:
        self.n = 0

    def fail(self, name: str, raw: Any, reason: str) -> NoReturn:
        pytest.fail(f"STEP {self.n:02d} {name}\nreason: {reason}\nraw: {_raw(raw)}")

    def tool(
        self, name: str, fn: Any, *args: Any, **kwargs: Any
    ) -> tuple[Any, dict[str, Any]]:
        self.n += 1
        try:
            raw = fn(*args, **kwargs)
        except Exception as e:  # noqa: BLE001
            self.fail(name, f"{type(e).__name__}: {e}", "tool raised")
        parsed = _parse(raw)
        # A 4xx/5xx document is a result: goto still returns url/page/http_status.
        if parsed.get("status") in ("http_error", "network_error"):
            return raw, parsed
        if parsed.get("error") or (
            isinstance(parsed.get("status_code"), int) and parsed["status_code"] >= 400
        ):
            self.fail(name, raw, "tool returned an error")
        return raw, parsed

    def check(self, name: str, raw: Any, ok: bool, reason: str) -> None:
        if not ok:
            self.fail(name, raw, reason)

    def eval_js(self, srv: Any, name: str, js: str) -> tuple[Any, str]:
        raw, parsed = self.tool(name, srv.eval, js)
        return raw, str(parsed.get("result") or "")


def _reset_mcp(srv: Any, state_path: Path) -> None:
    srv.SESSION.stop_heartbeat()
    srv.STATE_PATH = str(state_path)
    srv.SESSION = srv.Session()
    srv._NOTICES.clear()


def _same_page(reported: str, expected: str) -> bool:
    a, b = urlparse(reported), urlparse(expected)
    return (a.scheme, a.netloc, a.path.rstrip("/")) == (
        b.scheme,
        b.netloc,
        b.path.rstrip("/"),
    )


def test_browser_smoke_demo(
    client: httpx.Client,
    fixture_origin: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Open a session, drive the fixture like an agent, close, reopen, check identity."""
    from pairtab import server as srv

    token = os.environ.get("PAIRTAB_API_TOKEN", "")
    if token:
        monkeypatch.setattr(srv, "TOKEN", token)
    monkeypatch.setattr(srv, "BASE", BASE_URL)
    _reset_mcp(srv, tmp_path / "last-profile")

    demo = Demo()
    fixture = fixture_origin + "/smoke.html?session=e2e-smoke"
    gone = fixture_origin + "/gone"
    forbidden = fixture_origin + "/forbidden"

    try:
        raw, opened = demo.tool("open a session", srv.open, SMOKE_PROFILE)
        demo.check(
            "open a session",
            raw,
            opened.get("status") == "open" and opened.get("profile") == SMOKE_PROFILE,
            "open did not bind the smoke profile",
        )

        raw, listed = demo.tool("list profiles while open", srv.profiles)
        demo.check(
            "list profiles while open",
            raw,
            listed.get("open") == SMOKE_PROFILE,
            "profiles.open is not the session we just opened",
        )

        raw, closed = demo.tool("close the first session", srv.close)
        demo.check(
            "close the first session",
            raw,
            closed.get("status") == "closed",
            "close did not report closed",
        )

        raw, reopened = demo.tool("open the session again", srv.open, SMOKE_PROFILE)
        demo.check(
            "open the session again",
            raw,
            reopened.get("status") == "open"
            and reopened.get("profile") == SMOKE_PROFILE,
            "reopen did not bind the same profile",
        )

        raw, landed = demo.tool("go to the local fixture", srv.goto, fixture)
        demo.check(
            "go to the local fixture",
            raw,
            _same_page(str(landed.get("url") or ""), fixture)
            and "Pairtab smoke fixture" in str(landed.get("title") or ""),
            "goto landed on a different page than the fixture",
        )

        raw, looked = demo.tool("look at the fixture", srv.look)
        demo.check(
            "look at the fixture",
            raw,
            _same_page(str(looked.get("url") or ""), fixture)
            and "fixture-token:pairtab-smoke-v1" in str(looked.get("text") or ""),
            "look reported a different page than the one we opened",
        )
        demo.check(
            "look at the fixture",
            raw,
            looked.get("page") == "ok",
            f"fixture page status was {looked.get('page')!r}, expected ok",
        )

        raw, site = demo.tool("go to a real site", srv.goto, REAL_SITE)
        demo.check(
            "go to a real site",
            raw,
            "example.com" in str(site.get("url") or ""),
            "goto example.com did not land on example.com",
        )
        raw, site_look = demo.tool("read the real site", srv.look)
        demo.check(
            "read the real site",
            raw,
            "example.com" in str(site_look.get("url") or "")
            and "Example Domain" in str(site_look.get("title") or ""),
            "look after example.com did not report that page",
        )

        raw, back = demo.tool("return to the fixture", srv.goto, fixture)
        demo.check(
            "return to the fixture",
            raw,
            _same_page(str(back.get("url") or ""), fixture),
            "returning to the fixture landed elsewhere",
        )
        demo.tool("look again before acting", srv.look)

        raw, clicked = demo.tool(
            "click the Increment button", srv.click, selector="#increment"
        )
        demo.check(
            "click the Increment button",
            raw,
            clicked.get("ok") is True,
            "click did not return ok",
        )
        raw, count = demo.eval_js(
            srv,
            "read the click counter",
            "document.getElementById('count').textContent",
        )
        demo.check(
            "read the click counter",
            raw,
            count == "1",
            f"counter was {count!r}, expected 1",
        )

        raw, typed = demo.tool(
            "type into the name field",
            srv.type,
            selector="#name",
            text="Ada",
            min_delay=0.01,
            max_delay=0.02,
        )
        demo.check(
            "type into the name field",
            raw,
            typed.get("ok") is True,
            "type did not return ok",
        )
        raw, name_val = demo.eval_js(
            srv, "read the typed name", "document.getElementById('name').value"
        )
        demo.check(
            "read the typed name", raw, name_val == "Ada", f"name was {name_val!r}"
        )

        raw, filled = demo.tool(
            "fill the city field", srv.fill, selector="#city", value="Paris"
        )
        demo.check(
            "fill the city field",
            raw,
            filled.get("ok") is True,
            "fill did not return ok",
        )
        raw, city_val = demo.eval_js(
            srv, "read the filled city", "document.getElementById('city').value"
        )
        demo.check(
            "read the filled city", raw, city_val == "Paris", f"city was {city_val!r}"
        )

        demo.tool("click Open dialog", srv.click, selector="#open-dialog")
        raw, dialog_open = demo.eval_js(
            srv,
            "confirm the dialog is open",
            "document.getElementById('dialog').open ? '1' : '0'",
        )
        demo.check(
            "confirm the dialog is open", raw, dialog_open == "1", "dialog did not open"
        )

        raw, escaped = demo.tool(
            "press Escape to close the dialog", srv.press, "Escape"
        )
        demo.check(
            "press Escape to close the dialog",
            raw,
            escaped.get("ok") is True,
            "press Escape did not return ok",
        )
        raw, dialog_closed = demo.eval_js(
            srv,
            "confirm Escape closed the dialog",
            "document.getElementById('dialog').open ? '1' : '0'",
        )
        demo.check(
            "confirm Escape closed the dialog",
            raw,
            dialog_closed == "0",
            "dialog stayed open after Escape",
        )

        demo.tool("click the query field", srv.click, selector="#query")
        raw, tabbed = demo.tool("press Tab", srv.press, "Tab")
        demo.check(
            "press Tab", raw, tabbed.get("ok") is True, "press Tab did not return ok"
        )
        raw, keys = demo.eval_js(
            srv,
            "confirm Tab reached the page",
            "document.getElementById('key-log').textContent",
        )
        demo.check(
            "confirm Tab reached the page",
            raw,
            "Tab" in keys,
            f"key log after Tab was {keys!r}",
        )

        demo.tool(
            "fill the query field", srv.fill, selector="#query", value="hello-keys"
        )
        raw, entered = demo.tool("press Enter to submit", srv.press, "Enter")
        demo.check(
            "press Enter to submit",
            raw,
            entered.get("ok") is True,
            "press Enter did not return ok",
        )
        raw, submitted = demo.eval_js(
            srv,
            "read the submitted query",
            "document.getElementById('submitted').textContent",
        )
        demo.check(
            "read the submitted query",
            raw,
            submitted == "hello-keys",
            f"form submitted {submitted!r}, expected hello-keys",
        )

        raw, home = demo.tool("press Home", srv.press, "Home")
        demo.check(
            "press Home", raw, home.get("ok") is True, "press Home did not return ok"
        )

        raw, dragged = demo.tool(
            "drag the volume slider",
            srv.drag,
            selector="#slider",
            dx=180,
            dy=0,
            speed="fast",
        )
        demo.check(
            "drag the volume slider",
            raw,
            dragged.get("ok") is True,
            "drag did not return ok",
        )
        raw, volume = demo.eval_js(
            srv, "read the slider value", "document.getElementById('slider').value"
        )
        demo.check(
            "read the slider value",
            raw,
            volume.isdigit() and int(volume) > 10,
            f"slider stayed at {volume!r} after drag",
        )

        raw, scrolled = demo.tool(
            "scroll down the long page", srv.scroll, amount="bottom"
        )
        demo.check(
            "scroll down the long page",
            raw,
            scrolled.get("ok") is True and scrolled.get("changed") is True,
            "scroll to bottom did not move",
        )
        raw, at_bottom = demo.eval_js(
            srv,
            "confirm the bottom marker is reachable",
            "document.getElementById('bottom-marker').textContent",
        )
        demo.check(
            "confirm the bottom marker is reachable",
            raw,
            "bottom-marker:pairtab-smoke" in at_bottom,
            "bottom marker text missing",
        )
        demo.tool("scroll back to the top", srv.scroll, amount="top")

        raw, hovered = demo.tool(
            "hover the hover target", srv.hover, selector="#hover-target"
        )
        demo.check(
            "hover the hover target",
            raw,
            hovered.get("ok") is True,
            "hover did not return ok",
        )
        raw, hover_state = demo.eval_js(
            srv,
            "read hover state",
            "document.getElementById('hover-state').textContent",
        )
        demo.check(
            "read hover state",
            raw,
            hover_state == "hot",
            f"hover state was {hover_state!r}",
        )

        raw, picked = demo.tool(
            "select Beta in the native dropdown", srv.click, text="Beta"
        )
        demo.check(
            "select Beta in the native dropdown",
            raw,
            picked.get("ok") is True,
            "clicking the Beta option did not return ok",
        )
        raw, color = demo.eval_js(
            srv, "read the selected color", "document.getElementById('color').value"
        )
        demo.check(
            "read the selected color",
            raw,
            color == "beta",
            f"native select stayed {color!r} after clicking Beta",
        )

        shot = srv.screenshot()
        demo.n += 1
        demo.check(
            "screenshot the fixture",
            shot,
            isinstance(shot, list) and len(shot) >= 1,
            "screenshot did not return an image",
        )

        raw, missing = demo.tool("goto a known 404", srv.goto, gone)
        demo.check(
            "goto a known 404",
            raw,
            missing.get("page") == "missing",
            f"404 was reported as page={missing.get('page')!r}, expected missing",
        )
        demo.check(
            "goto a known 404",
            raw,
            missing.get("http_status") == 404,
            f"404 http_status was {missing.get('http_status')!r}",
        )
        raw, missing_look = demo.tool("look at the 404 page", srv.look)
        demo.check(
            "look at the 404 page",
            raw,
            _same_page(str(missing_look.get("url") or ""), gone),
            "look after 404 reported a different URL",
        )
        demo.check(
            "look at the 404 page",
            raw,
            missing_look.get("page") == "missing",
            f"look reported 404 as page={missing_look.get('page')!r}, expected missing",
        )

        raw, denied = demo.tool("goto an empty 403", srv.goto, forbidden)
        demo.check(
            "goto an empty 403",
            raw,
            denied.get("page") in {"missing", "challenge", "maybe"},
            f"empty 403 was reported as page={denied.get('page')!r}, expected not ok",
        )

        demo.tool("goto the fixture with a unique session URL", srv.goto, fixture)
        raw, ident_look = demo.tool(
            "verify look reports that same session page", srv.look
        )
        demo.check(
            "verify look reports that same session page",
            raw,
            _same_page(str(ident_look.get("url") or ""), fixture)
            and "fixture-token:pairtab-smoke-v1" in str(ident_look.get("text") or ""),
            "look did not report the page this session navigated to",
        )
        raw, live = demo.eval_js(
            srv, "read location.href for session identity", "location.href"
        )
        demo.check(
            "read location.href for session identity",
            raw,
            _same_page(live, fixture),
            f"browser location {live!r} is not the fixture this session opened",
        )

        demo.tool("close the smoke session", srv.close, terminate=True)

        raw, other = demo.tool("open a second profile", srv.open, OTHER_PROFILE)
        demo.check(
            "open a second profile",
            raw,
            other.get("profile") == OTHER_PROFILE,
            "second open bound the wrong profile",
        )
        demo.tool("second profile visits the real site", srv.goto, REAL_SITE)
        raw, other_look = demo.tool(
            "second profile look stays on its own page", srv.look
        )
        demo.check(
            "second profile look stays on its own page",
            raw,
            "example.com" in str(other_look.get("url") or ""),
            "second session look reported a page it did not open",
        )
        raw, profiles = demo.tool(
            "profiles.open matches the second session", srv.profiles
        )
        demo.check(
            "profiles.open matches the second session",
            raw,
            profiles.get("open") == OTHER_PROFILE,
            f"profiles.open was {profiles.get('open')!r}",
        )
        demo.tool("close the second session", srv.close, terminate=True)
    finally:
        with contextlib.suppress(Exception):
            srv.close(terminate=True)
        _reset_mcp(srv, tmp_path / "last-profile")
