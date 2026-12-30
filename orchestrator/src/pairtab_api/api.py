from __future__ import annotations

import asyncio
import contextlib
import hmac
import io
import json
import logging
import shutil
import time
from collections.abc import AsyncIterator, Callable
from typing import TYPE_CHECKING, Annotated, Any, cast
from urllib.parse import urlsplit

from fastapi import (
    APIRouter,
    Depends,
    FastAPI,
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.routing import APIRoute
from PIL import Image
from pydantic import BaseModel, Field, ValidationError

from pairtab_api import browser_files
from pairtab_api import session_bundle as sb
from pairtab_api.access_identity import holder_label
from pairtab_api.browser_files import BrowserFileError
from pairtab_api.connection_path import connection_path_for_slot
from pairtab_api.driver import BrowserDriver, DriverError
from pairtab_api.geo_lookup import (
    GeoInfo,
    geo_from_fields,
    geo_proxy_stale,
    profile_geo_path,
    read_geo,
)
from pairtab_api.pool import BrowserPool, ProfileBusy, Slot, SlotState
from pairtab_api.profile_meta import write_profile_label
from pairtab_api.proxy_url import (
    is_valid_profile_name,
    redact_proxy_url,
    validate_proxy_url,
)
from pairtab_api.request_export import build_request_export

if TYPE_CHECKING:
    from pairtab_api.captcha import CaptchaSolver

_LOG = logging.getLogger(__name__)

RecordingPath = Annotated[str, Query(min_length=1)]


def install_error_handlers(app: FastAPI) -> None:
    def handle[E: Exception](
        exc_type: type[E],
        status: Callable[[E], int],
        body: Callable[[E], dict[str, Any]],
    ) -> None:
        async def handler(_request: Request, e: Exception) -> JSONResponse:
            err = cast(E, e)  # registered for exc_type only
            return JSONResponse(body(err), status_code=status(err))

        app.add_exception_handler(exc_type, handler)

    handle(
        DriverError,
        lambda e: e.status,
        lambda e: {"error_code": e.code, "message": e.message},
    )
    handle(
        BrowserFileError,
        lambda e: e.status,
        lambda e: {"error_code": "BAD_FILE", "message": e.message},
    )
    handle(ProfileBusy, lambda e: 409, lambda e: {"detail": str(e)})


def _require_profile_name(name: str | None) -> str:
    raw = (name or "").strip()
    if not is_valid_profile_name(raw):
        raise HTTPException(
            400,
            "invalid profile name (use letters, digits, hyphen, underscore; "
            "1-64 chars, must start with alphanumeric)",
        )
    return raw


def _rent_proxy_args(proxy: str | None) -> tuple[str | None, bool]:
    if proxy is None:
        return None, False
    try:
        checked = validate_proxy_url(proxy)
    except ValueError as e:
        raise HTTPException(400, f"invalid proxy: {e}") from e
    return checked, checked is None


def _split(csv: str | None) -> list[str] | None:
    items = [t.strip() for t in (csv or "").split(",") if t.strip()]
    return items or None


def _rec[T](fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    try:
        return fn(*args, **kwargs)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


_HEALTH_PATHS = frozenset({"/health", "/ready", "/v1/status", "/v1/whoami"})


def tag_routes(router: APIRouter) -> APIRouter:
    # Call before include_router; included routers are not walked.
    for route in router.routes:
        if not isinstance(route, APIRoute):
            continue
        path = route.path
        if path in _HEALTH_PATHS:
            tag = "health"
        elif path.startswith("/v1/recordings"):
            tag = "recordings"
        elif path.startswith("/v1/profiles"):
            tag = "profiles"
        elif path.startswith("/settings"):
            tag = "settings"
        else:
            tag = "browsers"
        route.tags = [tag]
    return router


def _web_url(url: str) -> str:
    # file://, chrome:// and javascript: are refused.
    u = (url or "").strip()
    if u == "about:blank" or u.lower().startswith("data:"):
        return u
    try:
        p = urlsplit(u)
    except ValueError as e:
        raise HTTPException(400, "malformed url") from e
    if p.scheme.lower() not in ("http", "https") or not p.hostname:
        raise HTTPException(400, "url must be http://, https://, data: or about:blank")
    return u


async def _read_capped(file: UploadFile) -> bytes:
    limit = browser_files.MAX_FILE_SIZE
    if file.size is not None and file.size > limit:
        raise HTTPException(413, f"file too large (max {limit} bytes)")
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(1 << 20):
        total += len(chunk)
        if total > limit:
            raise HTTPException(413, f"file too large (max {limit} bytes)")
        chunks.append(chunk)
    return b"".join(chunks)


def _drv(slot: Slot) -> BrowserDriver:
    if slot.driver is None:
        raise DriverError("CHROME_DEAD", "driver not attached", status=503)
    return slot.driver


_NO_STORE = {"Cache-Control": "no-store"}


# A lease lasts at least a second; the pool caps it at max_ttl_seconds.
TTL = Annotated[int | None, Field(gt=0)]
LEASED_BY = Annotated[str | None, Field(max_length=200)]


class RentBody(BaseModel):
    profile: str | None = None
    ttl: TTL = None
    proxy: str | None = None
    # Display-only holder label (e.g. "dashboard", "mcp"). Not auth.
    leased_by: LEASED_BY = None


class ScreenshotBody(BaseModel):
    full_page: bool = False
    boxes: list[dict[str, Any]] = []
    grid: int = 0
    max_width: int = 1600


class SetProxyBody(BaseModel):
    proxy: str | None = None
    ttl: TTL = None


class PatchProfileBody(BaseModel):
    label: str


# Typed text travels in the body, never the URL: query strings land in the
# access log and in proxies' logs, and typed text is often a password.
class PressBody(BaseModel):
    keys: str
    count: int = 1


class TypeBody(BaseModel):
    selector: str
    text: str
    min_delay: float = 0.2
    max_delay: float = 0.5
    click_first: bool = True
    frame: str = ""


class FillBody(BaseModel):
    selector: str
    value: str
    frame: str = ""


class RecordingsBulkDeleteBody(BaseModel):
    paths: list[str]


class RecordingsPruneBody(BaseModel):
    keep: int
    profile: str | None = None


class SetInputFilesBody(BaseModel):
    filename: str
    selector: str | None = None


class GeoBody(BaseModel):
    timezone: str
    latitude: float
    longitude: float
    locale: str = "en-US"
    languages: str | None = None
    city: str | None = ""
    region: str | None = ""
    country_code: str | None = ""
    ip: str | None = ""
    # None: the server picks a network-like accuracy (500-2000 m).
    accuracy: float | None = None


class ReleaseBody(BaseModel):
    lease_id: str | None = None
    browser_id: int | None = None
    force: bool = False
    terminate: bool = False


class ClaimBody(BaseModel):
    ttl: TTL = None
    leased_by: LEASED_BY = None


class EventBus:
    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    async def publish(self, event: dict[str, Any]) -> None:
        event = {**event, "ts": time.time()}
        for q in list(self._subscribers):
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait(event)

    async def subscribe(self) -> AsyncIterator[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=128)
        self._subscribers.add(q)
        try:
            while True:
                yield await q.get()
        finally:
            self._subscribers.discard(q)


class SnapshotCache:
    # Does not bump last_used.

    def __init__(self, cache_seconds: float) -> None:
        self.cache_seconds = cache_seconds
        self._cache: dict[tuple[int, int], tuple[float, bytes]] = {}
        self._inflight: dict[tuple[int, int], asyncio.Future[bytes | None]] = {}

    async def get(self, pool: BrowserPool, browser_id: int, width: int) -> bytes | None:
        key = (browser_id, width)
        cached = self._cache.get(key)
        if cached and (time.time() - cached[0]) < self.cache_seconds:
            return cached[1]
        if key in self._inflight:
            return await self._inflight[key]
        fut: asyncio.Future[bytes | None] = asyncio.get_running_loop().create_future()
        self._inflight[key] = fut
        try:
            data = await self._fetch_and_scale(pool, browser_id, width)
            if data is not None:
                self._cache[key] = (time.time(), data)
            fut.set_result(data)
            return data
        except Exception as e:
            fut.set_exception(e)
            raise
        finally:
            self._inflight.pop(key, None)

    async def _fetch_and_scale(
        self, pool: BrowserPool, browser_id: int, width: int
    ) -> bytes | None:
        slot = pool.get(browser_id)
        if (
            not slot
            or slot.driver is None
            or slot.state not in (SlotState.READY, SlotState.LEASED)
        ):
            return None
        try:
            raw = await slot.driver.jpeg()
        except Exception as e:  # noqa: BLE001
            _LOG.debug("snapshot failed for slot %d: %s", browser_id, e)
            return None
        if not raw:
            return None
        try:
            img = Image.open(io.BytesIO(raw))
            if width and width < img.width:
                img = img.resize(
                    (width, int(img.height * width / img.width)),
                    Image.Resampling.LANCZOS,
                )
            out = io.BytesIO()
            img.convert("RGB").save(out, format="JPEG", quality=70)
            return out.getvalue()
        except Exception as e:  # noqa: BLE001
            _LOG.warning("snapshot resize failed: %s", e)
            return raw


def _check_lease(pool: BrowserPool, browser_id: int, request: Request) -> Slot:
    b = pool.get(browser_id)
    if not b:
        raise HTTPException(404, "unknown browser")
    if b.state != SlotState.LEASED:
        raise HTTPException(409, "browser is not leased; rent it first")
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(401, "Authorization: Bearer <lease_id> required")
    token = auth.split(None, 1)[1].strip()
    if not b.lease_id or not hmac.compare_digest(token.encode(), b.lease_id.encode()):
        raise HTTPException(401, "lease does not match this browser")
    if b.revoked:
        raise HTTPException(410, "lease revoked")
    return b


def build_router(
    pool: BrowserPool,
    bus: EventBus,
    cache: SnapshotCache,
    image_tag: str,
    solver: CaptchaSolver | None = None,
) -> APIRouter:
    r = APIRouter()
    B = "/v1/browsers/{browser_id}"

    def leased(browser_id: int, request: Request) -> Slot:
        slot = _check_lease(pool, browser_id, request)
        slot.last_used = time.time()
        return slot

    Leased = Depends(leased)

    def _browser_dict(b: Slot) -> dict[str, Any]:
        leased_now = b.state == SlotState.LEASED
        geo = b.geo
        if geo is None and b.profile:
            geo = read_geo(profile_geo_path(pool.s.profiles_root, b.profile))
        geo_summary = None
        if geo is not None:
            geo_summary = {
                **geo.summary(),
                "proxy_geo_stale": geo_proxy_stale(geo, b.proxy),
            }
        return {
            "id": b.id,
            "container_name": b.container_name,
            "profile": b.profile,
            "proxy": redact_proxy_url(b.proxy),
            "geo": geo_summary,
            "state": b.state.value,
            "leased": leased_now,
            "leased_by": b.leased_by if leased_now else None,
            "expires_at": b.expires_at if leased_now else None,
            "ttl": b.ttl if leased_now else None,
            "revoked": b.revoked,
            "created_at": b.created_at,
            "last_used": b.last_used,
            "base": f"/v1/browsers/{b.id}",
            "snapshot_url": f"/v1/browsers/{b.id}/snapshot.jpg",
            "attention": b.attention,
            "connection_path": connection_path_for_slot(b),
        }

    def _lease_dict(b: Slot, **extra: Any) -> dict[str, Any]:
        return {**_browser_dict(b), "lease_id": b.lease_id or None, **extra}

    def _fleet() -> dict[str, Any]:
        return {
            "browsers": [_browser_dict(b) for b in pool.list_browsers()],
            "pool": pool.stats(),
        }

    @r.get("/health", tags=["health"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @r.get("/ready", tags=["health"], response_model=None)
    async def ready() -> dict[str, Any] | JSONResponse:
        try:
            ok = pool.client.ping()
        except Exception as e:  # noqa: BLE001
            return JSONResponse({"ready": False, "error": str(e)}, status_code=503)
        try:
            pool.client.images.get(image_tag)
            image_present = True
        except Exception:  # noqa: BLE001
            image_present = False
        if not (ok and image_present):
            return JSONResponse(
                {
                    "ready": False,
                    "docker": ok,
                    "image_present": image_present,
                    "image": image_tag,
                },
                status_code=503,
            )
        return {"ready": True, "docker": True, "image_present": True}

    @r.get("/v1/status")
    async def status() -> dict[str, Any]:
        captcha: dict[str, Any] = {
            "enabled": solver is not None,
            "key_present": solver is not None,
        }
        if solver is not None:
            now = time.time()
            captcha.update(
                provider=type(solver).__name__,
                enabled_kinds=sorted(getattr(solver, "enabled_kinds", [])),
                solves_last_minute=sum(
                    1 for t in getattr(solver, "_solve_times", []) if now - t < 60
                ),
                max_solves_per_minute=getattr(solver, "_max_per_minute", None),
            )
        return {"pool": pool.stats(), "captcha": captcha}

    @r.post("/v1/rent", tags=["browsers"])
    async def rent(body: RentBody, request: Request) -> dict[str, Any]:
        profile = (
            _require_profile_name(body.profile) if body.profile is not None else None
        )
        proxy_arg, clear_proxy = _rent_proxy_args(body.proxy)
        try:
            b = await pool.rent(
                profile=profile,
                ttl=body.ttl,
                proxy=proxy_arg,
                clear_proxy=clear_proxy,
                leased_by=holder_label(request, body.leased_by),
            )
        except ProfileBusy:
            raise
        except Exception as e:
            _LOG.exception("rent failed")
            raise HTTPException(500, "rent failed; see the orchestrator log") from e
        return _lease_dict(b)

    @r.post(B + "/claim")
    async def claim(
        browser_id: int, request: Request, body: ClaimBody | None = None
    ) -> dict[str, Any]:
        body = body or ClaimBody()
        try:
            b = await pool.claim(
                browser_id,
                ttl=body.ttl,
                leased_by=holder_label(request, body.leased_by),
            )
        except KeyError:
            raise HTTPException(404, "unknown browser") from None
        return _lease_dict(b)

    @r.post("/v1/release")
    async def release(request: Request) -> dict[str, Any]:
        # navigator.sendBeacon() sends text/plain, so parse JSON regardless of content type.
        raw = await request.body()
        try:
            body = ReleaseBody(**(json.loads(raw) if raw else {}))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            raise HTTPException(400, "release body must be JSON") from e
        except ValidationError as e:
            raise HTTPException(
                422, e.errors(include_input=False, include_url=False)
            ) from e
        if body.lease_id:
            return await pool.release(
                body.lease_id,
                force=body.force,
                terminate=body.terminate,
                browser_id=body.browser_id,
            )
        if body.force and body.browser_id is not None:
            return await pool.release_by_browser(
                body.browser_id, force=True, terminate=body.terminate
            )
        raise HTTPException(400, "must provide lease_id, or browser_id with force=true")

    @r.post("/v1/leases/{lease_id}/heartbeat")
    async def heartbeat(lease_id: str) -> dict[str, float]:
        new_expiry = await pool.heartbeat(lease_id)
        if new_expiry is None:
            raise HTTPException(410, "lease expired or revoked")
        return {"expires_at": new_expiry}

    @r.get("/v1/browsers")
    async def list_browsers() -> dict[str, Any]:
        return _fleet()

    @r.get(B + "/snapshot.jpg")
    async def snapshot(browser_id: int, w: Annotated[int, Query()] = 0) -> Response:
        if not pool.get(browser_id):
            raise HTTPException(404, "unknown browser")
        data = await cache.get(pool, browser_id, w)
        if data is None:
            raise HTTPException(503, "snapshot unavailable")
        return Response(
            content=data, media_type="image/jpeg", headers={"Cache-Control": "no-store"}
        )

    @r.get("/v1/events")
    async def events(request: Request) -> StreamingResponse:
        async def gen() -> AsyncIterator[bytes]:
            yield _sse({"type": "snapshot", **_fleet()})
            async for evt in bus.subscribe():
                if await request.is_disconnected():
                    break
                yield _sse(evt)

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
        )

    async def _recycle(
        slot: Slot, *, proxy: str | None, clear_proxy: bool, ttl: int | None
    ) -> dict[str, Any]:
        ttl = ttl or slot.ttl or 7200
        holder = slot.leased_by or None  # release clears it
        await pool.release(slot.lease_id, force=True, terminate=True)
        b = await pool.rent(
            profile=slot.profile,
            proxy=proxy,
            ttl=ttl,
            clear_proxy=clear_proxy,
            leased_by=holder,
        )
        return _lease_dict(b, recycled=True)

    @r.post(B + "/set-proxy")
    async def browser_set_proxy(
        body: SetProxyBody, slot: Slot = Leased
    ) -> dict[str, Any]:
        if not slot.profile:
            raise HTTPException(400, "set-proxy requires a named profile")
        proxy, clear_proxy = _rent_proxy_args(body.proxy)
        return await _recycle(slot, proxy=proxy, clear_proxy=clear_proxy, ttl=body.ttl)

    @r.get("/v1/profiles", tags=["browsers"])
    async def list_profiles(
        label: Annotated[str | None, Query()] = None,
    ) -> dict[str, Any]:
        try:
            return {"profiles": pool.list_profiles(label=label)}
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @r.patch("/v1/profiles/{name}", tags=["browsers"])
    async def patch_profile(name: str, body: PatchProfileBody) -> dict[str, Any]:
        profile = _require_profile_name(name)
        try:
            label = write_profile_label(pool.s.profiles_root, profile, body.label)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        except OSError as e:
            _LOG.exception("writing label for profile %s failed", profile)
            raise HTTPException(500, "could not save the label") from e
        return {"name": profile, "label": label}

    @r.delete("/v1/profiles/{name}", tags=["browsers"])
    async def delete_profile(name: str) -> dict[str, str]:
        profile = _require_profile_name(name)
        path = pool.s.profiles_root / profile
        if not path.is_dir():
            raise HTTPException(404, "profile not found")
        for slot in pool.list_browsers():
            if slot.profile == profile:
                await pool.release_by_browser(slot.id, force=True, terminate=True)
        try:
            await asyncio.to_thread(shutil.rmtree, path)
        except OSError as e:
            _LOG.exception("deleting profile %s failed", profile)
            raise HTTPException(500, "could not delete the profile") from e
        return {"status": "deleted", "profile": profile}

    def _files_payload(slot: Slot) -> dict[str, Any]:
        chooser = slot.driver.chooser_status() if slot.driver is not None else {}
        return {
            "files": browser_files.list_files(slot.user_data_dir),
            "chooser_pending": bool(chooser.get("chooser_pending")),
        }

    async def _sync_chooser(slot: Slot, names: list[str]) -> None:
        if slot.driver is None:
            return
        try:
            await slot.driver.sync_file_chooser_intercept(
                names, intercept=False if not names else None
            )
        except Exception as e:  # noqa: BLE001
            _LOG.debug("file chooser sync failed for browser %d: %s", slot.id, e)

    async def _files_reply(slot: Slot, **extra: Any) -> dict[str, Any]:
        payload = _files_payload(slot)
        await _sync_chooser(slot, [f["name"] for f in payload["files"]])
        return {**payload, **extra}

    @r.post(B + "/files")
    async def browser_files_upload(
        file: Annotated[UploadFile, File()], slot: Slot = Leased
    ) -> dict[str, Any]:
        written = browser_files.write_file(
            slot.user_data_dir, file.filename or "upload", await _read_capped(file)
        )
        return await _files_reply(slot, uploaded=written)

    @r.get(B + "/files")
    async def browser_files_list(slot: Slot = Leased) -> dict[str, Any]:
        return await _files_reply(slot)

    @r.delete(B + "/files/{name}")
    async def browser_files_delete(name: str, slot: Slot = Leased) -> dict[str, Any]:
        browser_files.delete_file(slot.user_data_dir, name)
        return await _files_reply(slot)

    @r.post(B + "/set-input-files")
    async def browser_set_input_files(
        body: SetInputFilesBody, slot: Slot = Leased
    ) -> dict[str, Any]:
        drv = _drv(slot)
        names = [f["name"] for f in _files_payload(slot)["files"]]
        await drv.sync_file_chooser_intercept(names, intercept=None)
        return await drv.set_input_files(filename=body.filename, selector=body.selector)

    @r.post(B + "/load")
    async def browser_load(
        url: str,
        timeout: int = 30,
        land: str = "path",
        slot: Slot = Leased,
    ) -> dict[str, Any]:
        return await _drv(slot).load(url=_web_url(url), timeout=timeout, land=land)

    @r.post(B + "/scroll")
    async def browser_scroll(
        amount: str = "page",
        px: int | None = None,
        slot: Slot = Leased,
    ) -> dict[str, Any]:
        return await _drv(slot).scroll(amount=amount, px=px)

    @r.post(B + "/click")
    async def browser_click(
        selector: str = "",
        text: str = "",
        frame: str = "",
        x: float | None = None,
        y: float | None = None,
        speed: str = "normal",
        button: str = "left",
        click_count: int = 1,
        slot: Slot = Leased,
    ) -> dict[str, Any]:
        return await _drv(slot).pointer_action(
            selector=selector,
            text=text,
            frame=frame,
            x=x,
            y=y,
            action="click",
            speed=speed,
            button=button,
            click_count=click_count,
        )

    @r.post(B + "/mouse")
    async def browser_mouse(
        action: str,
        selector: str = "",
        text: str = "",
        frame: str = "",
        x: float | None = None,
        y: float | None = None,
        to_selector: str = "",
        to_text: str = "",
        to_frame: str = "",
        to_x: float | None = None,
        to_y: float | None = None,
        dx: float | None = None,
        dy: float | None = None,
        button: str = "left",
        speed: str = "human",
        slot: Slot = Leased,
    ) -> dict[str, Any]:
        drv = _drv(slot)
        if action == "hover":
            return await drv.pointer_action(
                selector=selector,
                text=text,
                frame=frame,
                x=x,
                y=y,
                action="hover",
                speed=speed,
            )
        if action == "drag":
            return await drv.drag_action(
                selector=selector,
                text=text,
                frame=frame,
                x=x,
                y=y,
                to_selector=to_selector,
                to_text=to_text,
                to_frame=to_frame,
                to_x=to_x,
                to_y=to_y,
                dx=dx,
                dy=dy,
                speed=speed,
                button=button,
            )
        return await drv.mouse_action(action, x=x, y=y, button=button, speed=speed)

    @r.post(B + "/press")
    async def browser_press(body: PressBody, slot: Slot = Leased) -> dict[str, Any]:
        return await _drv(slot).press(keys=body.keys, count=body.count)

    @r.post(B + "/type")
    async def browser_type(body: TypeBody, slot: Slot = Leased) -> dict[str, Any]:
        return await _drv(slot).type(
            selector=body.selector,
            text=body.text,
            min_delay=body.min_delay,
            max_delay=body.max_delay,
            click_first=body.click_first,
            frame=body.frame,
        )

    @r.post(B + "/fill")
    async def browser_fill(body: FillBody, slot: Slot = Leased) -> dict[str, Any]:
        return await _drv(slot).fill(
            selector=body.selector, value=body.value, frame=body.frame
        )

    @r.post(B + "/eval")
    async def browser_eval(js: str, slot: Slot = Leased) -> dict[str, Any]:
        return await _drv(slot).eval(js=js)

    @r.get(B + "/title")
    async def browser_title(slot: Slot = Leased) -> dict[str, Any]:
        return await _drv(slot).title()

    @r.get(B + "/content")
    async def browser_content(slot: Slot = Leased) -> dict[str, Any]:
        return await _drv(slot).content()

    @r.get(B + "/current-url")
    async def browser_current_url(slot: Slot = Leased) -> dict[str, Any]:
        return await _drv(slot).current_url()

    @r.get(B + "/viewport")
    async def browser_viewport(slot: Slot = Leased) -> dict[str, Any]:
        return await _drv(slot).viewport_info()

    @r.post(B + "/screenshot")
    async def browser_screenshot(
        body: ScreenshotBody | None = None,
        slot: Slot = Leased,
    ) -> dict[str, Any]:
        b = body or ScreenshotBody()
        return await _drv(slot).screenshot(
            full_page=b.full_page,
            boxes=b.boxes,
            grid=b.grid,
            max_width=b.max_width,
        )

    @r.post(B + "/solve-block")
    async def browser_solve_block(slot: Slot = Leased) -> dict[str, Any]:
        return await _drv(slot).solve_block()

    def _geo_reply(geo: GeoInfo, slot: Slot) -> dict[str, Any]:
        return {
            "status": "ok",
            "geo": {
                **geo.summary(),
                "proxy_geo_stale": geo_proxy_stale(geo, slot.proxy),
            },
        }

    @r.put(B + "/geo")
    async def browser_set_geo(body: GeoBody, slot: Slot = Leased) -> dict[str, Any]:
        if not slot.profile:
            raise HTTPException(
                400, "geo can only be saved on a named profile (not anonymous)"
            )
        try:
            geo = geo_from_fields(
                timezone=body.timezone,
                latitude=body.latitude,
                longitude=body.longitude,
                locale=body.locale,
                languages=body.languages or "",
                city=body.city or "",
                region=body.region or "",
                country_code=body.country_code or "",
                ip=body.ip or "",
                accuracy=body.accuracy,
                proxy=slot.proxy,
            )
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return _geo_reply(await pool.set_profile_geo(slot, geo), slot)

    @r.post(B + "/geo/detect")
    async def browser_detect_geo(
        timeout: Annotated[int, Query(ge=5, le=180)] = 60, slot: Slot = Leased
    ) -> dict[str, Any]:
        geo = await _drv(slot).detect_browserleaks_geo(
            proxy=slot.proxy, timeout=float(timeout)
        )
        return _geo_reply(geo, slot)

    def _session_recorder(slot: Slot) -> sb.SessionRecorder:
        return _drv(slot).session_recorder(profile=slot.profile, browser_id=slot.id)

    async def _stop_network(slot: Slot) -> dict[str, Any]:
        result = await _session_recorder(slot).stop_network(
            proxy=slot.proxy,
            profiles_root=pool.s.profiles_root,
            dest_rel=slot.recording_dir,
        )
        saved = result.get("autosaved")
        if saved and saved.get("relative"):
            slot.recording_dir = str(saved["relative"])
        return result

    @r.post(B + "/network/start")
    async def browser_network_start(slot: Slot = Leased) -> dict[str, Any]:
        drv = _drv(slot)
        if not drv._network_buffer().enabled:
            sb.forget_visit_tape(slot=slot)  # idle to running starts a new tape
        return await drv.network_start()

    @r.get(B + "/network/status")
    async def browser_network_status(
        browser_id: int, request: Request
    ) -> dict[str, Any]:
        # epoch changes when Chrome is replaced. Does not bump last_used.
        slot = _check_lease(pool, browser_id, request)
        drv = _drv(slot)
        buf = getattr(drv, "_network", None)
        return {
            "capturing": drv._network_capturing(),
            "entries": len(buf._entries) if buf is not None else 0,
            "epoch": f"{slot.created_at:.3f}:{id(drv):x}",
            "created_at": slot.created_at,
        }

    @r.post(B + "/network/stop")
    async def browser_network_stop(slot: Slot = Leased) -> dict[str, Any]:
        _drv(slot)
        return await _stop_network(slot)

    @r.post(B + "/network/clear")
    async def browser_network_clear(slot: Slot = Leased) -> dict[str, Any]:
        drv = _drv(slot)
        sb.forget_visit_tape(slot=slot)
        return await drv.network_clear()

    @r.get(B + "/network")
    async def browser_network_list(
        url_contains: str | None = None,
        text_contains: str | None = None,
        text_side: str | None = None,
        text_in: str | None = None,
        method: str | None = None,
        resource_types: Annotated[
            str | None,
            Query(description="Comma-separated CDP types (e.g. Document,XHR)"),
        ] = None,
        exclude_resource_types: Annotated[
            str | None, Query(description="Comma-separated CDP types to omit")
        ] = None,
        html: Annotated[
            int | None,
            Query(description="1: only Document navigations or HTML responses"),
        ] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        slot: Slot = Leased,
    ) -> dict[str, Any]:
        return await _drv(slot).network_list(
            url_contains=url_contains,
            text_contains=text_contains,
            text_side=text_side,
            text_in=text_in,
            method=method,
            resource_types=_split(resource_types),
            exclude_resource_types=_split(exclude_resource_types),
            html_only=bool(html),
            limit=limit,
        )

    @r.get(B + "/network/screenshot")
    async def browser_network_screenshot(
        request_id: str | None = None,
        kind: Annotated[str, Query(pattern="^(viewport|full)$")] = "viewport",
        slot: Slot = Leased,
    ) -> Response:
        data = _drv(slot).network_screenshot_bytes(request_id, kind=kind)
        if not data:
            raise HTTPException(404, "screenshot not found")
        return Response(
            content=data,
            media_type=sb.SCREENSHOT_MEDIA.get(kind, "image/jpeg"),
            headers=_NO_STORE,
        )

    @r.get(B + "/network/{request_id}")
    async def browser_network_get(
        request_id: str, slot: Slot = Leased
    ) -> dict[str, Any]:
        return await _drv(slot).network_get(request_id)

    @r.get(B + "/network/{request_id}/export")
    async def browser_network_export(
        request_id: str, slot: Slot = Leased
    ) -> dict[str, Any]:
        drv = _drv(slot)
        detail = await drv.network_get(request_id)
        try:
            jar = (await drv.cookies()).get("cookies") or []
        except DriverError:
            jar = []  # still usable without the jar
        return build_request_export(
            detail,
            proxy=slot.proxy,
            profile=slot.profile,
            browser_id=slot.id,
            cookies=jar,
        )

    @r.get(B + "/session-export")
    async def browser_session_export(slot: Slot = Leased) -> dict[str, Any]:
        from pairtab_api.session_export import build_session_export

        raw = await _drv(slot).cookies()
        return build_session_export(
            raw.get("cookies") or [],
            slot.proxy,
            profile=slot.profile,
            browser_id=slot.id,
        )

    @r.post(B + "/session-bundle/save")
    async def browser_session_bundle_save(slot: Slot = Leased) -> dict[str, Any]:
        _drv(slot)
        info = await sb.persist_visit_tape(slot, pool, skip_clean_only_with_tape=True)
        if info is None:
            raise RuntimeError("persist_visit_tape returned nothing")
        return {
            "path": str(info["path"]),
            "relative": str(info.get("relative") or info["path"]),
            "snapshot_id": info.get("snapshot_id"),
            "at": time.time(),
        }

    @r.post(B + "/recording/start", response_model=None)
    async def browser_recording_start(
        slot: Slot = Leased,
    ) -> dict[str, Any] | JSONResponse:
        _drv(slot)
        info = await pool.start_recording(slot)
        if not info:
            return JSONResponse(
                {"error_code": "NOT_SAVED", "message": "tape folder was not written"},
                status_code=500,
            )
        return {
            "recording": True,
            "path": str(info.get("path") or ""),
            "relative": info.get("relative"),
            "snapshot_id": info.get("snapshot_id"),
            "at": time.time(),
        }

    tag_routes(r)
    r.include_router(tag_routes(_recordings_router()))
    return r


def _recordings_router() -> APIRouter:
    r = APIRouter(prefix="/v1/recordings")

    @r.get("")
    async def recordings_list(
        profile: str | None = None,
        limit: Annotated[int, Query(ge=1, le=1000)] = 200,
        order: Annotated[str, Query(pattern="^(newest|size)$")] = "newest",
    ) -> dict[str, Any]:
        rows = sb.list_recordings(profile=profile, limit=limit, order=order)
        return {
            "recordings": rows,
            "count": len(rows),
            "order": order,
            "usage": sb.recordings_usage(profile=profile),
        }

    @r.delete("")
    async def recordings_delete(path: RecordingPath) -> dict[str, Any]:
        return _rec(sb.delete_recording, path)

    @r.post("/bulk-delete")
    async def recordings_bulk_delete(body: RecordingsBulkDeleteBody) -> dict[str, Any]:
        paths = [p for p in body.paths if p.strip()]
        if not paths:
            raise HTTPException(400, "paths required")
        return sb.bulk_delete_recordings(paths)

    @r.post("/prune")
    async def recordings_prune(body: RecordingsPruneBody) -> dict[str, Any]:
        if body.keep < 0:
            raise HTTPException(400, "keep must be >= 0")
        return sb.prune_recordings_keep(body.keep, profile=body.profile or None)

    @r.get("/detail")
    async def recordings_detail(path: RecordingPath) -> dict[str, Any]:
        return _rec(sb.load_recording_summary, path)

    @r.get("/screenshot")
    async def recordings_screenshot(
        path: RecordingPath,
        request_id: str | None = None,
        kind: Annotated[str, Query(pattern="^(viewport|full)$")] = "viewport",
    ) -> Response:
        data, media = _rec(
            sb.load_recording_screenshot, path, request_id=request_id, kind=kind
        )
        return Response(content=data, media_type=media, headers=_NO_STORE)

    @r.get("/session-export")
    async def recordings_session_export(path: RecordingPath) -> dict[str, Any]:
        return _rec(sb.recording_session_export, path)

    @r.get("/network/search")
    async def recordings_network_search(
        path: RecordingPath,
        text_contains: Annotated[str, Query(min_length=1)],
        text_side: str | None = None,
        text_in: str | None = None,
    ) -> dict[str, Any]:
        ids, match_in = _rec(
            sb.matching_recording_search,
            path,
            text_contains,
            text_side=text_side or "all",
            text_in=text_in or "all",
        )
        return {"request_ids": ids, "count": len(ids), "match_in": match_in}

    @r.get("/network")
    async def recordings_network_get(
        path: RecordingPath, request_id: Annotated[str, Query(min_length=1)]
    ) -> dict[str, Any]:
        return _rec(sb.load_network_entry, path, request_id)

    @r.get("/network/body")
    async def recordings_network_body(
        path: RecordingPath, request_id: Annotated[str, Query(min_length=1)]
    ) -> Response:
        got = sb.image_bytes_from_entry(_rec(sb.load_network_entry, path, request_id))
        if not got:
            raise HTTPException(404, "image body not found")
        return Response(
            content=got[0], media_type=got[1], headers={"Cache-Control": "no-store"}
        )

    @r.get("/export")
    async def recordings_network_export(
        path: RecordingPath, request_id: Annotated[str, Query(min_length=1)]
    ) -> dict[str, Any]:
        detail = _rec(sb.load_network_entry, path, request_id)
        sess = _rec(sb.load_session_doc, path)
        return build_request_export(
            detail,
            proxy=sess.get("proxy"),
            profile=sess.get("profile"),
            browser_id=sess.get("browser_id"),
            cookies=_rec(sb.load_session_jar, path),
        )

    @r.get("/har")
    async def recordings_har(path: RecordingPath) -> dict[str, Any]:
        from pairtab_api.har import build_har

        dest = _rec(sb.resolve_recording_dir, path)
        reqs = _rec(sb._load_requests, dest, path)
        return build_har(reqs, comment=f"Pairtab recording {path}")

    return r


def _sse(event: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(event)}\n\n".encode()
