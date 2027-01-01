from __future__ import annotations

import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from PIL import Image

from pairtab import server as srv
from pairtab.goto_url import ELEMENTS_JS, LINKS_JS

if TYPE_CHECKING:
    # typing.Self is 3.11+: imported for the checker only, so 3.10 can run this.
    from typing import Self

RID = "a1b2c3d4"
REL = f"bot/2026-09-21T21-42-00Z_b7_{RID}"


def saved(rid: str = RID) -> dict[str, Any]:
    rel = f"bot/2026-09-21T21-42-00Z_b7_{rid}"
    return {"relative": rel, "snapshot_id": rid + "ffff", "path": "/rec/" + rel}


class Api:
    def __init__(self) -> None:
        self.routes: dict[str, Any] = {}
        self.calls: list[tuple[str, str, dict[str, Any], Any]] = []

    def on(self, key: str, reply: Any) -> Api:
        self.routes[key] = reply
        return self

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False

    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        **_kw: Any,
    ) -> httpx.Response:
        method = method.upper()
        self.calls.append((method, url, params or {}, json))
        best, reply = None, {}
        for key, value in self.routes.items():
            m, _, p = key.rpartition(" ")
            if (m and m != method) or not url.endswith(p):
                continue
            score = (len(p), bool(m))
            if best is None or score > best:
                best, reply = score, value
        if callable(reply):
            reply = reply(params or {}, json)
        if isinstance(reply, bytes):
            return httpx.Response(200, content=reply)
        status, body = reply if isinstance(reply, tuple) else (200, reply)
        return httpx.Response(status, json=body)

    def get(self, url: str, **kw: Any) -> httpx.Response:
        return self.request("GET", url, **kw)

    def post(self, url: str, **kw: Any) -> httpx.Response:
        return self.request("POST", url, **kw)

    def patch(self, url: str, **kw: Any) -> httpx.Response:
        return self.request("PATCH", url, **kw)

    def sent(self, suffix: str) -> list[tuple[str, str, dict[str, Any], Any]]:
        return [c for c in self.calls if c[1].endswith(suffix)]


@pytest.fixture
def api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Api]:
    fake = Api()
    monkeypatch.setattr(srv, "STATE_PATH", str(tmp_path / "last-profile"))
    monkeypatch.setattr(srv, "_client", lambda *a, **k: fake)
    monkeypatch.setattr(srv.time, "sleep", lambda *_a, **_k: None)
    monkeypatch.setenv("PAIRTAB_EXPORT_DIR", str(tmp_path))
    srv.SESSION.stop_heartbeat()
    monkeypatch.setattr(srv, "SESSION", srv.Session())
    srv._NOTICES.clear()
    yield fake
    srv.SESSION.stop_heartbeat()


def bind(profile: str = "bot") -> None:
    srv.SESSION.bind(profile=profile, browser_id=7, lease_id="lease-abc", ttl=600)
    srv.SESSION.stop_heartbeat()


def j(raw: Any) -> dict[str, Any]:
    return json.loads(raw)


def profiles(*rows: dict[str, Any]) -> Any:

    def reply(params: dict[str, Any], _body: Any) -> dict[str, Any]:
        label = params.get("label")
        return {"profiles": [r for r in rows if not label or r.get("label") == label]}

    return reply


def jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (120, 80), (10, 20, 30)).save(buf, format="JPEG")
    return buf.getvalue()


def test_open_claims_and_reclaims_after_410(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api.on(
        "/v1/profiles",
        profiles(
            {"name": "bot", "label": "agent"}, {"name": "alice", "label": "human"}
        ),
    )
    assert j(srv.open("alice"))["status_code"] == 403
    assert srv.SESSION.snapshot() is None

    api.on(
        "/v1/browsers",
        {"browsers": [{"id": 7, "profile": "bot", "state": "leased", "leased": True}]},
    )
    leases = iter(["lease-1", "lease-2"])
    api.on("/v1/browsers/7/claim", lambda *_: {"id": 7, "lease_id": next(leases)})
    tapes = iter([saved(RID), saved("0badf00d"), saved("f00dcafe")])
    api.on("/recording/start", lambda *_: next(tapes))
    chrome = {"epoch": "100.000:aaa", "capturing": True}
    api.on("/network/status", lambda *_: dict(chrome))
    api.on("/current-url", {"url": "https://example.com/"})
    api.on("/title", {"title": "Example"})

    out = j(srv.open("bot"))
    assert out["resumed"] is True and out["recording"] is True
    assert (out["url"], out["title"]) == ("https://example.com/", "Example")
    assert srv.SESSION.lease_id == "lease-1"
    assert srv.SESSION.recording_id == RID
    listed = j(srv.profiles())
    assert listed["open"] == "bot"
    assert [p["name"] for p in listed["profiles"]] == ["bot"]
    assert j(srv.open("bot"))["resumed"] is True
    assert len(api.sent("/claim")) == 1

    chrome.update(epoch="200.000:bbb", capturing=False)
    srv.SESSION.checked_at = 0.0
    api.on("/eval", {"result": 2})
    first = j(srv.eval("1+1"))
    assert first["result"] == "2" and first["notice"]
    assert "notice" not in j(srv.eval("1+1"))
    assert srv.SESSION.capturing is True
    assert srv.SESSION.recording_id == "0badf00d"

    replies = iter([(410, {}), (200, {"result": 3})])
    api.on("/eval", lambda *_: next(replies))
    stolen = j(srv.eval("1+2"))
    assert stolen["result"] == "3" and stolen["notice"]
    assert srv.SESSION.lease_id == "lease-2"
    assert len(api.sent("/claim")) == 2
    assert srv.SESSION.capturing is True
    assert srv.SESSION.recording_id == "f00dcafe"

    closed = j(srv.close())
    assert closed["status"] == "closed" and srv.SESSION.snapshot() is None
    assert api.sent("/v1/release")[0][3]["lease_id"] == "lease-2"

    monkeypatch.setattr(srv, "TOKEN", "s3cret")
    h = srv._headers("lease-9")
    assert (h["x-pairtab-token"], h["authorization"]) == ("s3cret", "Bearer lease-9")
    assert "authorization" not in srv._headers()


def test_page_tools_look_goto_load_request(api: Api) -> None:
    bind()
    serp = "https://www.google.com/search?q=lot"
    lot = "https://shop.example/lot"
    page = {"url": serp, "title": "lot - Google Search"}
    api.on("/current-url", lambda *_: {"url": page["url"]})
    api.on("/title", lambda *_: {"title": page["title"]})
    api.on("/content", {"content": "shop.example > lot\nA listing"})
    evals: dict[str, Any] = {
        LINKS_JS: [
            {"text": "Real  listing", "href": "https://www.google.com/url?q=" + lot},
            {"text": "Dup", "href": lot},
        ],
        ELEMENTS_JS: [
            {"tag": "textarea", "role": "textbox", "text": "q", "selector": "#q"}
        ],
        srv.LOOK_META_JS: json.dumps(
            {"text_len": 30, "content_len": 900, "resources": ["https://x/api"]}
        ),
        srv.JS_ERRORS_JS: json.dumps(["TypeError: x"]),
    }
    api.on("/eval", lambda p, _: {"result": evals.get(p.get("js", ""))})

    looked = j(srv.look())
    assert looked["page"] == "ok" and looked["url"] == serp
    assert looked["links"] == [{"n": 1, "text": "Real listing", "href": lot}]
    assert looked["elements"][0]["selector"] == "#q"
    assert looked["content_len"] == 900 and looked["resources"] == ["https://x/api"]
    assert looked["js_errors"] == ["TypeError: x"]

    def land(p: dict[str, Any], _: Any) -> dict[str, Any]:
        page.update(url=p["url"], title="Lot 12")
        return {"status": "loaded", "url": p["url"], "title": "Lot 12"}

    api.on("/load", land)
    went = j(srv.goto(n=1))
    assert (went["url"], went["title"], went["page"]) == (lot, "Lot 12", "ok")
    assert j(srv.goto(n=9))["status_code"] == 400

    api.on(
        "/load",
        {
            "status": "loaded",
            "url": "https://shop.example/gone",
            "title": "404 Not Found",
            "block": {"blocked": True, "signal": "title", "kind": "cf_interstitial"},
        },
    )
    gone = j(srv.goto("shop.example/gone"))
    assert gone["page"] == "missing" and "blocked" not in json.dumps(gone)

    api.on(
        "/load",
        (
            408,
            {
                "error_code": "LOAD_TIMEOUT",
                "message": f"Failed to load: location.href still {lot}",
            },
        ),
    )
    page.update(url=lot, title="Lot 12")
    redirected = j(srv.goto("https://www.google.com/goto?url=T"))
    assert redirected["url"] == lot and redirected["warning"]

    listings = "https://shop.example/listings"
    api.on("/load", land)
    api.on("/content", {"content": "listing shell"})
    api.on(
        "/network",
        {
            "requests": [
                {"request_id": "doc", "method": "GET", "url": listings, "status": 200},
                {
                    "request_id": "items",
                    "method": "POST",
                    "url": "https://shop.example/api/items",
                    "status": 200,
                    "resource_type": "XHR",
                    "page_url": listings,
                },
                {"request_id": "x", "url": "https://elsewhere.example/"},
            ]
        },
    )
    loaded = j(srv.load(listings))
    assert loaded["url"] == listings and loaded["status"] == 200
    assert loaded["body"] == "listing shell"
    assert [(r["n"], r["request_id"]) for r in loaded["requests"]] == [
        (1, "doc"),
        (2, "items"),
    ]
    api.on(
        "/network/items",
        {
            "request_id": "items",
            "method": "POST",
            "url": "https://shop.example/api/items",
            "status": 200,
            "response_headers": {"content-type": "application/json"},
            "response_body": '{"items": []}',
        },
    )
    detail = j(srv.request(2))
    assert detail["body"] == '{"items": []}'
    assert detail["headers"] == {"content-type": "application/json"}
    assert j(srv.request(9))["status_code"] == 400
    assert j(srv.load("  "))["status_code"] == 400


def test_recording_tools_save_search_read_export(api: Api, tmp_path: Path) -> None:
    bind()
    api.on(
        "/v1/profiles", profiles({"name": "bot", "label": "agent"}, {"name": "scout"})
    )
    api.on("/recording/start", saved())
    api.on("/session-bundle/save", saved())
    assert srv._start_recording() is True

    big = "A" * srv.RECORD_BODY_CAP + "NEEDLE" + "B" * srv.RECORD_BODY_CAP
    entries = {
        "old": {
            "request_id": "old",
            "method": "GET",
            "status": 200,
            "url": "https://shop.example/a",
            "mime_type": "application/json; charset=utf-8",
            "response_body": big,
        },
        "new": {
            "request_id": "new",
            "method": "POST",
            "status": 201,
            "url": "https://shop.example/b",
            "response_body": "no match",
            "post_data": "q=NEEDLE",
        },
    }
    api.on(
        "/v1/recordings/detail",
        {
            "network": {"count": 2, "requests": list(entries.values())},
            "screenshots": [
                {
                    "request_id": "old",
                    "url": "https://shop.example/a",
                    "wall_time": 1,
                    "has_viewport": True,
                    "has_full": True,
                },
                {"url": "https://shop.example/no-id", "has_viewport": True},
            ],
        },
    )
    api.on("/v1/recordings/network/search", {"request_ids": ["old", "new"]})
    api.on("/v1/recordings/network", lambda p, _: entries[p["request_id"]])

    out = j(srv.record_save())
    assert out["ok"] is True and out["recording_id"] == RID and out["count"] == 2
    assert srv.SESSION.capturing is True

    found = j(srv.record_search("needle"))
    assert found["recording_id"] == RID and found["count"] == 2
    assert [(h["n"], h["method"]) for h in found["hits"]] == [(1, "POST"), (2, "GET")]

    posted = j(srv.record_read(1))
    assert (posted["side"], posted["body"]) == ("request", "q=NEEDLE")
    windowed = j(srv.record_read(2))
    assert windowed["side"] == "response" and "NEEDLE" in windowed["body"]
    assert windowed["truncated"] is True
    assert windowed["content_type"] == "application/json"
    assert len(windowed["body"]) <= srv.RECORD_BODY_CAP
    assert j(srv.record_read(9))["ok"] is False

    pages = j(srv.record_pages())
    assert pages["count"] == 1
    assert pages["pages"][0]["layers"] == ["screenshot", "full"]
    api.on("/v1/recordings/screenshot", jpeg())
    assert isinstance(srv.record_page(1, layer="full"), srv.Image)
    assert j(srv.record_page(5))["ok"] is False

    har = {"log": {"version": "1.2", "entries": [{"request": {"url": "https://x"}}]}}
    api.on("/v1/recordings/har", har)
    exported = j(srv.record_export())
    assert exported["entries"] == 1
    assert json.loads(Path(exported["path"]).read_text()) == har
    assert Path(exported["path"]).parent == tmp_path

    rows = [
        {"relative": REL, "profile": "bot", "snapshot_id": RID, "created_at": 2},
        {"relative": "scout/t_b1_c0ffee00", "profile": "scout", "created_at": 3},
    ]
    api.on("/v1/recordings", {"recordings": rows})
    listed = j(srv.record_list("all"))
    assert [r["recording_id"] for r in listed["recordings"]] == [RID]
    assert j(srv.record_search("x", "c0ffee00"))["ok"] is False


def test_record_list_reads_live_count_for_running_tape(api: Api) -> None:
    bind()
    srv.SESSION.recording_id = RID
    agents = [{"name": n, "label": "agent"} for n in ("bot", "scout")]
    api.on("/v1/profiles", profiles(*agents))
    rows = [
        {"relative": REL, "profile": "bot", "created_at": 3, "request_count": 0},
        {
            "relative": "bot/t_b7_0ddba11a",
            "profile": "bot",
            "created_at": 2,
            "finished_at": 2.5,
            "request_count": 159,
        },
        {"relative": "scout/t_b1_c0ffee00", "profile": "scout", "created_at": 1},
    ]
    api.on("/v1/recordings", {"recordings": rows})
    api.on("/browsers/7/network", {"requests": [], "capturing": True, "count": 0})
    api.on("/network/status", {"capturing": True, "entries": 42})
    listed = j(srv.record_list("all"))
    counts = {r["recording_id"]: r["requests"] for r in listed["recordings"]}
    assert counts == {RID: 42, "0ddba11a": 159, "c0ffee00": None}
    # Flows are ingested (GET /network) before the buffer is counted, once.
    live = [c[1].rsplit("/", 1)[-1] for c in api.calls if "/browsers/7/" in c[1]]
    assert live == ["network", "status"]


def test_look_pages_elements_and_links_with_stable_numbers(api: Api) -> None:
    bind()
    api.on("/current-url", {"url": "https://example.com/"})
    api.on("/title", {"title": "Example"})
    api.on("/content", {"content": "hello"})
    links = [{"text": f"l{i}", "href": f"https://example.com/{i}"} for i in range(120)]
    elements = [
        {"tag": "a", "role": "link", "text": f"e{i}", "selector": f"#e{i}"}
        for i in range(230)
    ]
    evals: dict[str, Any] = {LINKS_JS: links, ELEMENTS_JS: elements}
    api.on("/eval", lambda p, _: {"result": evals.get(p.get("js", ""))})

    first = j(srv.look())
    assert len(first["elements"]) == 100 and len(first["links"]) == 50
    assert first["elements_total"] == 230 and first["links_total"] == 120
    assert first["elements_truncated"] is True and first["links_truncated"] is True
    assert first["next_element_offset"] == 100 and first["next_link_offset"] == 50
    assert first["elements"][0]["n"] == 1

    second = j(srv.look(element_offset=100, link_offset=50))
    assert [e["n"] for e in second["elements"]][:2] == [101, 102]
    assert second["element_offset"] == 100 and second["next_element_offset"] == 200
    assert [x["n"] for x in second["links"]] == list(range(51, 101))
    # n from a later page still resolves against the full list.
    assert srv.element_selector(srv.SESSION.elements, 101) == "#e100"
    assert srv.link_href(srv.SESSION.links, 51) == "https://example.com/50"

    last = j(srv.look(element_offset=200))
    assert [e["n"] for e in last["elements"]] == list(range(201, 231))
    assert "next_element_offset" not in last


def test_look_http_404_is_missing(api: Api) -> None:
    bind()
    api.on("/current-url", {"url": "https://shop.example/gone"})
    api.on("/title", {"title": "Gone fishing"})
    api.on("/content", {"content": "Nothing at this address"})
    api.on(
        "/eval",
        lambda p, _: {
            "result": (
                json.dumps({"text_len": 24, "content_len": 24, "http_status": 404})
                if p.get("js") == srv.LOOK_META_JS
                else []
            )
        },
    )
    looked = j(srv.look())
    assert looked["page"] == "missing" and looked["http_status"] == 404


def test_goto_passes_redirect_chain_through(api: Api) -> None:
    bind()
    chain = ["https://en.wikipedia.org/", "https://en.wikipedia.org/wiki/Main_Page"]
    api.on(
        "/load",
        {
            "status": "loaded",
            "url": chain[1],
            "title": "Wikipedia",
            "redirects": chain,
        },
    )
    api.on("/current-url", {"url": chain[1]})
    api.on("/title", {"title": "Wikipedia"})
    went = j(srv.goto("https://en.wikipedia.org"))
    assert went["url"] == chain[1] and went["redirects"] == chain
    assert "warning" not in went


def test_typed_text_goes_in_body_not_url(api: Api) -> None:
    bind()
    api.on("/network/status", {"epoch": "1.000:a", "capturing": True})
    api.on("/current-url", {"url": "https://shop.example/login"})
    api.on("/title", {"title": "Sign in"})
    api.on("/content", {"content": "Sign in"})
    api.on("/eval", {"result": []})
    for path in ("/type", "/fill", "/press"):
        api.on(path, {"ok": True})

    assert j(srv.type(selector="#pw", text="hunter2-typed"))["ok"] is True
    assert j(srv.fill(selector="#pw", value="hunter2-filled"))["ok"] is True
    assert j(srv.press("Enter"))["ok"] is True

    for path, field, secret in (
        ("/type", "text", "hunter2-typed"),
        ("/fill", "value", "hunter2-filled"),
        ("/press", "keys", "Enter"),
    ):
        [(method, url, params, body)] = api.sent(path)
        assert method == "POST" and secret not in url + json.dumps(params), path
        assert body[field] == secret, path

    refused = j(
        srv._api_error(
            {
                "status_code": 422,
                "detail": [{"loc": ["body"], "msg": "Field required"}],
            }
        )
    )
    assert refused["status_code"] == 422
    assert "Field required" in refused["error"]
