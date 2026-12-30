from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

# Redirect statuses that carry a Location and continue the chain (304 is not one).
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
MAX_CHAIN = 20

# Page.frameScheduledNavigation reasons that are client-side redirects.
CLIENT_REASONS = {"scriptInitiated": "js", "metaTagRefresh": "meta"}


def _is_redirect(status: Any) -> bool:
    return isinstance(status, int) and status in REDIRECT_STATUSES


def header_value(headers: Any, name: str) -> str:
    if not isinstance(headers, dict):
        return ""
    for key, value in headers.items():
        if str(key).lower() == name:
            return str(value)
    return ""


@dataclass
class _Doc:
    request_id: str
    chain: list[str] = field(default_factory=list)
    statuses: list[int] = field(default_factory=list)
    final_status: int | None = None
    headers: dict[str, Any] = field(default_factory=dict)
    failed: str = ""
    status_text: str = ""
    # How this document was reached from the previous one: "" (requested), js, meta.
    via: str = ""
    started: float = field(default_factory=time.monotonic)


@dataclass
class Scheduled:
    kind: str
    url: str
    delay: float
    at: float


class NavTrace:
    """Main-frame document navigations seen over CDP Network and Page events.

    Feed it Network.requestWillBeSent / responseReceived / loadingFailed and
    Page.frameScheduledNavigation / frameClearedScheduledNavigation for the page
    session. A server redirect repeats requestWillBeSent with the same requestId
    and a redirectResponse, so the chain is the requested URL followed by each
    Location hop. A client-side redirect (JS, meta refresh) starts a new document
    request instead; Page.frameScheduledNavigation says which kind it was.
    """

    def __init__(self) -> None:
        self._docs: list[_Doc] = []
        self.main_frame = ""
        self.scheduled: Scheduled | None = None
        self._next_via = ""

    def reset(self) -> None:
        self._docs.clear()
        self.scheduled = None
        self._next_via = ""

    def _is_main_frame(self, frame: str) -> bool:
        if not frame:
            return True
        if not self.main_frame:
            self.main_frame = frame
        return frame == self.main_frame

    def _is_main_document(self, params: dict[str, Any]) -> bool:
        if params.get("type") != "Document":
            return False
        return self._is_main_frame(str(params.get("frameId") or ""))

    def _find(self, request_id: str) -> _Doc | None:
        return next((d for d in self._docs if d.request_id == request_id), None)

    def on_request(self, params: dict[str, Any]) -> None:
        if not self._is_main_document(params):
            return
        request_id = str(params.get("requestId") or "")
        url = str((params.get("request") or {}).get("url") or "")
        redirect = params.get("redirectResponse")
        doc = self._find(request_id)
        if isinstance(redirect, dict) and doc is not None:
            if len(doc.chain) < MAX_CHAIN:
                doc.chain.append(url)
                status = redirect.get("status")
                doc.statuses.append(status if isinstance(status, int) else 0)
            doc.final_status = None
            return
        via = self._next_via if self._docs else ""
        # Chrome reports an HTTP Refresh header redirect as scriptInitiated;
        # it is a meta-style refresh, so label it "meta".
        if (
            via in ("", "js")
            and self._docs
            and header_value(self._docs[-1].headers, "refresh")
        ):
            via = "meta"
        doc = _Doc(request_id, [url], via=via)
        self._next_via = ""
        self.scheduled = None
        self._docs.append(doc)
        del self._docs[:-MAX_CHAIN]

    def on_response(self, params: dict[str, Any]) -> None:
        if params.get("type") != "Document":
            return
        doc = self._find(str(params.get("requestId") or ""))
        if doc is None:
            return
        response = params.get("response") or {}
        status = response.get("status")
        if _is_redirect(status):
            return
        doc.final_status = status if isinstance(status, int) else 0
        headers = response.get("headers")
        doc.headers = dict(headers) if isinstance(headers, dict) else {}
        doc.status_text = str(response.get("statusText") or "")

    def on_failed(self, params: dict[str, Any]) -> None:
        if params.get("type") != "Document":
            return
        doc = self._find(str(params.get("requestId") or ""))
        if doc is None:
            return
        error = str(params.get("errorText") or "failed")
        # Chrome reports an empty 4xx/5xx document as ERR_HTTP_RESPONSE_CODE_FAILURE;
        # the response itself arrived, so keep its status.
        if error == "net::ERR_HTTP_RESPONSE_CODE_FAILURE" and doc.final_status:
            return
        if params.get("canceled") and doc.failed:
            return
        doc.failed = error

    def on_scheduled(self, params: dict[str, Any]) -> None:
        if not self._is_main_frame(str(params.get("frameId") or "")):
            return
        kind = CLIENT_REASONS.get(str(params.get("reason") or ""))
        if kind is None:
            return
        delay = params.get("delay")
        self.scheduled = Scheduled(
            kind,
            str(params.get("url") or ""),
            float(delay) if isinstance(delay, int | float) else 0.0,
            time.monotonic(),
        )
        self._next_via = kind

    def on_schedule_cleared(self, params: dict[str, Any]) -> None:
        if self._is_main_frame(str(params.get("frameId") or "")):
            self.scheduled = None

    # --- queries -------------------------------------------------------

    @property
    def docs(self) -> list[_Doc]:
        return list(self._docs)

    def last(self) -> _Doc | None:
        return self._docs[-1] if self._docs else None

    def document_count(self) -> int:
        return len(self._docs)

    def redirects_to(self, href: str, same: Any) -> list[str]:
        """Server redirect chain ending at href, or [] when href was not redirected to."""
        for i in range(len(self._docs) - 1, -1, -1):
            doc = self._docs[i]
            if doc.final_status is None or doc.failed or len(doc.chain) < 2:
                continue
            if same(doc.chain[-1], href):
                return [h["url"] for h in self.hops()]
        return []

    def final_document(self, href: str, same: Any) -> _Doc | None:
        """The main-frame document the tab shows, by URL, else the latest one."""
        for doc in reversed(self._docs):
            if doc.chain and same(doc.chain[-1], href):
                return doc
        return self.last()

    def hops(self) -> list[dict[str, Any]]:
        """Every URL the main frame went through, with how it got there.

        type is "request" for the first URL, "http" for a server redirect hop,
        and "js" or "meta" for a client-side redirect.
        """
        out: list[dict[str, Any]] = []
        for doc in self._docs:
            for j, url in enumerate(doc.chain):
                if not out:
                    hop: dict[str, Any] = {"url": url, "type": "request"}
                elif j == 0:
                    hop = {"url": url, "type": doc.via or "js"}
                else:
                    hop = {"url": url, "type": "http"}
                    status = doc.statuses[j - 1] if j - 1 < len(doc.statuses) else 0
                    if status:
                        hop["status"] = status
                if out and out[-1]["url"] == url and hop["type"] != "request":
                    continue
                out.append(hop)
        return out[:MAX_CHAIN]


# Network errors Chrome reports for the main document, mapped to a short kind.
_NET_ERRORS = (
    (("ERR_NAME_NOT_RESOLVED", "ERR_NAME_RESOLUTION_FAILED", "ERR_DNS"), "dns_error"),
    (("ERR_CONNECTION_REFUSED",), "connection_refused"),
    (("ERR_CONNECTION_TIMED_OUT", "ERR_TIMED_OUT"), "timeout"),
    (("ERR_CERT", "ERR_SSL", "ERR_BAD_SSL"), "tls_error"),
    (
        ("ERR_CONNECTION", "ERR_ADDRESS", "ERR_INTERNET_DISCONNECTED", "ERR_PROXY"),
        "connection_error",
    ),
    (("ERR_UNSAFE_PORT", "ERR_BLOCKED_BY"), "blocked_by_browser"),
)


def is_proxy_generated(doc: Any) -> bool:
    """mitmproxy marks the error responses it generates with Server: mitmproxy <version>."""
    if doc is None or doc.final_status is None or doc.final_status < 400:
        return False
    return header_value(doc.headers, "server").lower().startswith("mitmproxy")


def _proxy_kind(detail: str) -> str:
    text = detail.lower()
    if "certificate" in text or "ssl" in text or "tls" in text:
        return "tls_error"
    if (
        "name or service not known" in text
        or "nodename nor servname" in text
        or "no address associated" in text
        or "temporary failure in name resolution" in text
        or "getaddrinfo" in text
        or "dns" in text
    ):
        return "dns_error"
    if "connection refused" in text:
        return "connection_refused"
    if "timed out" in text or "timeout" in text:
        return "timeout"
    return "connection_error"


def _net_kind(error: str) -> str:
    for needles, kind in _NET_ERRORS:
        if any(n in error for n in needles):
            return kind
    return "network_error"


def classify_document(
    doc: Any, detail: str = "", *, challenge: bool = False
) -> dict[str, Any]:
    """Outcome of the main-frame document: loaded, http_error or network_error.

    Uses only the document's real response (status, headers) and Chrome's network
    error, never page text, except to tell which network failure mitmproxy hit.
    A bot challenge served with 403/503 keeps status "loaded" (challenge=True).
    """
    if doc is None:
        return {}
    if doc.failed and doc.final_status is None:
        kind = _net_kind(doc.failed)
        return {
            "status": "network_error",
            "error": {
                "kind": kind,
                "source": "browser",
                "message": doc.failed,
            },
        }
    status = doc.final_status
    if status is None:
        return {}
    out: dict[str, Any] = {"http_status": status}
    if status < 400:
        return out
    if is_proxy_generated(doc):
        message = " ".join(detail.split())
        # Drop the proxy page's own "502 Bad Gateway" heading.
        message = message.removeprefix("502 Bad Gateway").strip() or "proxy error"
        out["status"] = "network_error"
        out["error"] = {
            "kind": _proxy_kind(detail),
            "source": "proxy",
            "message": message[:300],
        }
        return out
    if challenge:
        return out
    reason = doc.status_text or HTTP_REASONS.get(status, "")
    error: dict[str, Any] = {"kind": "http_error", "source": "origin", "code": status}
    if reason:
        error["reason"] = reason
    retry = header_value(doc.headers, "retry-after")
    if retry:
        error["retry_after"] = retry
    out["status"] = "http_error"
    out["error"] = error
    return out


HTTP_REASONS = {
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    410: "Gone",
    429: "Too Many Requests",
    500: "Internal Server Error",
    502: "Bad Gateway",
    503: "Service Unavailable",
    504: "Gateway Timeout",
    520: "Web Server Returned an Unknown Error",
    521: "Web Server Is Down",
    522: "Connection Timed Out",
    523: "Origin Is Unreachable",
    524: "A Timeout Occurred",
}
