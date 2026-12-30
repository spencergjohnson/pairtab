from __future__ import annotations

import asyncio
import json
import logging
import socket
import threading
import time
from collections.abc import Awaitable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import docker
import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.testclient import TestClient

from pairtab_api import access_identity as ai
from pairtab_api import reconciler, watchdog
from pairtab_api.config import Settings, exposure_error
from pairtab_api.driver import BrowserDriver, DriverError
from pairtab_api.pool import BrowserPool, ProfileBusy, Slot, SlotState
from pairtab_api.profile_meta import write_profile_label
from pairtab_api.proxy_url import read_profile_proxy


@pytest.fixture(autouse=True)
def fake_docker(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    client = MagicMock(name="docker")
    client.containers.list.return_value = []
    monkeypatch.setattr(
        docker.DockerClient, "from_env", staticmethod(lambda *a, **k: client)
    )
    monkeypatch.setattr(docker, "from_env", lambda *a, **k: client)
    return client


def fake_driver(*_a: Any, **_kw: Any) -> MagicMock:
    d = MagicMock(spec=BrowserDriver)
    d._session_recorder = None
    d._network_buffer.return_value.enabled = False
    d.chooser_status.return_value = {"chooser_pending": False}
    d.title.return_value = {"title": "Example Domain"}
    d.eval.return_value = {"result": 2}
    d.load.return_value = {"url": "https://example.com/", "status": 200}
    return d


@pytest.fixture
def fast_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pairtab_api.pool._port_in_use", lambda *a, **k: False)
    monkeypatch.setattr("pairtab_api.pool.BrowserDriver", fake_driver)
    monkeypatch.setattr(BrowserPool, "_wait_ready", AsyncMock(return_value=True))


def settings(root: Path, **kw: Any) -> Settings:
    return Settings(image_tag="pairtab/browser:test", profiles_root=root, **kw)


def put_slot(
    pool: BrowserPool,
    sid: int,
    *,
    profile: str | None,
    state: SlotState = SlotState.READY,
    idle: float = 0.0,
    driver: Any = None,
) -> Slot:
    then = time.time() - idle
    slot = Slot(
        id=sid,
        container_name=f"pairtab-{sid}",
        display_num=100 + sid,
        cdp_port=9222 + sid,
        vnc_port=6080 + sid,
        profile=profile,
        state=state,
        created_at=then,
        last_used=then,
        driver=driver or fake_driver(),
    )
    pool._slots[sid] = slot
    return slot


@pytest.mark.asyncio
@pytest.mark.usefixtures("fast_spawn")
async def test_rent_reuses_recycles_or_refuses(tmp_path: Path) -> None:
    pool = BrowserPool(settings(tmp_path))

    shop = await pool.rent(profile="shop", proxy="socks5://a.example:1080")
    assert shop.state == SlotState.LEASED and shop.lease_id
    assert read_profile_proxy(tmp_path, "shop") == "socks5://a.example:1080"
    with pytest.raises(ProfileBusy):
        await pool.rent(profile="shop")

    await pool.release(shop.lease_id)
    assert shop.state == SlotState.READY
    again = await pool.rent(profile="shop")
    assert again is shop and again.driver is not None

    old_lease = again.lease_id
    claimed = await pool.claim(shop.id, leased_by="dashboard")
    assert claimed is shop and claimed.lease_id != old_lease
    assert claimed.leased_by == "dashboard"
    assert await pool.heartbeat(old_lease) is None
    assert await pool.heartbeat(claimed.lease_id) is not None
    with pytest.raises(KeyError):
        await pool.claim(99)

    await pool.release(claimed.lease_id)
    moved = await pool.rent(profile="shop", proxy="http://b.example:8080")
    assert moved is not shop and shop.driver is None
    assert moved.proxy == "http://b.example:8080"
    assert [s.profile for s in pool.list_browsers()] == ["shop"]

    anon = await pool.rent()
    assert anon.profile is None and anon.id != moved.id
    assert (await pool.release(anon.lease_id))["terminated"] is True
    assert pool.get(anon.id) is None

    starting = put_slot(pool, 1, profile="slow", state=SlotState.PENDING)
    with pytest.raises(ProfileBusy):
        await pool.rent(profile="slow")
    with pytest.raises(ProfileBusy):
        await pool.claim(starting.id)
    put_slot(pool, 2, profile="other")
    extra = await pool.rent()
    assert extra.id not in {moved.id, 1, 2}
    assert pool.get(extra.id) is extra


@pytest.mark.asyncio
async def test_terminate_survives_hung_driver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = BrowserPool(settings(tmp_path))
    hung = fake_driver()

    async def never_closes() -> None:
        await asyncio.Event().wait()

    hung.close.side_effect = never_closes
    slot = put_slot(pool, 0, profile="shop", driver=hung)
    lease = (await pool.claim(slot.id)).lease_id

    real_wait_for = asyncio.wait_for

    async def short(aw: Awaitable[Any], timeout: float | None = None) -> Any:
        return await real_wait_for(aw, timeout=0.05 if timeout == 8.0 else timeout)

    monkeypatch.setattr("pairtab_api.pool.asyncio.wait_for", short)
    result = await asyncio.wait_for(pool.release(lease, terminate=True), timeout=5)
    assert result["terminated"] is True
    assert pool.get(slot.id) is None and pool.stats()["total"] == 0
    assert await pool.heartbeat(lease) is None


@pytest.mark.asyncio
async def test_reaper_and_watchdog(tmp_path: Path, fake_docker: MagicMock) -> None:
    pool = BrowserPool(settings(tmp_path, pool_idle_seconds=300, watchdog_strikes=2))
    write_profile_label(tmp_path, "bot", "agent")
    human_fresh = put_slot(pool, 0, profile="shop", idle=60)
    human_stale = put_slot(pool, 1, profile="bank", idle=400)
    agent_stale = put_slot(pool, 2, profile="bot", idle=60)
    expired = await pool.claim(put_slot(pool, 3, profile="news").id)
    expired.expires_at = time.time() - 1
    expired_anon = await pool.claim(put_slot(pool, 4, profile=None).id)
    expired_anon.expires_at = time.time() - 1

    await pool._reap_once()
    assert sorted(pool._slots) == [0, 3]
    assert human_fresh.state == SlotState.READY
    assert expired.state == SlotState.READY and not expired.lease_id
    assert human_stale.driver is None and agent_stale.driver is None

    leased = await pool.claim(human_fresh.id)
    drv: Any = leased.driver
    drv._live.side_effect = DriverError("CDP_DISCONNECTED", "gone")
    await watchdog._watchdog_pass(pool, 2, AsyncMock())
    assert leased.state == SlotState.LEASED and leased.unhealthy_strikes == 1
    drv._live.side_effect = None
    await watchdog._watchdog_pass(pool, 2, AsyncMock())
    assert leased.unhealthy_strikes == 0
    drv._live.side_effect = RuntimeError("hung")
    for _ in range(2):
        await watchdog._watchdog_pass(pool, 2, AsyncMock())
    assert leased.state == SlotState.FAILED and leased.revoked
    assert await pool.heartbeat(leased.lease_id) is None

    fake_docker.containers.list.return_value = [
        SimpleNamespace(name=n, id=n) for n in ("pairtab-0", "pairtab-9", "postgres")
    ]
    await reconciler.reconcile_once(pool)
    assert expired.state == SlotState.FAILED
    fake_docker.containers.get.assert_any_call("pairtab-9")

    await pool._reap_once()
    assert pool._slots == {} and pool._lease_index == {}


@pytest.fixture
def api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fast_spawn: None
) -> Iterator[TestClient]:
    monkeypatch.delenv("PAIRTAB_ACCESS_TEAM_DOMAIN", raising=False)
    monkeypatch.delenv("PAIRTAB_ACCESS_AUD", raising=False)
    monkeypatch.setenv("SESSION_RECORDINGS_ROOT", str(tmp_path / "recordings"))
    from pairtab_api import server

    app = server.create_app(settings(tmp_path / "profiles"))
    with TestClient(app) as client:
        yield client


def rent(api: TestClient, **body: Any) -> tuple[int, dict[str, str], dict[str, Any]]:
    r = api.post("/v1/rent", json=body)
    assert r.status_code == 200, r.text
    d = r.json()
    return d["id"], {"Authorization": f"Bearer {d['lease_id']}"}, d


def test_api_lifecycle_and_named_profile(api: TestClient) -> None:
    assert api.get("/ready").json()["ready"] is True

    bid, auth, lease = rent(api, leased_by="mcp")
    base = f"/v1/browsers/{bid}"
    assert lease["leased_by"] == "mcp"
    assert api.get(f"{base}/title", headers=auth).json() == {"title": "Example Domain"}
    assert api.post(f"{base}/eval", params={"js": "1+1"}, headers=auth).json() == {
        "result": 2
    }
    loaded = api.post(
        f"{base}/load", params={"url": "https://example.com/"}, headers=auth
    )
    assert loaded.json()["status"] == 200
    for scheme_url in ("file:///etc/passwd", "chrome://settings", "javascript:1"):
        refused = api.post(f"{base}/load", params={"url": scheme_url}, headers=auth)
        assert refused.status_code == 400
    too_big = api.post(
        f"{base}/files",
        headers=auth,
        files={"file": ("big.bin", b"x" * (16 * 1024 * 1024 + 1))},
    )
    assert too_big.status_code == 413
    hb = api.post(f"/v1/leases/{lease['lease_id']}/heartbeat")
    assert hb.json()["expires_at"] > time.time()

    pool: BrowserPool = cast("FastAPI", api.app).state.pool
    slot = pool.get(bid)
    assert slot is not None
    drv: Any = slot.driver
    drv.title.side_effect = DriverError("EVAL_FAILED", "boom", status=502)
    failed = api.get(f"{base}/title", headers=auth)
    assert (failed.status_code, failed.json()["error_code"]) == (502, "EVAL_FAILED")

    assert api.get(f"{base}/title").status_code == 401
    wrong = {"Authorization": "Bearer nope"}
    assert api.get(f"{base}/title", headers=wrong).status_code == 401
    assert api.get("/v1/browsers/99/title", headers=auth).status_code == 404
    assert api.post("/v1/leases/nope/heartbeat").status_code == 410

    claimed = api.post(f"{base}/claim", json={"leased_by": "dashboard"}).json()
    assert api.get(f"{base}/title", headers=auth).status_code == 401
    fleet = api.get("/v1/browsers").json()
    assert fleet["browsers"][0]["leased_by"] == "dashboard"

    beacon = api.post(
        "/v1/release",
        content=json.dumps({"lease_id": claimed["lease_id"]}),
        headers={"Content-Type": "text/plain"},
    )
    assert beacon.json()["terminated"] is True
    assert api.get("/v1/browsers").json()["browsers"] == []

    bid, auth, shop = rent(api, profile="shop", proxy="socks5://u:p@px.example:1080")
    assert shop["proxy"] == "socks5://px.example:1080"
    assert api.post("/v1/rent", json={"profile": "shop"}).status_code == 409
    for bad in (
        {"profile": "../etc"},
        {"proxy": "http://px.example:8080/?-L=evil"},
        {"proxy": "ftp://px.example:21"},
        {"proxy": "http://px.example"},
    ):
        assert api.post("/v1/rent", json=bad).status_code == 400
    assert api.post("/v1/rent", json={"ttl": -5}).status_code == 422
    assert api.post("/v1/rent", json={"leased_by": "x" * 201}).status_code == 422

    tape = pool.s.profiles_root.parent / "recordings" / "shop" / "tape1"
    tape.mkdir(parents=True)
    for path in (".", "shop", "../profiles", "shop/../.."):
        gone = api.delete("/v1/recordings", params={"path": path})
        assert gone.status_code == 400, path
    assert tape.is_dir()
    geo = api.put(
        f"/v1/browsers/{bid}/geo",
        headers=auth,
        json={
            "timezone": "America/Chicago",
            "latitude": 30.3,
            "longitude": -97.7,
            "city": "Austin",
        },
    )
    assert geo.json()["geo"]["city"] == "Austin"

    api.post("/v1/release", json={"lease_id": shop["lease_id"]})
    again_id, auth, again = rent(api, profile="shop")
    assert again_id == bid and again["geo"]["city"] == "Austin"

    swapped = api.post(
        f"/v1/browsers/{bid}/set-proxy", headers=auth, json={"proxy": "http://p2:8080"}
    ).json()
    assert swapped["recycled"] is True and swapped["proxy"] == "http://p2:8080"
    assert swapped["lease_id"] != again["lease_id"]
    profiles = api.get("/v1/profiles").json()["profiles"]
    assert [(p["name"], p["proxy"]) for p in profiles] == [("shop", "http://p2:8080")]


def test_typed_text_stays_out_of_access_log(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fast_spawn: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Runs the real uvicorn server so the real access log is what gets checked."""
    monkeypatch.delenv("PAIRTAB_ACCESS_TEAM_DOMAIN", raising=False)
    monkeypatch.delenv("PAIRTAB_ACCESS_AUD", raising=False)
    monkeypatch.setenv("SESSION_RECORDINGS_ROOT", str(tmp_path / "recordings"))
    from pairtab_api import server

    app = server.create_app(settings(tmp_path / "profiles"))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    web = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_config=None)
    )
    thread = threading.Thread(target=web.run, daemon=True)
    caplog.set_level(logging.INFO)
    thread.start()
    try:
        for _ in range(200):
            if web.started:
                break
            time.sleep(0.02)
        assert web.started
        with httpx.Client(base_url=f"http://127.0.0.1:{port}") as c:
            lease = c.post("/v1/rent", json={}).json()
            base = f"/v1/browsers/{lease['id']}"
            auth = {"Authorization": f"Bearer {lease['lease_id']}"}
            slot = app.state.pool.get(lease["id"])
            drv: Any = slot.driver
            for name in ("type", "fill", "press"):
                getattr(drv, name).return_value = {"ok": True}

            typed = {"selector": "#pw", "text": "s3cret-typed"}
            assert c.post(f"{base}/type", json=typed, headers=auth).json()["ok"]
            filled = {"selector": "#pw", "value": "s3cret-filled"}
            assert c.post(f"{base}/fill", json=filled, headers=auth).json()["ok"]
            pressed = {"keys": "s3cret-keys"}
            assert c.post(f"{base}/press", json=pressed, headers=auth).json()["ok"]
            assert drv.type.call_args.kwargs["text"] == "s3cret-typed"
            assert drv.fill.call_args.kwargs["value"] == "s3cret-filled"
            assert drv.press.call_args.kwargs["keys"] == "s3cret-keys"

            # Old clients put it in the URL: refused, and still kept out of the log.
            old = {"selector": "#pw", "text": "s3cret-old", "frame": ""}
            assert c.post(f"{base}/type", params=old, headers=auth).status_code == 422
            for path, q in (("fill", "value"), ("press", "keys")):
                r = c.post(f"{base}/{path}", params={q: "s3cret-old"}, headers=auth)
                assert r.status_code == 422
            c.get("/v1/profiles", params={"token": "s3cret-token"})
    finally:
        web.should_exit = True
        thread.join(timeout=10)

    # Everything the server logged; httpx here is the test's own client.
    logged = [(r.name, r.getMessage()) for r in caplog.records if r.name != "httpx"]
    access = [msg for name, msg in logged if name == "uvicorn.access"]
    assert any(f"{base}/type" in line for line in access), access
    assert any("text=***" in line for line in access), access
    assert [line for _, line in logged if "s3cret" in line] == []


def test_access_gate_jwt(monkeypatch: pytest.MonkeyPatch) -> None:
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    cfg = ai.AccessConfig.from_env(
        {
            "PAIRTAB_ACCESS_TEAM_DOMAIN": "https://acme.cloudflareaccess.com/",
            "PAIRTAB_ACCESS_AUD": "aud-123",
        }
    )
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    stranger = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(
        jwt.PyJWKClient,
        "get_signing_key_from_jwt",
        lambda self, token: SimpleNamespace(key=key.public_key()),
    )
    app = FastAPI()
    ai.install(app, cfg=cfg)

    @app.get("/health")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/v1/rent")
    async def rent(request: Request) -> dict[str, Any]:
        return {"holder": ai.holder_label(request, "dashboard")}

    client = TestClient(app)
    now = int(time.time())
    claims = {
        "email": "pat@example.com",
        "aud": ["aud-123"],
        "iss": "https://acme.cloudflareaccess.com",
        "iat": now,
        "exp": now + 600,
    }

    def edge(token: str | None = None, **extra: str) -> dict[str, str]:
        headers = {"X-Pairtab-Edge": "1", **extra}
        if token is not None:
            headers["Cf-Access-Jwt-Assertion"] = token
        return headers

    def signed(k: rsa.RSAPrivateKey = key, **over: Any) -> str:
        return jwt.encode({**claims, **over}, k, algorithm="RS256")

    ok = client.post("/v1/rent", headers=edge(signed()))
    assert ok.json() == {"holder": "pat@example.com · dashboard"}
    who = client.get("/v1/whoami", headers=edge(signed())).json()
    assert who == {
        "user": "pat@example.com",
        "access_enforced": True,
        "token_required": False,
    }

    for headers in (
        edge(),
        edge(**{"Cf-Access-Authenticated-User-Email": "boss@example.com"}),
        edge(signed(k=stranger)),
        edge(signed(exp=now - 60)),
        edge(signed(aud=["other-app"])),
        edge(signed(iss="https://evil.cloudflareaccess.com")),
        {"Cf-Access-Jwt-Assertion": "forged"},
    ):
        assert client.get("/v1/whoami", headers=headers).status_code == 401

    assert client.get("/health", headers=edge()).status_code == 200
    assert client.post("/v1/rent").json() == {"holder": "dashboard"}

    gated = FastAPI()
    ai.install(gated, cfg=cfg, api_token="s3cret")

    @gated.get("/health")
    async def gated_health() -> dict[str, bool]:
        return {"ok": True}

    @gated.websocket("/ws")
    async def ws(socket: WebSocket) -> None:
        await socket.accept()
        await socket.send_text(socket.state.user)
        await socket.close()

    tc = TestClient(gated)
    assert tc.get("/health").status_code == 200
    for bad in ({}, {"X-Pairtab-Token": "wrong"}, {"Authorization": "Bearer lease"}):
        assert tc.get("/v1/whoami", headers=bad).status_code == 401
    for good in (
        {"X-Pairtab-Token": "s3cret"},
        {"Authorization": "Bearer s3cret"},
        edge(signed()),
    ):
        assert tc.get("/v1/whoami", headers=good).status_code == 200
    assert tc.get("/v1/whoami?token=s3cret").json()["token_required"] is True
    with pytest.raises(WebSocketDisconnect) as closed, tc.websocket_connect("/ws"):
        pass
    assert closed.value.code == 4401
    with tc.websocket_connect("/ws?token=s3cret") as socket:
        assert socket.receive_text() == ai.LOCAL_USER

    def problem(**kw: Any) -> str | None:
        kw.setdefault("dashboard_origin", "https://pairtab.example")
        s = Settings(**kw)
        return exposure_error(s, access_enabled=False)

    assert problem(host="127.0.0.1") is None
    assert problem(host="0.0.0.0") is not None
    assert problem(host="0.0.0.0", api_token="t") is None
    assert problem(host="0.0.0.0", api_token="t", dashboard_origin="*") is not None
    wide_open = Settings(host="::", dashboard_origin="*")
    assert exposure_error(wide_open, access_enabled=True) is not None
