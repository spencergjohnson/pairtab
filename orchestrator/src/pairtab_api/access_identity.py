# The Cf-Access-Authenticated-User-Email header is never trusted.

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs

from fastapi import APIRouter, FastAPI, Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_LOG = logging.getLogger(__name__)
_AUDIT_LOG = logging.getLogger("pairtab_api.audit")

EDGE_HEADER = "x-pairtab-edge"
JWT_HEADER = "cf-access-jwt-assertion"
TOKEN_HEADER = "x-pairtab-token"
LOCAL_USER = "local"

# Liveness probes stay open so health checks work without a token.
_OPEN_PATHS = frozenset({"/health", "/ready"})
_AUDIT_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
# High-frequency writes that would drown the trail.
_AUDIT_SKIP_SUFFIXES = ("/heartbeat",)


@dataclass(frozen=True)
class AccessConfig:
    team_domain: str = ""
    aud: str = ""

    @property
    def enabled(self) -> bool:
        return bool(self.team_domain and self.aud)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> AccessConfig:
        src: Mapping[str, str] = os.environ if env is None else env
        domain = (src.get("PAIRTAB_ACCESS_TEAM_DOMAIN") or "").strip()
        domain = domain.removeprefix("https://").rstrip("/")
        return cls(
            team_domain=domain, aud=(src.get("PAIRTAB_ACCESS_AUD") or "").strip()
        )


Verifier = Callable[[str], dict[str, Any]]


def build_verifier(cfg: AccessConfig) -> Verifier:
    import jwt  # PyJWT[crypto]; imported lazily so dev boxes don't need it

    jwks = jwt.PyJWKClient(
        f"https://{cfg.team_domain}/cdn-cgi/access/certs",
        cache_keys=True,
        lifespan=3600,
    )

    def verify(token: str) -> dict[str, Any]:
        key = jwks.get_signing_key_from_jwt(token).key
        return jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=cfg.aud,
            issuer=f"https://{cfg.team_domain}",
            options={"require": ["exp", "iat", "aud", "iss"]},
        )

    return verify


def api_token_from_env(env: Mapping[str, str] | None = None) -> str:
    src: Mapping[str, str] = os.environ if env is None else env
    return (src.get("PAIRTAB_API_TOKEN") or "").strip()


def _token_matches(presented: str, expected: str) -> bool:
    return bool(presented) and hmac.compare_digest(
        presented.encode(), expected.encode()
    )


def _presented_tokens(headers: Mapping[str, str], query: bytes) -> list[str]:
    out = [headers.get(TOKEN_HEADER, "").strip()]
    auth = headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        out.append(auth.split(None, 1)[1].strip())
    out += parse_qs(query.decode("latin-1")).get("token", [])
    return [t for t in out if t]


class IdentityMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        cfg: AccessConfig,
        verifier: Verifier | None,
        api_token: str,
    ) -> None:
        self.app = app
        self.cfg = cfg
        self.verifier = verifier
        self.api_token = api_token

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope["type"]
        if kind not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        path: str = scope.get("path", "")
        method: str = scope.get("method", "GET") if kind == "http" else "WS"
        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers") or []
        }
        user, error = await self._identify(path, method, headers, scope)
        if error:
            await _deny(kind, error, send)
            return
        scope.setdefault("state", {})["user"] = user

        status = 0

        async def _send(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
            await send(message)

        await self.app(scope, receive, _send)
        if method in _AUDIT_METHODS and not path.endswith(_AUDIT_SKIP_SUFFIXES):
            _AUDIT_LOG.info("%s %s %s -> %s", user, method, path, status)

    async def _identify(
        self, path: str, method: str, headers: dict[str, str], scope: Scope
    ) -> tuple[str, str]:
        if path in _OPEN_PATHS or method == "OPTIONS":
            return LOCAL_USER, ""
        jwt_token = headers.get(JWT_HEADER, "")
        from_edge = headers.get(EDGE_HEADER) == "1"
        if self.cfg.enabled and self.verifier is not None and (from_edge or jwt_token):
            if not jwt_token:
                return "", "Cloudflare Access token missing"
            try:
                claims = await asyncio.to_thread(self.verifier, jwt_token)
            except Exception as e:  # noqa: BLE001
                _LOG.warning("rejected Access token on %s: %s", path, e)
                return "", "Cloudflare Access token invalid"
            return (
                str(
                    claims.get("email")
                    or claims.get("common_name")
                    or claims.get("sub")
                    or "unknown"
                ),
                "",
            )
        if self.api_token:
            presented = _presented_tokens(headers, scope.get("query_string") or b"")
            if not any(_token_matches(t, self.api_token) for t in presented):
                return "", "API token missing or invalid (X-Pairtab-Token)"
        return LOCAL_USER, ""


async def _deny(kind: str, detail: str, send: Send) -> None:
    if kind == "websocket":
        await send({"type": "websocket.close", "code": 4401, "reason": detail})
        return
    body = json.dumps({"detail": detail}).encode()
    await send(
        {
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def install(
    app: FastAPI,
    cfg: AccessConfig | None = None,
    verifier: Verifier | None = None,
    api_token: str | None = None,
) -> None:
    cfg = cfg or AccessConfig.from_env()
    token = api_token_from_env() if api_token is None else api_token
    if cfg.enabled and verifier is None:
        verifier = build_verifier(cfg)
    if cfg.enabled:
        _LOG.info(
            "Cloudflare Access enforced for edge requests (team %s)", cfg.team_domain
        )
    if token:
        _LOG.info("API token required (PAIRTAB_API_TOKEN)")
    if not cfg.enabled and not token:
        _LOG.info("No API token or Access configured; all callers are '%s'", LOCAL_USER)

    app.add_middleware(IdentityMiddleware, cfg=cfg, verifier=verifier, api_token=token)

    r = APIRouter()

    @r.get("/v1/whoami", tags=["health"])
    async def whoami(request: Request) -> dict[str, Any]:
        return {
            "user": getattr(request.state, "user", LOCAL_USER),
            "access_enforced": cfg.enabled,
            "token_required": bool(token),
        }

    app.include_router(r)


def holder_label(request: Request, label: str | None) -> str | None:
    user: str = getattr(request.state, "user", LOCAL_USER)
    if user == LOCAL_USER:
        return label
    return f"{user} · {label}" if label else user
