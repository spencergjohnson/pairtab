from __future__ import annotations

import contextlib
import importlib.metadata
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import docker

    from pairtab_api.config import Settings

_PIN_CONTAINER = "pairtab-browser-pin"
_CHROME_BIN = "google-chrome-stable"

# "Google Chrome 151.0.7922.108" / "Chromium 120.0.6099.109"
_CHROME_VER_RE = re.compile(
    r"(?:Google Chrome|Chromium)\s+(\d+(?:\.\d+){1,3})",
    re.IGNORECASE,
)


def parse_chrome_version(raw: str | bytes | None) -> str | None:
    if raw is None:
        return None
    text = (
        raw.decode("utf-8", errors="replace")
        if isinstance(raw, (bytes, bytearray))
        else str(raw)
    )
    m = _CHROME_VER_RE.search(text)
    return str(m.group(1)) if m else None


def driver_version(name: str) -> str | None:
    from pairtab_api.drivers import BUILTIN

    dist = "pairtab-api" if name in BUILTIN else None
    if dist is None:
        for ep in importlib.metadata.entry_points(group="pairtab.drivers"):
            if ep.name == name and ep.dist is not None:
                return ep.dist.version
        return None
    try:
        return importlib.metadata.version(dist)
    except importlib.metadata.PackageNotFoundError:
        return None


def _docker_client() -> docker.DockerClient:
    import docker

    client: docker.DockerClient = docker.from_env()
    return client


def _chrome_from_pin(client: Any) -> str | None:
    try:
        container = client.containers.get(_PIN_CONTAINER)
        result = container.exec_run([_CHROME_BIN, "--version"])
    except Exception:  # noqa: BLE001
        return None
    code = getattr(result, "exit_code", 1)
    if code not in (0, None):
        return None
    return parse_chrome_version(getattr(result, "output", None))


def _chrome_from_image(client: Any, image_tag: str) -> str | None:
    try:
        out = client.containers.run(
            image_tag,
            command=["--version"],
            entrypoint=_CHROME_BIN,
            remove=True,
            detach=False,
            stdout=True,
            stderr=True,
            network_mode="none",
        )
    except Exception:  # noqa: BLE001
        return None
    return parse_chrome_version(out)


def chrome_version(image_tag: str, *, client: Any | None = None) -> str | None:
    own = client is None
    if own:
        try:
            client = _docker_client()
        except Exception:  # noqa: BLE001
            return None
    try:
        ver = _chrome_from_pin(client)
        if ver:
            return ver
        return _chrome_from_image(client, image_tag)
    finally:
        if own:
            with contextlib.suppress(Exception):
                client.close()


def versions_payload(s: Settings) -> dict[str, str | None]:
    return {
        "chrome_version": chrome_version(s.image_tag),
        "driver": s.browser_driver,
        "driver_version": driver_version(s.browser_driver),
    }
