from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from dataclasses import dataclass
from typing import Any, ClassVar, Protocol

import aiohttp

_LOG = logging.getLogger(__name__)


class Evaluates(Protocol):
    async def evaluate(self, js: str) -> Any: ...


_SORRY_PATHS = ("/sorry/", "/sorry?", "google.com/sorry")

_CF_TITLES = ("just a moment", "checking your browser", "please wait", "security check")

_RECAPTCHA_TITLES = ("i'm not a robot", "verify you're human", "are you a robot")

_DETECT_JS = r"""
(function() {
    var checks = [
        ['input[id^="cf-chl-widget"]',              'turnstile'],
        ['[id^="cf-chl-widget"]',                   'turnstile'],
        ['iframe[src*="challenges.cloudflare.com"]', 'turnstile'],
        ['#challenge-running',                       'cf_interstitial'],
        ['#cf-wrapper',                              'cf_interstitial'],
        ['.g-recaptcha',                             'recaptcha_v2'],
        ['iframe[src*="recaptcha.net"]',             'recaptcha_v2'],
        ['iframe[src*="google.com/recaptcha"]',      'recaptcha_v2'],
        ['.h-captcha',                               'hcaptcha'],
        ['iframe[src*="hcaptcha.com"]',              'hcaptcha'],
        ['form[action*="/sorry/"]',                  'google_sorry'],
        ['#px-captcha',                              'press_hold'],
        ['.px-captcha',                              'press_hold'],
        ['iframe[src*="perimeterx"]',                'press_hold'],
        ['iframe[src*="px-cdn"]',                    'press_hold'],
        ['iframe[src*="humansecurity"]',             'press_hold'],
        ['iframe[src*="client.px-cloud"]',           'press_hold'],
    ];
    function scan(doc) {
        for (var i = 0; i < checks.length; i++) {
            if (doc.querySelector(checks[i][0])) {
                return { kind: checks[i][1], sitekey: null };
            }
        }
        // Bare [data-sitekey]: hCaptcha if inside .h-captcha, else reCAPTCHA.
        var sk = doc.querySelector('[data-sitekey]');
        if (sk) {
            var frame = sk.closest('.h-captcha');
            return { kind: frame ? 'hcaptcha' : 'recaptcha_v2', sitekey: sk.getAttribute('data-sitekey') };
        }
        var text = ((doc.body && doc.body.innerText) || '').toLowerCase();
        if (text.indexOf('press & hold') !== -1 || text.indexOf('press and hold') !== -1) {
            return { kind: 'press_hold', sitekey: null };
        }
        return null;
    }
    var hit = scan(document);
    if (hit) return hit;
    // Imperva/Incapsula: the top page is a stub and the challenge (often an
    // hCaptcha) sits in a same-origin iframe, so scan that document too.
    var incap = document.querySelector('iframe[src*="_Incapsula_Resource"]');
    if (!incap) return null;
    try {
        if (incap.contentDocument) hit = scan(incap.contentDocument);
    } catch (e) {}
    return hit || { kind: 'imperva_challenge', sitekey: null };
})()
"""

_SITEKEY_JS = r"""
(function() {
    // Same document order as _DETECT_JS: the page, then Imperva's challenge iframe.
    var docs = [document];
    var incap = document.querySelector('iframe[src*="_Incapsula_Resource"]');
    try {
        if (incap && incap.contentDocument) docs.push(incap.contentDocument);
    } catch (e) {}
    for (var i = 0; i < docs.length; i++) {
        var sk = docs[i].querySelector('.g-recaptcha[data-sitekey], .h-captcha[data-sitekey], [data-sitekey]');
        if (sk) return sk.getAttribute('data-sitekey');
        var ts = docs[i].querySelector('[data-cf-turnstile-key]');
        if (ts) return ts.getAttribute('data-cf-turnstile-key');
    }
    return null;
})()
"""

_SORRY_JS = r"""
(function() {
    var rc = document.querySelector('.g-recaptcha') || document.querySelector('[data-s]');
    var cont = document.querySelector('input[name="continue"]');
    return {
        data_s:       rc   ? rc.getAttribute('data-s')        : null,
        callback:     rc   ? rc.getAttribute('data-callback')  : null,
        continue_url: cont ? cont.value                        : null
    };
})()
"""


@dataclass
class BlockVerdict:
    blocked: bool = False
    kind: str = "none"
    sitekey: str | None = None
    page_url: str = ""
    page_title: str = ""
    signal: str = "none"
    data_s: str | None = None
    continue_url: str | None = None
    sorry_callback: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "blocked": self.blocked,
            "kind": self.kind,
            "sitekey": self.sitekey,
            "page_url": self.page_url,
            "page_title": self.page_title,
            "signal": self.signal,
            "data_s": self.data_s,
            "continue_url": self.continue_url,
        }


async def detect_block(tab: Evaluates) -> BlockVerdict:
    try:
        current_url = str(await tab.evaluate("location.href") or "")
    except Exception:  # noqa: BLE001
        current_url = ""
    try:
        title = str(await tab.evaluate("document.title") or "").lower()
    except Exception:  # noqa: BLE001
        title = ""

    verdict = BlockVerdict(page_url=current_url, page_title=title)

    if any(p in current_url for p in _SORRY_PATHS):
        verdict.blocked = True
        verdict.kind = "google_sorry"
        verdict.signal = "url"

    if not verdict.blocked and any(s in title for s in _CF_TITLES):
        verdict.blocked = True
        verdict.kind = "cf_interstitial"
        verdict.signal = "title"

    if not verdict.blocked and any(s in title for s in _RECAPTCHA_TITLES):
        verdict.blocked = True
        verdict.kind = "recaptcha_v2"
        verdict.signal = "title"

    if not verdict.blocked:
        try:
            dom_result = await tab.evaluate(_DETECT_JS)
            if isinstance(dom_result, dict) and dom_result.get("kind"):
                verdict.blocked = True
                verdict.kind = dom_result["kind"]
                verdict.sitekey = dom_result.get("sitekey")
                verdict.signal = "dom"
        except Exception as e:  # noqa: BLE001
            _LOG.debug("detect_block DOM scan failed: %s", e)

    if (
        verdict.blocked
        and not verdict.sitekey
        and verdict.kind
        in ("recaptcha_v2", "recaptcha_v3", "hcaptcha", "turnstile", "google_sorry")
    ):
        with contextlib.suppress(Exception):
            sk = await tab.evaluate(_SITEKEY_JS)
            if sk and isinstance(sk, str):
                verdict.sitekey = sk

    if verdict.blocked and verdict.kind == "google_sorry":
        with contextlib.suppress(Exception):
            sorry_data = await tab.evaluate(_SORRY_JS)
            if isinstance(sorry_data, dict):
                verdict.data_s = sorry_data.get("data_s") or None
                verdict.continue_url = sorry_data.get("continue_url") or None
                verdict.sorry_callback = sorry_data.get("callback") or None

    if verdict.blocked:
        _LOG.info(
            "detect_block: BLOCKED kind=%s signal=%s url=%s sitekey=%s",
            verdict.kind,
            verdict.signal,
            current_url[:80],
            verdict.sitekey,
        )
    return verdict


_SITEKEY_KINDS = frozenset(
    {
        "recaptcha_v2",
        "recaptcha_v3",
        "hcaptcha",
        "turnstile",
        "google_sorry",
    }
)


async def wait_for_sitekey(
    tab: Evaluates,
    verdict: BlockVerdict,
    *,
    timeout: float = 5.0,
    interval: float = 0.5,
) -> BlockVerdict:
    # reCAPTCHA adds data-sitekey after the URL check.
    if not verdict.blocked or verdict.kind not in _SITEKEY_KINDS:
        return verdict
    if verdict.sitekey:
        return verdict

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        await asyncio.sleep(interval)
        try:
            sk = await tab.evaluate(_SITEKEY_JS)
            if sk and isinstance(sk, str):
                verdict.sitekey = sk
                _LOG.info(
                    "wait_for_sitekey: got sitekey=%s... kind=%s",
                    sk[:16],
                    verdict.kind,
                )
                break
        except Exception as e:  # noqa: BLE001
            _LOG.debug("wait_for_sitekey evaluate failed: %s", e)

        if verdict.kind == "google_sorry" and (
            not verdict.data_s or not verdict.sorry_callback
        ):
            with contextlib.suppress(Exception):
                sorry_data = await tab.evaluate(_SORRY_JS)
                if isinstance(sorry_data, dict):
                    verdict.data_s = verdict.data_s or sorry_data.get("data_s") or None
                    verdict.continue_url = (
                        verdict.continue_url or sorry_data.get("continue_url") or None
                    )
                    verdict.sorry_callback = (
                        verdict.sorry_callback or sorry_data.get("callback") or None
                    )

    if not verdict.sitekey:
        _LOG.info(
            "wait_for_sitekey: no sitekey after %.1fs kind=%s url=%s",
            timeout,
            verdict.kind,
            (verdict.page_url or "")[:80],
        )
    return verdict


class CaptchaSolver:
    SUPPORTED_KINDS: ClassVar[set[str]] = {
        "recaptcha_v2",
        "recaptcha_v3",
        "hcaptcha",
        "turnstile",
    }

    enabled_kinds: set[str]

    def __init__(
        self,
        api_key: str,
        solve_timeout: float = 120.0,
        max_solves_per_minute: int = 10,
    ) -> None:
        self.api_key = api_key
        self.solve_timeout = solve_timeout
        self._solve_times: list[float] = []
        self._max_per_minute = max_solves_per_minute

    async def solve(
        self,
        kind: str,
        sitekey: str,
        page_url: str,
        action: str | None = None,
        data_s: str | None = None,
    ) -> str | None:
        if kind not in self.SUPPORTED_KINDS:
            _LOG.info("CaptchaSolver: unsupported kind %s, skipping", kind)
            return None
        if not sitekey:
            _LOG.info("CaptchaSolver: no sitekey for kind %s, skipping", kind)
            return None
        if not self._check_rate():
            _LOG.warning("CaptchaSolver: rate limit hit, skipping solve")
            return None

        self._record_solve()
        t0 = time.monotonic()
        try:
            task_id = await self._create_task(
                kind, sitekey, page_url, action, data_s=data_s
            )
            if not task_id:
                _LOG.warning(
                    "CaptchaSolver: task creation failed kind=%s page=%s",
                    kind,
                    page_url[:80],
                )
                return None
            token = await self._poll_result(task_id)
            latency = time.monotonic() - t0
            if token:
                _LOG.info(
                    "CaptchaSolver: SOLVED kind=%s task=%s latency=%.1fs page=%s",
                    kind,
                    task_id,
                    latency,
                    page_url[:80],
                )
            else:
                _LOG.warning(
                    "CaptchaSolver: TIMEOUT kind=%s task=%s latency=%.1fs page=%s",
                    kind,
                    task_id,
                    latency,
                    page_url[:80],
                )
            return token
        except Exception as e:  # noqa: BLE001
            latency = time.monotonic() - t0
            _LOG.error(
                "CaptchaSolver: FAILED kind=%s error=%s latency=%.1fs page=%s",
                kind,
                e,
                latency,
                page_url[:80],
            )
            return None

    async def inject_token(
        self,
        tab: Evaluates,
        kind: str,
        token: str,
        data_s: str | None = None,
        callback: str | None = None,
    ) -> bool:
        try:
            if kind == "google_sorry":
                return await self._inject_google_sorry(tab, token, callback=callback)
            elif kind in ("recaptcha_v2", "recaptcha_v3"):
                return await self._inject_recaptcha(tab, token)
            elif kind == "hcaptcha":
                return await self._inject_hcaptcha(tab, token)
            elif kind == "turnstile":
                return await self._inject_turnstile(tab, token)
            return False
        except Exception as e:  # noqa: BLE001
            _LOG.error("CaptchaSolver.inject_token %s: %s", kind, e)
            return False

    async def _create_task(
        self,
        kind: str,
        sitekey: str,
        page_url: str,
        action: str | None,
        data_s: str | None = None,
    ) -> str | None:
        raise NotImplementedError

    async def _fetch_result(self, task_id: str) -> str | None:
        raise NotImplementedError

    async def _poll_result(self, task_id: str) -> str | None:
        deadline = time.monotonic() + self.solve_timeout
        poll_interval = 3.0
        while time.monotonic() < deadline:
            await asyncio.sleep(poll_interval)
            token = await self._fetch_result(task_id)
            if token:
                return token
            poll_interval = min(poll_interval * 1.3, 10.0)
        return None

    def _check_rate(self) -> bool:
        now = time.monotonic()
        cutoff = now - 60.0
        self._solve_times = [t for t in self._solve_times if t > cutoff]
        return len(self._solve_times) < self._max_per_minute

    def _record_solve(self) -> None:
        self._solve_times.append(time.monotonic())

    async def _inject_recaptcha(self, tab: Evaluates, token: str) -> bool:
        js = r"""
(function(token) {
    var ta = document.querySelector('#g-recaptcha-response, textarea[name="g-recaptcha-response"]');
    if (ta) { ta.value = token; }
    try {
        if (window.grecaptcha && typeof window.___grecaptcha_cfg !== 'undefined') {
            var cfg = window.___grecaptcha_cfg;
            var clients = cfg.clients || {};
            for (var k in clients) {
                var cl = clients[k];
                for (var ck in cl) {
                    if (cl[ck] && typeof cl[ck].callback === 'function') {
                        cl[ck].callback(token);
                    }
                }
            }
        }
    } catch(e) {}
    var form = document.querySelector('form');
    if (form) { form.submit(); }
    return true;
})(arguments[0]);
"""
        try:
            await tab.evaluate(js.replace("arguments[0]", repr(token)))
            await asyncio.sleep(2)
            return True
        except Exception as e:  # noqa: BLE001
            _LOG.debug("inject_recaptcha failed: %s", e)
            return False

    async def _inject_hcaptcha(self, tab: Evaluates, token: str) -> bool:
        js = r"""
(function(token) {
    var ta = document.querySelector('[name="h-captcha-response"], textarea[name="h-captcha-response"]');
    if (ta) { ta.value = token; }
    try {
        if (window.hcaptcha) { window.hcaptcha.execute(); }
    } catch(e) {}
    var form = document.querySelector('form');
    if (form) { form.submit(); }
    return true;
})(arguments[0]);
"""
        try:
            await tab.evaluate(js.replace("arguments[0]", repr(token)))
            await asyncio.sleep(2)
            return True
        except Exception as e:  # noqa: BLE001
            _LOG.debug("inject_hcaptcha failed: %s", e)
            return False

    async def _inject_turnstile(self, tab: Evaluates, token: str) -> bool:
        js = r"""
(function(token) {
    var inp = document.querySelector('input[name="cf-turnstile-response"]');
    if (inp) { inp.value = token; }
    try {
        if (window.turnstile) {
            var w = document.querySelector('[id^="cf-chl-widget"]');
            if (w) { window.turnstile.reset(w.id); }
        }
    } catch(e) {}
    var form = document.querySelector('form');
    if (form) { form.submit(); }
    return true;
})(arguments[0]);
"""
        try:
            await tab.evaluate(js.replace("arguments[0]", repr(token)))
            await asyncio.sleep(2)
            return True
        except Exception as e:  # noqa: BLE001
            _LOG.debug("inject_turnstile failed: %s", e)
            return False

    async def _inject_google_sorry(
        self,
        tab: Evaluates,
        token: str,
        callback: str | None = None,
    ) -> bool:
        # Returns True once location.href leaves /sorry/.
        cb_name = repr(callback) if callback else "null"
        js = r"""
(function(token, cbName) {
    var areas = document.querySelectorAll(
        '#g-recaptcha-response, textarea[name="g-recaptcha-response"]'
    );
    areas.forEach(function(el) { el.value = token; });

    if (cbName && typeof window[cbName] === 'function') {
        try { window[cbName](token); return 'callback'; } catch(e) {}
    }
    // reCAPTCHA v2 keeps widget callbacks in ___grecaptcha_cfg.
    try {
        var cfg = window.___grecaptcha_cfg;
        if (cfg && cfg.clients) {
            for (var k in cfg.clients) {
                var cl = cfg.clients[k];
                for (var ck in cl) {
                    if (cl[ck] && typeof cl[ck].callback === 'function') {
                        cl[ck].callback(token);
                        return 'grecaptcha_cb';
                    }
                }
            }
        }
    } catch(e) {}

    var form = document.querySelector('form[action*="/sorry/"]') ||
               document.getElementById('captcha-form') ||
               document.querySelector('form');
    if (form) {
        var btn = form.querySelector('input[type="submit"], button[type="submit"]');
        if (btn) { btn.click(); return 'btn_click'; }
        form.submit(); return 'form_submit';
    }
    return 'no_form';
})
""".strip()
        try:
            result = await tab.evaluate(f"({js})({token!r}, {cb_name})")
            _LOG.debug("inject_google_sorry: submission result=%s", result)
        except Exception as e:  # noqa: BLE001
            _LOG.debug("inject_google_sorry JS failed: %s", e)
            return False

        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            await asyncio.sleep(1)
            with contextlib.suppress(Exception):
                current = str(await tab.evaluate("location.href") or "")
                if not any(p in current for p in _SORRY_PATHS):
                    _LOG.debug("inject_google_sorry: left /sorry/ -> %s", current[:80])
                    return True

        _LOG.debug("inject_google_sorry: still on /sorry/ after 15 s")
        return False


class CapsolverAdapter(CaptchaSolver):
    _BASE = "https://api.capsolver.com"
    SUPPORTED_KINDS: ClassVar[set[str]] = {
        "recaptcha_v2",
        "recaptcha_v3",
        "hcaptcha",
        "turnstile",
    }

    _KIND_TO_TYPE: ClassVar[dict[str, str]] = {
        "recaptcha_v2": "ReCaptchaV2TaskProxyless",
        "recaptcha_v3": "ReCaptchaV3TaskProxyless",
        "hcaptcha": "HCaptchaTaskProxyless",
        "turnstile": "AntiTurnstileTaskProxyless",
    }

    async def _create_task(
        self,
        kind: str,
        sitekey: str,
        page_url: str,
        action: str | None,
        data_s: str | None = None,
    ) -> str | None:
        task_type = self._KIND_TO_TYPE.get(kind)
        if not task_type:
            return None

        payload: dict[str, Any] = {
            "clientKey": self.api_key,
            "task": {
                "type": task_type,
                "websiteURL": page_url,
                "websiteKey": sitekey,
            },
        }
        if action and kind == "recaptcha_v3":
            payload["task"]["pageAction"] = action
        if data_s and kind == "recaptcha_v2":
            payload["task"]["recaptchaDataSValue"] = data_s

        async with aiohttp.ClientSession() as session:
            try:
                async with session.post(
                    f"{self._BASE}/createTask",
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=30),
                ) as resp:
                    data = await resp.json()
            except (aiohttp.ClientError, TimeoutError, ValueError) as e:
                _LOG.error("CapSolver createTask request failed: %s", e)
                return None

        if data.get("errorId"):
            _LOG.error(
                "CapSolver createTask error: %s %s",
                data.get("errorCode"),
                data.get("errorDescription"),
            )
            return None

        task_id = data.get("taskId")
        _LOG.debug("CapSolver task created: %s (%s)", task_id, kind)
        return str(task_id) if task_id else None

    async def _fetch_result(self, task_id: str) -> str | None:
        payload = {"clientKey": self.api_key, "taskId": task_id}
        async with aiohttp.ClientSession() as session:
            try:
                async with session.post(
                    f"{self._BASE}/getTaskResult",
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=15),
                ) as resp:
                    data = await resp.json()
            except (aiohttp.ClientError, TimeoutError, ValueError) as e:
                _LOG.debug("CapSolver getTaskResult request failed: %s", e)
                return None

        if data.get("errorId"):
            _LOG.error(
                "CapSolver getTaskResult error: %s", data.get("errorDescription")
            )
            return None

        status = data.get("status")
        if status == "ready":
            sol = data.get("solution") or {}
            token = sol.get("gRecaptchaResponse") or sol.get("token")
            return str(token) if token else None
        return None  # "processing"


# Values that mean the key env var was set but never filled in.
_PLACEHOLDER_KEYS = frozenset(
    {
        "your_key_here",
        "your-key-here",
        "placeholder",
        "changeme",
        "your_api_key",
        "your-api-key",
        "api_key",
        "xxxx",
        "",
    }
)


def _is_placeholder_key(key: str) -> bool:
    return not key or key.strip().lower() in _PLACEHOLDER_KEYS or len(key.strip()) < 8


def build_solver(config: dict[str, Any]) -> CaptchaSolver | None:
    # None when disabled or the key is missing or a placeholder.
    cfg = config.get("captcha") or {}
    if not cfg.get("enabled", False):
        _LOG.info("CaptchaSolver: disabled in config")
        return None

    api_key_env = cfg.get("api_key_env", "CAPSOLVER_API_KEY")
    api_key = os.environ.get(api_key_env, "")

    if not api_key:
        _LOG.warning(
            "CaptchaSolver: env var %s not set, captcha solving disabled",
            api_key_env,
        )
        return None

    if _is_placeholder_key(api_key):
        _LOG.warning(
            "CaptchaSolver: %s looks like a placeholder value (%r), "
            "captcha solving disabled. Set a real API key to enable solving.",
            api_key_env,
            api_key[:12] + "...",
        )
        return None

    timeout = float(cfg.get("solve_timeout", 120))
    max_rpm = int(cfg.get("max_solves_per_minute", 10))
    solver = CapsolverAdapter(
        api_key=api_key,
        solve_timeout=timeout,
        max_solves_per_minute=max_rpm,
    )
    _LOG.info("CaptchaSolver: CapSolver (max_solves_per_minute=%d)", max_rpm)

    raw_kinds = cfg.get("solve_kinds")
    if raw_kinds:
        solver.enabled_kinds = set(raw_kinds)
    else:
        # Not an API task type; the driver solves it as recaptcha_v2.
        solver.enabled_kinds = set(solver.SUPPORTED_KINDS) | {"google_sorry"}
    _LOG.info("CaptchaSolver: enabled_kinds=%s", sorted(solver.enabled_kinds))

    return solver
