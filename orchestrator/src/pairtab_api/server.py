# Reconcile once before accepting rents.

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from pairtab_api import __version__, access_identity
from pairtab_api import api as api_mod
from pairtab_api import proxy as proxy_mod
from pairtab_api import reconciler as reconciler_mod
from pairtab_api import watchdog as watchdog_mod
from pairtab_api.captcha import build_solver
from pairtab_api.config import Settings, exposure_error
from pairtab_api.logcollector import LogCollector
from pairtab_api.pool import BrowserPool

_LOG = logging.getLogger(__name__)


# Polled or chatty endpoints that would drown out the access log.
_ACCESS_DROP_RE = re.compile(
    r'"(?:GET|POST) /v1/browsers/\d+/(?:eval|title|content|current-url|screenshot|session-export)'
    r"|GET /v1/browsers\b"  # fleet status polls
    r"|GET /v1/events\b"  # SSE long-poll spam
    r"|GET /ready\b"  # health-check spam
    r"|WebSocket /v1/browsers/\d+/vnc/websockify"  # noVNC websocket chatter
    r"|GET /v1/browsers/\d+/snapshot\.jpg"  # dashboard thumbnail polls
)


# Secrets that can arrive in a query string: the API token, and typed text
# from clients that predate the JSON bodies of /type, /fill and /press (they
# get 422, but uvicorn still logs the URL).
_SECRET_QS_RE = re.compile(r"([?&](?:token|text|value|keys)=)[^&\s]*")


class _AccessLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _ACCESS_DROP_RE.search(record.getMessage())


class _TokenRedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                _SECRET_QS_RE.sub(r"\1***", a) if isinstance(a, str) else a
                for a in record.args
            )
        return True


def _install_access_filter(*, drop_chatty: bool = True) -> None:
    access_logger = logging.getLogger("uvicorn.access")
    wanted: list[type[logging.Filter]] = [_TokenRedactFilter]
    if drop_chatty:
        wanted.append(_AccessLogFilter)
    for cls in wanted:
        if not any(isinstance(f, cls) for f in access_logger.filters):
            access_logger.addFilter(cls())


def create_app(settings: Settings | None = None) -> FastAPI:
    s = settings or Settings.load()
    bus = api_mod.EventBus()
    solver = build_solver({"captcha": s.captcha})
    pool = BrowserPool(s, event_sink=bus.publish, solver=solver)
    cache = api_mod.SnapshotCache(cache_seconds=s.snapshot_cache_seconds)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        try:
            await reconciler_mod.reconcile_once(pool)
        except Exception as e:  # noqa: BLE001
            _LOG.warning("startup reconcile failed: %s", e)
        _LOG.info("Pool started (image=%s)", s.image_tag)

        log_cfg = s.logging
        _install_access_filter(drop_chatty=bool(log_cfg.get("access_filter", True)))
        log_collector = LogCollector(
            pool.client,
            container_filter=log_cfg.get("container_filter", True),
            extra_drop_patterns=log_cfg.get("extra_drop_patterns") or [],
        )
        tasks = [
            asyncio.create_task(c)
            for c in (
                pool.reap_loop(),
                watchdog_mod.watchdog_loop(pool, s, event_sink=bus.publish),
                reconciler_mod.reconcile_loop(pool, s),
                log_collector.run_loop(),
            )
        ]
        try:
            yield
        finally:
            for t in tasks:
                t.cancel()
            log_collector.stop()
            await asyncio.gather(*tasks, return_exceptions=True)
            await pool.stop()

    app = FastAPI(
        title="Pairtab",
        version=__version__,
        lifespan=lifespan,
        description=(
            "Browser pool for agents and people: rent, drive, watch, take over, "
            "and record Chrome. Clients: dashboard, MCP."
        ),
        openapi_tags=[
            {
                "name": "browsers",
                "description": "Rent, drive, watch and release Chrome",
            },
            {"name": "profiles", "description": "Named Chrome profiles on disk"},
            {"name": "recordings", "description": "Saved traffic and page captures"},
            {"name": "settings", "description": "Pool idle timeouts, capture options"},
            {
                "name": "health",
                "description": "Liveness, readiness, versions, identity",
            },
        ],
    )
    access_identity.install(app, api_token=s.api_token)
    # CORS stays outermost: a 401 still carries CORS headers.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[s.dashboard_origin],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.exception_handler(RequestValidationError)
    async def _log_validation(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # Locations and messages only: rejected values can be proxy credentials.
        detail = [
            {"loc": e.get("loc"), "msg": e.get("msg"), "type": e.get("type")}
            for e in exc.errors()
        ]
        _LOG.warning(
            "422 %s %s %s",
            request.method,
            request.url.path,
            [(d["loc"], d["msg"]) for d in detail],
        )
        return JSONResponse(status_code=422, content={"detail": detail})

    api_mod.install_error_handlers(app)
    app.include_router(
        api_mod.build_router(pool, bus, cache, s.image_tag, solver=solver)
    )
    app.include_router(api_mod.tag_routes(proxy_mod.build_router(pool)))

    from pairtab_api.settings import build_router as build_settings_router

    app.include_router(api_mod.tag_routes(build_settings_router(pool)))

    app.state.pool = pool
    app.state.bus = bus
    app.state.settings = s
    return app


_install_access_filter()
app = create_app()


def cli() -> None:
    parser = argparse.ArgumentParser(description="pairtab orchestrator")
    parser.add_argument("--config", help="path to config.yaml", default=None)
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s %(message)s",
    )
    _install_access_filter()

    if args.config:
        os.environ["PAIRTAB_CONFIG"] = args.config

    s = Settings.load()
    if args.host:
        s.host = args.host
    if args.port:
        s.port = args.port

    problem = exposure_error(
        s, access_enabled=access_identity.AccessConfig.from_env().enabled
    )
    if problem:
        _LOG.error("refusing to start: %s", problem)
        sys.exit(2)

    application = create_app(s)
    uvicorn.run(application, host=s.host, port=s.port, log_level="info")


if __name__ == "__main__":
    cli()
