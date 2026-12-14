from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography import x509
from mitmproxy.test import tflow

from pairtab_api import mitm
from pairtab_api import session_bundle as sb
from pairtab_api.har import build_har
from pairtab_api.network_capture import NetworkBuffer
from pairtab_api.request_export import build_request_export, parse_cookie_header
from tests.fake_driver import FakeDriver, jpeg, slot_driver, write_flows

DOC = "https://shop.example/catalog/"
API = "https://shop.example/api/graphql?op=Feed"


def _some[T](value: T | None) -> T:
    assert value is not None
    return value


def _append(path: Path, text: str) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write(text)


def _browsing_rows() -> list[dict[str, Any]]:
    return [
        {
            "ts": 100.0,
            "ts_response": 100.1,
            "ts_end": 100.2,
            "url": DOC,
            "resource_type": "Document",
            "mime_type": "text/html",
            "http_version": "HTTP/2.0",
            "remote_ip": "10.0.0.1",
            "response_headers": {"Set-Cookie": "a=1\nsid=TOKEN99; Path=/; HttpOnly"},
            "response_body": "<html>listing-42</html>",
        },
        {
            "ts": 101.0,
            "ts_response": 101.25,
            "ts_end": 101.5,
            "method": "POST",
            "url": API,
            "resource_type": "Fetch",
            "request_headers": {
                "Content-Type": "application/json",
                "Cookie": "sid=TOKEN99; theme=dark",
            },
            "request_body": '{"operationName":"Feed"}',
            "mime_type": "application/json",
            "response_body": '{"items":[1,2]}',
        },
    ]


@pytest.mark.asyncio
async def test_mitm_flows_to_buffer_and_search(tmp_path: Path) -> None:
    flows = tmp_path / "flows.jsonl"
    flag = tmp_path / mitm.RECORDING_FLAG
    write_flows(flows, {"url": "https://shop.example/before", "ts": 1.0})
    buf = NetworkBuffer(0, flows)
    assert await buf.ingest() == 0

    buf.start()
    assert buf.enabled and flag.exists() and flows.read_bytes() == b""
    write_flows(flows, *_browsing_rows())
    _append(flows, '{"url": "https://shop.example/img.png", "ts": 102.0')
    assert await buf.ingest() == 2

    rows = await buf.list_requests()
    assert [r["url"] for r in rows] == [API, DOC]
    api_id = rows[0]["request_id"]
    api = _some(await buf.get_request(api_id))
    assert api["page_url"] == DOC
    assert api["post_data"] == '{"operationName":"Feed"}'
    assert [c["name"] for c in api["cookies_sent"]] == ["sid", "theme"]

    cookie_hits = await buf.list_requests(
        text_contains="TOKEN99", text_side="response", text_in="cookies"
    )
    assert [(h["url"], h["match_in"]) for h in cookie_hits] == [(DOC, ["set-cookie"])]
    everywhere = await buf.list_requests(text_contains="token99")
    assert {h["url"]: h["match_in"] for h in everywhere} == {
        API: ["cookie"],
        DOC: ["set-cookie"],
    }
    body_hits = await buf.list_requests(text_contains="items", text_side="response")
    assert [(h["url"], h["match_in"]) for h in body_hits] == [(API, ["response_body"])]
    assert [
        r["url"] for r in await buf.list_requests(url_contains="/api/", method="post")
    ] == [API]
    assert [r["url"] for r in await buf.list_requests(html_only=True)] == [DOC]

    _append(flows, ', "method": "GET", "resource_type": "Image"}\n')
    await buf.stop()
    assert not buf.enabled and not flag.exists() and flows.read_bytes() == b""
    assert (await buf.list_requests(limit=1))[0]["url"] == (
        "https://shop.example/img.png"
    )

    write_flows(flows, {"url": "https://shop.example/after-stop", "ts": 200.0})
    assert await buf.ingest() == 0
    assert len(await buf.list_requests()) == 3

    buf.start()
    write_flows(flows, {"url": "https://shop.example/next", "ts": 300.0})
    assert await buf.ingest() == 1
    await buf.clear()
    assert await buf.list_requests() == []


def _flows_addon(monkeypatch: pytest.MonkeyPatch, flows: Path) -> Any:
    monkeypatch.setenv("PAIRTAB_FLOWS", str(flows))
    spec = importlib.util.spec_from_file_location(
        "pairtab_flows_addon",
        Path(__file__).resolve().parents[1] / "browser-image" / "flows.py",
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_flow_addon_writes_rows_only_while_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flows = tmp_path / "flows.jsonl"
    addon = _flows_addon(monkeypatch, flows)

    def flow(dest: str | None, body: bytes, **headers: str) -> Any:
        f = tflow.tflow(resp=True)
        if dest:
            f.request.headers["sec-fetch-dest"] = dest
        for name, value in headers.items():
            f.request.headers[name] = value
        _some(f.response).content = body
        return f

    page = flow("document", "<html>héllo</html>".encode())
    page.response.headers["content-type"] = "text/html"
    page.response.headers.add("set-cookie", "a=1")
    page.response.headers.add("set-cookie", "b=2")
    addon.response(page)
    assert not flows.exists()

    (tmp_path / "recording").touch()
    addon.response(page)
    addon.response(flow("image", b"\xff\xd8\xff\x00"))
    addon.response(flow("empty", b"{}"))
    addon.response(flow("empty", b"", upgrade="websocket"))
    addon.response(flow("iframe", b""))
    addon.response(flow("script", b""))
    addon.response(flow(None, b""))
    addon.MAX_BODY_BYTES = 8
    addon.response(flow("empty", b'{"big": "x"}'))
    addon.MAX_BODY_BYTES = 32 * 1024 * 1024
    addon.error(tflow.tflow(err=True))
    (tmp_path / "recording").unlink()
    addon.response(page)

    rows = [json.loads(line) for line in flows.read_text().splitlines()]
    assert [r["resource_type"] for r in rows] == [
        "Document",
        "Image",
        "Fetch",
        "WebSocket",
        "Document",
        "Script",
        "Other",
        "Fetch",
        "Other",
    ]
    html, image, fetch = rows[0], rows[1], rows[2]
    assert (html["response_body"], html["response_body_base64"]) == (
        "<html>héllo</html>",
        False,
    )
    assert html["response_headers"]["set-cookie"] == "a=1\nb=2"
    assert html["status"] == 200 and html["remote_ip"]
    assert image["response_body_base64"] is True
    assert base64.b64decode(image["response_body"]) == b"\xff\xd8\xff\x00"
    assert fetch["response_body"] == "{}"
    big = rows[7]
    assert (big["response_body"], big["response_body_truncated"]) == ("", True)
    failed = rows[8]
    assert failed["error"] and failed["status"] is None


def test_ca_and_flow_reader(tmp_path: Path) -> None:
    ca_dir = mitm.ensure_ca(tmp_path / "ca")
    bundle = (ca_dir / mitm.CA_KEY_CERT).read_bytes()
    cert = x509.load_pem_x509_certificate((ca_dir / mitm.CA_CERT).read_bytes())
    assert cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    assert b"PRIVATE KEY" in bundle
    assert b"PRIVATE KEY" not in (ca_dir / mitm.CA_CERT).read_bytes()
    mitm.ensure_ca(ca_dir)
    assert (ca_dir / mitm.CA_KEY_CERT).read_bytes() == bundle

    path = tmp_path / "flows.jsonl"
    assert mitm.read_flows(path, 7) == ([], 7)
    path.write_text(
        '{"method": "get", "url": "https://a.example/", "resource_type": "Document"}\n'
        "not json\n"
        '{"method": "POST", "url": "https://a.example/api", "ts": 5.0,'
    )
    rows, offset = mitm.read_flows(path, 0)
    assert [r["url"] for r in rows] == ["https://a.example/"]
    assert mitm.read_flows(path, offset) == ([], offset)
    _append(path, ' "ts_end": 5.4, "error": "reset", "request_body": "q=1"}\n')
    rows, end = mitm.read_flows(path, offset)
    assert [r["url"] for r in rows] == ["https://a.example/api"]
    assert end == path.stat().st_size

    doc = _some(mitm.row_to_entry({**rows[0], "method": "get"}, 1))
    assert doc["method"] == "GET"
    failed = _some(mitm.row_to_entry(rows[0], 2))
    assert (failed["post_data"], failed["wall_time"], failed["finished_wall_time"]) == (
        "q=1",
        5.0,
        5.4,
    )
    assert failed["loading_failed"] and failed["error_text"] == "reset"
    assert failed["page_url"] is None and failed["resource_type"] == "Other"
    page = _some(
        mitm.row_to_entry({"method": "GET", "url": DOC, "resource_type": "Document"}, 3)
    )
    assert page["page_url"] == DOC
    assert mitm.row_to_entry({"url": "https://a.example/"}, 4) is None
    same = {"method": "GET", "url": DOC, "ts": 1.0}
    assert (
        _some(mitm.row_to_entry(same, 5))["request_id"]
        != _some(mitm.row_to_entry(same, 6))["request_id"]
    )


@pytest.mark.asyncio
async def test_har_export(tmp_path: Path) -> None:
    flows = tmp_path / "flows.jsonl"
    buf = NetworkBuffer(0, flows)
    buf.start()
    doc, api = _browsing_rows()
    form = {
        "ts": 102.0,
        "method": "POST",
        "url": "https://shop.example/login?next=%2Fcart&v=2",
        "resource_type": "Fetch",
        "request_headers": {
            "Content-Type": "application/x-www-form-urlencoded",
            "Cookie": "sid=TOKEN99",
        },
        "request_body": "user=ann&remember=1",
        "status": 302,
        "response_headers": {"Location": "/cart"},
    }
    image = {
        "ts": 103.0,
        "url": "https://cdn.example/logo.jpg",
        "resource_type": "Image",
        "mime_type": "image/jpeg",
        "response_body": base64.b64encode(b"\xff\xd8\xff").decode(),
        "response_body_base64": True,
    }
    gone = {
        "ts": 104.0,
        "url": "https://down.example/",
        "resource_type": "Document",
        "status": None,
        "error": "connection refused",
    }
    write_flows(flows, gone, image, form, api, doc)
    await buf.stop()

    log = build_har(await buf.dump_entries())["log"]
    entries = log["entries"]
    assert [e["request"]["url"] for e in entries] == [
        DOC,
        API,
        form["url"],
        image["url"],
        gone["url"],
    ]
    assert [p["title"] for p in log["pages"]] == [DOC, gone["url"]]
    assert [e.get("pageref") for e in entries] == [
        "page_1",
        "page_1",
        "page_1",
        "page_1",
        "page_2",
    ]
    first, xhr, login, logo, failed = entries
    assert first["request"]["httpVersion"] == "HTTP/2"
    assert first["serverIPAddress"] == "10.0.0.1"
    assert [c["name"] for c in first["response"]["cookies"]] == ["a", "sid"]
    assert first["response"]["cookies"][1]["httpOnly"] is True
    assert xhr["timings"]["wait"] == 250.0 and xhr["time"] == 500.0
    assert xhr["request"]["postData"]["text"] == '{"operationName":"Feed"}'
    assert xhr["response"]["content"]["text"] == '{"items":[1,2]}'
    assert [c["name"] for c in xhr["request"]["cookies"]] == ["sid", "theme"]
    assert login["request"]["queryString"] == [
        {"name": "next", "value": "/cart"},
        {"name": "v", "value": "2"},
    ]
    assert login["request"]["postData"]["params"] == [
        {"name": "user", "value": "ann"},
        {"name": "remember", "value": "1"},
    ]
    assert login["response"]["redirectURL"] == "/cart"
    content = logo["response"]["content"]
    assert (content["encoding"], content["size"]) == ("base64", 3)
    assert failed["response"]["status"] == 0 and failed["_error"]


@pytest.mark.asyncio
async def test_recording_roundtrip_on_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "recordings"
    monkeypatch.setenv("SESSION_RECORDINGS_ROOT", str(root))
    flows = tmp_path / "slot" / "flows.jsonl"
    fake = FakeDriver()
    fake.cookie_jar = [
        {"name": "sid", "value": "TOKEN99", "domain": "shop.example", "expires": -1}
    ]
    drv = slot_driver(fake, flows=flows)
    slot = SimpleNamespace(
        driver=drv, profile="shopper", id=1, proxy="http://p:1", recording_dir=None
    )

    await drv.network_start()
    await asyncio.sleep(0.05)
    write_flows(flows, *_browsing_rows())
    stopped = await sb.finish_visit_tape(slot)
    tape = Path(_some(stopped)["path"])
    rel = slot.recording_dir
    assert rel == _some(stopped)["relative"]

    rows = sb.list_recordings(root=root)
    assert [r["relative"] for r in rows] == [rel]
    row = rows[0]
    assert (row["profile"], row["request_count"], row["cookie_count"]) == (
        "shopper",
        4,
        1,
    )
    assert row["has_screenshot"] and row["has_full_screenshot"] and row["finished_at"]
    (tape / "summary.json").unlink()
    assert sb.list_recordings(root=root)[0]["request_count"] == 4

    summary = sb.load_recording_summary(rel, root=root)
    assert all("response_body" not in r for r in summary["network"]["requests"])
    assert summary["session"]["proxy"] == "http://p:1"
    api_id = next(
        r["request_id"] for r in summary["network"]["requests"] if r["url"] == API
    )
    assert sb.load_network_entry(rel, api_id, root=root)["page_url"] == DOC
    ids, hits = sb.matching_recording_search(
        rel, "token99", text_side="response", text_in="cookies", root=root
    )
    assert hits == {ids[0]: ["set-cookie"]}
    assert set(sb.matching_recording_search(rel, "token99", root=root)[0]) == {
        ids[0],
        api_id,
    }
    shot, media = sb.load_recording_screenshot(rel, kind="full", root=root)
    assert shot.startswith(b"\xff\xd8") and media == "image/jpeg"
    export = sb.recording_session_export(rel, root=root)
    assert export["cookies"][0]["expires"] is None
    assert export["proxies"] == {"http": "http://p:1", "https": "http://p:1"}
    for bad in ("../outside", ".", "", rel.split("/")[0], f"../{root.name}x/a"):
        with pytest.raises(ValueError):
            sb.resolve_recording_dir(bad, root=root)
    with pytest.raises(ValueError):
        sb.load_recording_screenshot(rel, request_id="../../x", root=root)

    created = json.loads((tape / "manifest.json").read_text())
    await drv.network_start()
    await asyncio.sleep(0.05)
    write_flows(flows, {"url": "https://shop.example/more", "ts": 110.0})
    pair = await asyncio.gather(
        sb.persist_visit_tape(slot), sb.persist_visit_tape(slot)
    )
    assert {_some(p)["relative"] for p in pair} == {rel}
    assert json.loads((tape / "manifest.json").read_text()) == created
    write_flows(flows, {"url": "https://shop.example/later", "ts": 111.0})
    assert _some(await sb.persist_visit_tape(slot))["relative"] == rel
    saved = json.loads((tape / "network.json").read_text())
    assert {"https://shop.example/more", "https://shop.example/later"} <= {
        r["url"] for r in saved["requests"]
    }

    sb.forget_visit_tape(slot=slot)
    await drv.network_clear()
    write_flows(flows, {"url": "https://shop.example/second", "ts": 120.0})
    second = _some(await sb.finish_visit_tape(slot))
    assert second["relative"] != rel
    assert len(sb.list_recordings(root=root, profile="shopper")) == 2
    assert sb.prune_recordings_keep(1, root=root)["removed"] == 1
    assert len(sb.list_recordings(root=root)) == 1


@pytest.mark.asyncio
async def test_network_stop_captures_screenshots_then_reads_last_flows(
    tmp_path: Path,
) -> None:
    flows = tmp_path / "flows.jsonl"
    flag = tmp_path / mitm.RECORDING_FLAG
    recording_at_shot: list[bool] = []

    class Page(FakeDriver):
        async def screenshot(self, full: bool = False) -> bytes:
            recording_at_shot.append(flag.exists())
            return jpeg(color=(0, 0, 255) if full else (255, 0, 0))

    drv = slot_driver(Page(), flows=flows)
    started = await drv.network_start()
    assert started["status"] == "capturing"
    await asyncio.sleep(0.05)
    write_flows(flows, *_browsing_rows())

    stopped = await drv.network_stop()
    assert stopped["status"] == "stopped" and not stopped["enabled"]
    assert recording_at_shot == [True] * 4
    assert not flag.exists()

    listed = await drv.network_list(limit=10)
    assert not listed["capturing"]
    urls = [r["url"] for r in listed["requests"]]
    assert urls.count("https://example.com/") == 2 and {API, DOC} <= set(urls)
    full, viewport = (
        drv.network_screenshot_bytes(kind="full"),
        drv.network_screenshot_bytes(),
    )
    assert full and viewport and full != viewport
    api = next(r for r in listed["requests"] if r["url"] == API)
    detail = await drv.network_get(api["request_id"])
    assert detail["response_body"] == '{"items":[1,2]}'


def test_request_export() -> None:
    captured = {
        "request_id": "mitm:1",
        "method": "post",
        "url": API,
        "page_url": DOC,
        "status": 200,
        "resource_type": "Fetch",
        "wall_time": 101.0,
        "headers": {
            ":authority": "shop.example",
            "Host": "shop.example",
            "Content-Length": "24",
            "Content-Type": "application/json",
            "Cookie": "csrftoken=OLD; sid=TOKEN99",
            "X-CSRFToken": "OLD",
            "X-Request-Id": "6e8d31f0-045f-4f84-b6ab-2dedf187b292",
            "X-Client-Ts": "1784054349997",
            "User-Agent": "Mozilla/5.0",
        },
        "post_data": json.dumps(
            {
                "operationName": "Feed",
                "requestId": "9b8e8984-18e9-4831-8f08-5295f141189d",
            }
        ),
    }
    jar = [
        {"name": "csrftoken", "value": "NEW", "domain": ".shop.example", "path": "/"},
        {"name": "sid", "value": "FRESH", "domain": "shop.example", "path": "/"},
        {"name": "other", "value": "no", "domain": "other.example", "path": "/"},
        {"name": "admin", "value": "no", "domain": "shop.example", "path": "/admin"},
    ]

    out = build_request_export(
        captured, proxy="http://p:1", profile="shopper", browser_id=3, cookies=jar
    )
    t = out["template"]
    assert (out["method"], out["url"], out["page_url"]) == ("POST", API, DOC)
    headers = t["request"]["headers"]
    assert set(headers) == {
        "Content-Type",
        "Cookie",
        "X-CSRFToken",
        "X-Request-Id",
        "X-Client-Ts",
        "User-Agent",
    }
    assert parse_cookie_header(headers["Cookie"]) == parse_cookie_header(
        "csrftoken=OLD; sid=TOKEN99"
    )
    cls = t["classification"]
    assert set(cls["session_bound_headers"]) == {"Cookie", "X-CSRFToken"}
    assert set(cls["ephemeral_headers"]) == {"X-Request-Id", "X-Client-Ts"}
    assert cls["ephemeral_body_paths"] == ["requestId"]
    assert t["proxies"] == {"http": "http://p:1", "https": "http://p:1"}
    assert (t["profile"], t["browser_id"], t["captured_at"]) == ("shopper", 3, 101.0)

    bare = {
        **captured,
        "page_url": None,
        "headers": {"Content-Type": "application/json", "X-CSRFToken": "OLD"},
    }
    fresh = build_request_export(bare, cookies=jar)["template"]
    sent = {
        c["name"]: c["value"]
        for c in parse_cookie_header(fresh["request"]["headers"]["Cookie"])
    }
    assert sent == {"csrftoken": "NEW", "sid": "FRESH"}
    assert fresh["request"]["headers"]["X-CSRFToken"] == "NEW"
    assert fresh["page_url"] == "https://shop.example/"
    assert fresh["proxy"] is None and fresh["proxies"] is None
