# Opt-in via PAIRTAB_E2E=1. Rents browsers on the running stack.

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

BASE_URL = os.environ.get("PAIRTAB_URL", "http://127.0.0.1:9100").rstrip("/")
PAGE = "data:text/html,<title>pairtab-e2e</title><p>hello</p>"

pytestmark = pytest.mark.skipif(
    os.environ.get("PAIRTAB_E2E") != "1",
    reason="set PAIRTAB_E2E=1 to run against a live stack",
)


@pytest.fixture
def client() -> Iterator[httpx.Client]:
    token = os.environ.get("PAIRTAB_API_TOKEN", "")
    headers = {"X-Pairtab-Token": token} if token else {}
    with httpx.Client(base_url=BASE_URL, timeout=120.0, headers=headers) as c:
        try:
            ready = c.get("/ready")
        except httpx.HTTPError as e:
            pytest.skip(f"no Pairtab API at {BASE_URL}: {e}")
        if ready.status_code != 200:
            pytest.skip(f"Pairtab API at {BASE_URL} is not ready: {ready.text}")
        yield c


def _rent(client: httpx.Client, **body: Any) -> tuple[dict[str, Any], dict[str, str]]:
    r = client.post("/v1/rent", json={"ttl": 300, "leased_by": "e2e", **body})
    assert r.status_code == 200, r.text
    info = r.json()
    return info, {"Authorization": f"Bearer {info['lease_id']}"}


def _release(client: httpx.Client, info: dict[str, Any]) -> None:
    client.post("/v1/release", json={"lease_id": info["lease_id"], "terminate": True})


def test_rent_load_eval_record_release(client: httpx.Client) -> None:
    info, auth = _rent(client)
    base = info["base"]
    try:
        r = client.post(f"{base}/network/start", headers=auth)
        assert r.status_code == 200, r.text

        r = client.post(
            f"{base}/load", params={"url": PAGE, "timeout": 30}, headers=auth
        )
        assert r.status_code == 200, r.text
        r = client.post(f"{base}/eval", params={"js": "document.title"}, headers=auth)
        assert r.json()["result"] == "pairtab-e2e"

        status = client.get(f"{base}/network/status", headers=auth).json()
        assert status["capturing"] is True
        r = client.post(f"{base}/network/stop", headers=auth)
        assert r.status_code == 200, r.text

        r = client.get("/v1/recordings")
        assert r.status_code == 200, r.text

        r = client.post(f"/v1/leases/{info['lease_id']}/heartbeat")
        assert r.json()["expires_at"] > time.time()
    finally:
        _release(client, info)
    assert info["id"] not in [
        b["id"] for b in client.get("/v1/browsers").json()["browsers"]
    ]


def test_every_browser_goes_through_mitm(client: httpx.Client) -> None:
    info = client.post("/v1/rent", json={"ttl": 60}).json()
    try:
        assert [h["role"] for h in info["connection_path"]["hops"]][:2] == [
            "browser",
            "mitm",
        ]
    finally:
        _release(client, info)


def test_bad_requests_are_rejected(client: httpx.Client) -> None:
    assert client.post("/v1/rent", json={"profile": "../etc"}).status_code == 400
    assert client.post("/v1/release", json={}).status_code == 400
    assert client.get("/v1/browsers/99999/title").status_code == 404
