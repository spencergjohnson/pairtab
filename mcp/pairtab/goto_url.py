from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import ParseResult, parse_qs, unquote, urlparse

_MD_LINK = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)", re.IGNORECASE)
_BARE_MD = re.compile(r"\[([^\]]*)\]\(([^)\s]+)\)")
_SKIP_HOSTS = frozenset(
    {"accounts.google.com", "support.google.com", "policies.google.com"}
)
MAX_ELEMENTS = 100
MAX_LINKS = 50
# Upper bound on rows collected in the page; totals stop counting here.
COLLECT_CAP = 2000

# Site chrome (nav, header, footer, sidebars) is left out of links[] and elements[].
_IN_CHROME_JS = r"""
    function inChrome(el) {
        var n = el;
        while (n && n !== document.documentElement) {
            var tag = (n.tagName || "").toLowerCase();
            var role = (n.getAttribute && n.getAttribute("role")) || "";
            if (tag === "nav" || tag === "footer" || tag === "aside" || tag === "header") return true;
            if (role === "navigation" || role === "contentinfo" || role === "banner" || role === "complementary") return true;
            n = n.parentElement;
        }
        return false;
    }
"""

LINKS_JS = (
    r"""
(function() {"""
    + _IN_CHROME_JS
    + r"""
    var COLLECT = 2000;
    var skip = { "accounts.google.com": 1, "support.google.com": 1, "policies.google.com": 1 };
    var seen = {};
    var out = [];
    function push(a) {
        if (!a || out.length >= COLLECT) return;
        var href;
        try { href = a.href; } catch (e) { return; }
        if (!href) return;
        var u;
        try { u = new URL(href); } catch (e) { return; }
        if (u.protocol !== "http:" && u.protocol !== "https:") return;
        if (skip[u.hostname]) return;
        if (u.hash && u.host === location.host && u.pathname === location.pathname
            && u.search === location.search) return;
        if (seen[u.href]) return;
        var r;
        try { r = a.getBoundingClientRect(); } catch (e) { r = {width: 2, height: 2}; }
        if (r.width < 2 || r.height < 2) return;
        seen[u.href] = 1;
        var text = ((a.innerText || a.textContent || "") + "").replace(/\s+/g, " ").trim();
        if (text.length > 80) text = text.slice(0, 80);
        out.push({ text: text, href: u.href });
    }
    var host = location.hostname || "";
    var onGoogle = host.indexOf("google.") >= 0 && location.pathname.indexOf("/search") === 0;
    if (onGoogle) {
        var h3s = document.querySelectorAll("h3");
        for (var i = 0; i < h3s.length && out.length < COLLECT; i++) {
            var a = h3s[i].closest ? h3s[i].closest("a") : null;
            if (!a || !a.href) continue;
            if (a.href.indexOf("/goto") < 0 && a.href.indexOf("/url?") < 0) continue;
            push(a);
        }
        if (out.length) return JSON.stringify(out);
    }
    var nodes = document.querySelectorAll("main a[href], article a[href], [role=main] a[href]");
    if (!nodes.length) nodes = document.querySelectorAll("a[href]");
    for (var j = 0; j < nodes.length && out.length < COLLECT; j++) {
        if (inChrome(nodes[j])) continue;
        push(nodes[j]);
    }
    return JSON.stringify(out);
})()
"""
)


ELEMENTS_JS = (
    r"""
(function() {"""
    + _IN_CHROME_JS
    + r"""
    var COLLECT = 2000;
    var out = [];
    var seen = {};

    function visible(el) {
        var r;
        try { r = el.getBoundingClientRect(); } catch (e) { return false; }
        if (r.width < 2 || r.height < 2) return false;
        var st;
        try { st = window.getComputedStyle(el); } catch (e) { return false; }
        if (st.display === "none" || st.visibility === "hidden") return false;
        return true;
    }

    function cssEscape(v) {
        try { return window.CSS && CSS.escape ? CSS.escape(v) : v; } catch (e) { return v; }
    }

    // Build a unique CSS selector: prefer [data-testid], #id, [name],
    // then climb ancestors adding :nth-of-type until unique.
    function selectorFor(el) {
        var dt = el.getAttribute("data-testid");
        if (dt) { var s1 = el.tagName.toLowerCase() + "[data-testid='" + dt + "']"; if (document.querySelectorAll(s1).length === 1) return s1; }
        if (el.id) { var s2 = cssEscape(el.tagName.toLowerCase()) + "#" + cssEscape(el.id); if (document.querySelectorAll(s2).length === 1) return s2; }
        var nm = el.getAttribute("name");
        if (nm) { var s3 = el.tagName.toLowerCase() + "[name='" + nm.replace(/'/g, "\\'") + "']"; if (document.querySelectorAll(s3).length === 1) return s3; }
        var parts = [];
        var cur = el;
        while (cur && cur.nodeType === 1 && parts.length < 6) {
            var tag = cur.tagName.toLowerCase();
            var part = tag;
            var id = cur.id;
            if (id && cssEscape(id) && document.querySelectorAll("#" + cssEscape(id)).length === 1) {
                var down = [];
                for (var k = parts.length - 1; k >= 0; k--) down.push(parts[k]);
                return ["#" + cssEscape(id)].concat(down).join(" > ");
            }
            var sib = cur;
            var idx = 1;
            while (sib.previousElementSibling) {
                if (sib.previousElementSibling.tagName === cur.tagName) idx += 1;
                sib = sib.previousElementSibling;
            }
            if (idx > 1) part = tag + ":nth-of-type(" + idx + ")";
            parts.push(part);
            cur = cur.parentElement;
            var cand = [];
            for (var k = parts.length - 1; k >= 0; k--) cand.push(parts[k]);
            try { if (document.querySelectorAll(cand.join(" > ")).length === 1) return cand.join(" > "); } catch (e) {}
        }
        return "";
    }

    function roleOf(el) {
        var r = el.getAttribute("role");
        if (r) return r;
        var t = el.tagName.toLowerCase();
        if (t === "input") return el.getAttribute("type") || "text";
        if (t === "select") return "select";
        if (t === "textarea") return "textarea";
        if (t === "button") return "button";
        if (t === "a") return "link";
        if (t === "summary") return "summary";
        if (el.hasAttribute("onclick")) return "onclick";
        return t;
    }

    // 0: text inputs, search boxes, textareas, selects; 1: buttons and submits;
    // 2: other interactive elements. Document order is kept within a group.
    function priority(el) {
        var t = el.tagName.toLowerCase();
        var role = ((el.getAttribute && el.getAttribute("role")) || "").toLowerCase();
        var type = t === "input" ? ((el.getAttribute("type") || "text") + "").toLowerCase() : "";
        if (t === "textarea" || t === "select") return 0;
        if (el.isContentEditable && t !== "body" && t !== "html") return 0;
        if (t === "input") {
            if (type === "submit" || type === "button" || type === "reset" || type === "image") return 1;
            if (type === "checkbox" || type === "radio" || type === "range" || type === "color" || type === "file" || type === "hidden") return 2;
            return 0;
        }
        if (role === "textbox" || role === "searchbox" || role === "combobox") return 0;
        if (t === "button" || role === "button") return 1;
        return 2;
    }

    function consider(el) {
        if (!el || seen[el]) return;
        if (!visible(el)) return;
        // Header search boxes are the main way into many sites; keep text fields.
        if (inChrome(el) && priority(el) !== 0) return;
        var sel = selectorFor(el);
        if (!sel || seen[sel]) return;
        if (sel.indexOf("> #") >= 0) return;
        seen[el] = 1;
        seen[sel] = 1;
        var text = ((el.innerText || el.textContent || el.value || el.getAttribute("aria-label") || el.getAttribute("placeholder") || "") + "").replace(/\s+/g, " ").trim();
        if (text.length > 60) text = text.slice(0, 60);
        var r = el.getBoundingClientRect();
        out.push({ n: out.length + 1, priority: priority(el), tag: el.tagName.toLowerCase(), role: roleOf(el), text: text, selector: sel,
                   box: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)] });
    }

    var controls = document.querySelectorAll([
        "input", "textarea", "select", "button", "summary",
        "[role=button]", "[role=tab]", "[role=checkbox]", "[role=radio]", "[role=option]",
        "[role=textbox]", "[role=searchbox]", "[role=combobox]", "[contenteditable=true]", "[contenteditable='']"
    ].join(","));
    for (var i = 0; i < controls.length && out.length < COLLECT; i++) consider(controls[i]);
    var links = document.querySelectorAll("main a[href], article a[href], [role=main] a[href], form a[href]");
    // No main landmark (e.g. Hacker News): take every visible link.
    if (!document.querySelector("main, article, [role=main]")) links = document.querySelectorAll("a[href]");
    for (var j = 0; j < links.length && out.length < COLLECT; j++) consider(links[j]);
    // Stable sort by priority; n is renumbered after sorting.
    var ranked = out.map(function(row, idx) { return { row: row, idx: idx }; });
    ranked.sort(function(a, b) { return (a.row.priority - b.row.priority) || (a.idx - b.idx); });
    out = ranked.map(function(item, idx) {
        var row = item.row;
        delete row.priority;
        row.n = idx + 1;
        return row;
    });
    return JSON.stringify(out);
})()
"""
)

# Iframe contents are not in elements[]; use click(frame=...).
FRAMES_JS = r"""
(function() {
    var out = [];
    var frames = document.querySelectorAll("iframe, frame");
    for (var i = 0; i < frames.length && out.length < 20; i++) {
        var f = frames[i];
        var r;
        try { r = f.getBoundingClientRect(); } catch (e) { continue; }
        if (r.width < 8 || r.height < 8) continue;
        var st = window.getComputedStyle(f);
        if (st.display === "none" || st.visibility === "hidden") continue;
        var src = (f.getAttribute("src") || "").slice(0, 160);
        out.push({ src: src, title: (f.getAttribute("title") || "").slice(0, 60),
                   box: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)] });
    }
    return JSON.stringify(out);
})()
"""


_BAD_URL = {
    "error": "need a full http(s) URL",
    "status_code": 400,
    "hint": "look and goto a links[] index; do not invent the path from a title.",
}


def _parse(url: str) -> ParseResult:
    try:
        return urlparse(url)
    except ValueError:  # malformed netloc, e.g. a stray "["
        return urlparse("")


def unwrap_google_url(url: str) -> str:
    p = _parse(url)
    if "google." not in p.netloc.lower() or not p.path.startswith("/url"):
        return url
    qs = parse_qs(p.query)
    target = unquote((qs.get("q") or qs.get("url") or [""])[0]).strip()
    return target if target.startswith(("http://", "https://")) else url


def sanitize_url(raw: str) -> tuple[str | None, dict[str, Any] | None]:
    s = raw.strip().strip(" \t\r\n`\"'").strip("<>")
    md = _MD_LINK.search(s) or _BARE_MD.search(s)
    if md:
        s = md.group(2).strip()
    s = unwrap_google_url(s)
    if s and "://" not in s.split()[0]:
        s = "https://" + s.lstrip("/")
    if len(s) > 1 and s[-1] in ".,);]":
        s = s[:-1]
    p = _parse(s)
    if p.scheme not in ("http", "https") or not p.netloc or " " in p.netloc:
        return None, dict(_BAD_URL)
    return s, None


def _rows(raw: Any) -> list[dict[str, Any]]:
    rows = raw.get("result") if isinstance(raw, dict) else raw
    if isinstance(rows, str):
        try:
            rows = json.loads(rows)
        except json.JSONDecodeError:
            return []
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _by_n(rows: list[dict[str, Any]], n: int, key: str) -> str | None:
    return next((row[key] or None for row in rows if row["n"] == n), None)


def number_links(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in _rows(raw):
        href = unwrap_google_url(str(item.get("href") or "").strip())
        p = _parse(href)
        if (
            p.scheme not in ("http", "https")
            or p.netloc.lower() in _SKIP_HOSTS
            or href in seen
        ):
            continue
        seen.add(href)
        text = re.sub(r"\s+", " ", str(item.get("text") or "")).strip()[:80]
        out.append({"n": len(out) + 1, "text": text, "href": href})
        if len(out) >= COLLECT_CAP:
            break
    return out


def link_href(links: list[dict[str, Any]], n: int) -> str | None:
    return _by_n(links, n, "href")


def number_elements(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in _rows(raw):
        selector = re.sub(r"\s+", " ", str(item.get("selector") or "")).strip()
        # An id mid-path means the selector climbed past a unique ancestor; skip it.
        if not selector or selector in seen or "> #" in selector:
            continue
        seen.add(selector)
        row: dict[str, Any] = {
            "n": len(out) + 1,
            "tag": str(item.get("tag") or ""),
            "role": str(item.get("role") or ""),
            "text": re.sub(r"\s+", " ", str(item.get("text") or "")).strip()[:60],
            "selector": selector,
        }
        box = item.get("box")
        if isinstance(box, list) and len(box) == 4:
            row["box"] = [round(v) for v in box]
        out.append(row)
        if len(out) >= COLLECT_CAP:
            break
    return out


def element_selector(elements: list[dict[str, Any]], n: int) -> str | None:
    return _by_n(elements, n, "selector")


def _path(p: ParseResult) -> str:
    return p.path.rstrip("/") or "/"


def same_path_query_mismatch(requested: str, landed: str) -> bool:
    a, b = _parse(requested), _parse(landed)
    if not a.netloc or not b.netloc:
        return False
    return (
        a.scheme.lower() == b.scheme.lower()
        and a.netloc.lower() == b.netloc.lower()
        and _path(a) == _path(b)
        and a.query != b.query
    )


_HREF_STILL = re.compile(r"location\.href still (https?://\S+)")


def redirect_landed_href(message: str, requested: str) -> str:
    # Empty when the timeout is a real miss.
    m = _HREF_STILL.search(message)
    if not m:
        return ""
    href = str(m.group(1)).rstrip(".,)")
    a, b = _parse(requested), _parse(href)
    if a.netloc.lower() == b.netloc.lower() and _path(a) == _path(b):
        return ""
    return href


def page_rows(
    rows: list[dict[str, Any]], offset: int, size: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    # n stays the index in the full list, so click(n=...) works on any page.
    start = min(max(offset, 0), len(rows))
    page = rows[start : start + size]
    end = start + len(page)
    info: dict[str, Any] = {
        "total": len(rows),
        "truncated": start > 0 or end < len(rows),
    }
    if start:
        info["offset"] = start
    if end < len(rows):
        info["next_offset"] = end
    return page, info
