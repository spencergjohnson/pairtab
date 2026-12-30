from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from pairtab_api.driver import DriverError
from pairtab_api.landing import urls_equal
from pairtab_api.navtrace import NavTrace, classify_document
from tests.fake_driver import FakeDriver, slot_driver

MAIN = "FRAME1"


def sent(
    trace: NavTrace,
    url: str,
    *,
    rid: str = "R1",
    redirect: dict[str, Any] | None = None,
    kind: str = "Document",
    frame: str = MAIN,
) -> None:
    params: dict[str, Any] = {
        "requestId": rid,
        "type": kind,
        "frameId": frame,
        "request": {"url": url},
    }
    if redirect is not None:
        params["redirectResponse"] = redirect
    trace.on_request(params)


def received(trace: NavTrace, status: int, *, rid: str = "R1") -> None:
    trace.on_response(
        {"requestId": rid, "type": "Document", "response": {"status": status}}
    )


def test_redirect_chain_follows_location_hops() -> None:
    t = NavTrace()
    t.main_frame = MAIN
    sent(t, "http://wikipedia.org/")
    received(t, 301)
    sent(t, "https://wikipedia.org/", redirect={"status": 301})
    received(t, 301)
    sent(t, "https://www.wikipedia.org/", redirect={"status": 301})
    # Final response not in yet: not a finished redirect.
    assert t.redirects_to("https://www.wikipedia.org/", urls_equal) == []
    received(t, 200)
    assert t.redirects_to("https://www.wikipedia.org/", urls_equal) == [
        "http://wikipedia.org/",
        "https://wikipedia.org/",
        "https://www.wikipedia.org/",
    ]
    assert t.redirects_to("https://www.wikipedia.org/#top", urls_equal) != []
    assert t.redirects_to("https://example.com/", urls_equal) == []


def test_plain_load_subframes_and_failures_give_no_chain() -> None:
    t = NavTrace()
    t.main_frame = MAIN
    sent(t, "https://example.com/")
    received(t, 200)
    assert t.redirects_to("https://example.com/", urls_equal) == []
    assert t.final_document("https://example.com/", urls_equal) is not None

    sent(t, "https://example.com/frame", rid="F", frame="CHILD")
    sent(t, "https://example.com/app.js", rid="S", kind="Script")
    received(t, 200, rid="F")
    assert t.redirects_to("https://example.com/frame", urls_equal) == []

    t.reset()
    sent(t, "http://bad.example/")
    sent(t, "https://bad.example/", redirect={"status": 302})
    t.on_failed({"requestId": "R1", "type": "Document", "errorText": "net::ERR_FAILED"})
    received(t, 200)
    assert t.redirects_to("https://bad.example/", urls_equal) == []


def test_client_redirect_after_loaded_document_is_a_hop() -> None:
    t = NavTrace()
    t.main_frame = MAIN
    sent(t, "https://a.example/")
    received(t, 200)
    sent(t, "https://a.example/next", rid="R2")
    received(t, 301, rid="R2")
    sent(t, "https://a.example/final", rid="R2", redirect={"status": 301})
    received(t, 200, rid="R2")
    assert t.redirects_to("https://a.example/final", urls_equal) == [
        "https://a.example/",
        "https://a.example/next",
        "https://a.example/final",
    ]


class TraceDriver(FakeDriver):
    """FakeDriver plus a scripted page and an optional CDP-like nav trace."""

    def __init__(self, pages: list[tuple[str, ...]], trace: NavTrace | None) -> None:
        super().__init__()
        self.timeline = pages
        self.trace = trace
        self.started = time.monotonic()
        self.gotos: list[str] = []

    def _now(self) -> tuple[str, str, str]:
        if not self.gotos:
            return self.timeline[0][1], self.timeline[0][2], self.timeline[0][3]
        elapsed = time.monotonic() - self.started
        chosen = self.timeline[0]
        for entry in self.timeline:
            if elapsed >= float(entry[0]):
                chosen = entry
        return chosen[1], chosen[2], chosen[3]

    async def goto(self, url: str) -> None:
        self.gotos.append(url)
        self.started = time.monotonic()

    async def trace_navigation(self) -> bool:
        return self.trace is not None

    def navigation_trace(self) -> NavTrace | None:
        return self.trace

    def model(self, js: str) -> Any:
        href, ready, title = self._now()
        if "readyState" in js:
            return f"{href}\n{ready}\n{title}"
        if "location.href" in js and "document.title" in js:
            return f"{href}\n{title}"
        return super().model(js)


def wiki_trace() -> NavTrace:
    t = NavTrace()
    t.main_frame = MAIN
    sent(t, "https://en.wikipedia.org/")
    received(t, 301)
    sent(t, "https://en.wikipedia.org/wiki/Main_Page", redirect={"status": 301})
    received(t, 200)
    return t


@pytest.mark.asyncio
async def test_load_returns_server_redirect_chain_promptly() -> None:
    fake = TraceDriver(
        [
            ("0", "https://example.com/", "complete", "Example Domain"),
            ("0.05", "https://en.wikipedia.org/wiki/Main_Page", "complete", "Wiki"),
        ],
        wiki_trace(),
    )
    drv = slot_driver(fake)
    t0 = time.monotonic()
    out = await drv.load("https://en.wikipedia.org", timeout=5, land="url", solve=False)
    assert time.monotonic() - t0 < 3
    assert out["url"] == "https://en.wikipedia.org/wiki/Main_Page"
    assert "warning" not in out
    assert out["redirects"] == [
        {"url": "https://en.wikipedia.org/", "type": "request"},
        {
            "url": "https://en.wikipedia.org/wiki/Main_Page",
            "type": "http",
            "status": 301,
        },
    ]
    assert out["http_status"] == 200 and out["status"] == "loaded"


@pytest.mark.asyncio
async def test_load_js_redirect_fallback_waits_for_stable_href() -> None:
    fake = TraceDriver(
        [
            ("0", "https://example.com/", "complete", "Example Domain"),
            ("0.05", "https://app.example/home", "interactive", "home"),
            ("0.3", "https://app.example/home", "complete", "home"),
        ],
        None,
    )
    drv = slot_driver(fake)
    t0 = time.monotonic()
    out = await drv.load(
        "https://app.example/start", timeout=5, land="url", solve=False
    )
    elapsed = time.monotonic() - t0
    assert 0.5 <= elapsed < 3
    assert out["url"] == "https://app.example/home"
    assert "warning" not in out
    # Without CDP tracing there is no chain to report.
    assert "redirects" not in out


@pytest.mark.asyncio
async def test_load_that_never_moves_still_times_out() -> None:
    fake = TraceDriver(
        [("0", "https://example.com/", "complete", "Example Domain")],
        NavTrace(),
    )
    drv = slot_driver(fake)
    try:
        await drv.load("https://slow.example/", timeout=1, land="url", solve=False)
    except DriverError as e:
        assert e.code == "LOAD_TIMEOUT"
    else:
        raise AssertionError("expected LOAD_TIMEOUT")
    await asyncio.sleep(0)


def responded(
    trace: NavTrace,
    status: int,
    *,
    rid: str = "R1",
    headers: dict[str, str] | None = None,
    status_text: str = "",
) -> None:
    trace.on_response(
        {
            "requestId": rid,
            "type": "Document",
            "response": {
                "status": status,
                "statusText": status_text,
                "headers": headers or {},
            },
        }
    )


def test_origin_http_errors_report_code_reason_and_retry_after() -> None:
    for code, reason in (
        (403, "Forbidden"),
        (404, "Not Found"),
        (410, "Gone"),
        (500, "Internal Server Error"),
        (502, "Bad Gateway"),
        (503, "Service Unavailable"),
        (504, "Gateway Timeout"),
    ):
        t = NavTrace()
        sent(t, "https://origin.example/x")
        responded(t, code)
        out = classify_document(t.last())
        assert out["status"] == "http_error" and out["http_status"] == code
        assert out["error"]["code"] == code and out["error"]["source"] == "origin"
        assert out["error"]["reason"] == reason

    t = NavTrace()
    sent(t, "https://origin.example/limited")
    responded(t, 429, headers={"Retry-After": "120"}, status_text="Too Many Requests")
    out = classify_document(t.last())
    assert out["status"] == "http_error"
    assert out["error"]["retry_after"] == "120"
    assert out["error"]["reason"] == "Too Many Requests"


def test_empty_error_document_keeps_status_despite_chrome_failure() -> None:
    t = NavTrace()
    sent(t, "https://httpbin.org/status/404")
    responded(t, 404)
    t.on_failed(
        {
            "requestId": "R1",
            "type": "Document",
            "errorText": "net::ERR_HTTP_RESPONSE_CODE_FAILURE",
        }
    )
    out = classify_document(t.last())
    assert out["status"] == "http_error" and out["http_status"] == 404


def test_proxy_generated_502_is_a_network_error_not_origin_502() -> None:
    cases = (
        ("connection closed", "connection_error"),
        ("Certificate verify failed: certificate has expired", "tls_error"),
        ("Certificate verify failed: self-signed certificate", "tls_error"),
        (
            "Cannot connect to upstream: [Errno 111] Connection refused",
            "connection_refused",
        ),
        ("[Errno -2] Name or service not known", "dns_error"),
        ("Connection timed out", "timeout"),
    )
    for message, kind in cases:
        t = NavTrace()
        sent(t, "https://nonexistent.invalid/")
        responded(t, 502, headers={"server": "mitmproxy 11.0.2"})
        out = classify_document(t.last(), "502 Bad Gateway\n\n" + message)
        assert out["status"] == "network_error" and out["http_status"] == 502
        assert out["error"]["kind"] == kind and out["error"]["source"] == "proxy"
        assert out["error"]["message"] == message

    # A real origin 502 has no mitmproxy Server header.
    t = NavTrace()
    sent(t, "https://origin.example/")
    responded(t, 502, headers={"server": "nginx"})
    assert classify_document(t.last())["status"] == "http_error"


def test_browser_network_errors_and_success_and_challenge() -> None:
    t = NavTrace()
    sent(t, "http://127.0.0.1:8766/")
    t.on_failed(
        {
            "requestId": "R1",
            "type": "Document",
            "errorText": "net::ERR_CONNECTION_REFUSED",
        }
    )
    out = classify_document(t.last())
    assert out["status"] == "network_error"
    assert out["error"]["kind"] == "connection_refused"

    t = NavTrace()
    sent(t, "https://example.com/")
    responded(t, 200)
    assert classify_document(t.last()) == {"http_status": 200}

    # Soft 404: the origin answered 200, so it is not an error.
    t = NavTrace()
    sent(t, "https://example.com/missing")
    responded(t, 200)
    assert "status" not in classify_document(t.last())

    # Subresource failures do not touch the document.
    t = NavTrace()
    sent(t, "https://example.com/")
    responded(t, 200)
    sent(t, "https://example.com/a.png", rid="IMG", kind="Image")
    t.on_failed({"requestId": "IMG", "type": "Image", "errorText": "net::ERR_FAILED"})
    assert classify_document(t.last()) == {"http_status": 200}

    # A challenge served as 403 keeps status loaded but reports http_status.
    t = NavTrace()
    sent(t, "https://cf.example/")
    responded(t, 403)
    out = classify_document(t.last(), challenge=True)
    assert out == {"http_status": 403}


def test_client_redirect_hops_are_typed() -> None:
    t = NavTrace()
    t.main_frame = MAIN
    sent(t, "https://a.example/start")
    responded(t, 200)
    t.on_scheduled(
        {
            "frameId": MAIN,
            "delay": 0,
            "reason": "scriptInitiated",
            "url": "https://a.example/mid",
        }
    )
    sent(t, "https://a.example/mid", rid="R2")
    responded(t, 302, rid="R2")
    sent(t, "https://a.example/mid2", rid="R2", redirect={"status": 302})
    responded(t, 200, rid="R2")
    t.on_scheduled(
        {
            "frameId": MAIN,
            "delay": 1,
            "reason": "metaTagRefresh",
            "url": "https://a.example/end",
        }
    )
    sent(t, "https://a.example/end", rid="R3")
    responded(t, 200, rid="R3")
    assert t.hops() == [
        {"url": "https://a.example/start", "type": "request"},
        {"url": "https://a.example/mid", "type": "js"},
        {"url": "https://a.example/mid2", "type": "http", "status": 302},
        {"url": "https://a.example/end", "type": "meta"},
    ]
    assert t.scheduled is None or t.scheduled.kind == "meta"


def test_refresh_header_redirect_is_a_meta_hop() -> None:
    t = NavTrace()
    t.main_frame = MAIN
    sent(t, "https://a.example/refresh")
    responded(t, 200, headers={"Refresh": "1; url=/dest"})
    # Chrome reports an HTTP Refresh redirect as scriptInitiated.
    t.on_scheduled(
        {
            "frameId": MAIN,
            "delay": 0,
            "reason": "scriptInitiated",
            "url": "https://a.example/dest",
        }
    )
    sent(t, "https://a.example/dest", rid="R2")
    responded(t, 200, rid="R2")
    assert t.hops() == [
        {"url": "https://a.example/refresh", "type": "request"},
        {"url": "https://a.example/dest", "type": "meta"},
    ]


def test_origin_502_with_other_server_header_stays_http_error() -> None:
    t = NavTrace()
    sent(t, "https://origin.example/bad-gateway")
    responded(t, 502, headers={"Server": "nginx"}, status_text="Bad Gateway")
    out = classify_document(t.last(), "502 Bad Gateway")
    assert out["status"] == "http_error" and out["error"]["source"] == "origin"


def test_subresource_errors_do_not_change_document() -> None:
    t = NavTrace()
    t.main_frame = MAIN
    sent(t, "https://a.example/page")
    responded(t, 200)
    sent(t, "https://a.example/missing.png", rid="IMG", kind="Image")
    t.on_response({"requestId": "IMG", "type": "Image", "response": {"status": 404}})
    t.on_failed({"requestId": "XHR", "type": "XHR", "errorText": "net::ERR_FAILED"})
    assert classify_document(t.last()) == {"http_status": 200}
