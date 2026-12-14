from __future__ import annotations

import asyncio
import logging
import re
import threading

import docker
import docker.errors

_LOG = logging.getLogger(__name__)
_CONTAINER_LOG = logging.getLogger("pairtab_api.container")

_NAME_RE = re.compile(r"^pairtab-(\d+)$")

# Tail a little existing output; do not replay the whole log.
_TAIL_LINES = 20

_NOISE_PATTERNS: list[re.Pattern[str]] = [
    re.compile(p)
    for p in [
        # Chrome D-Bus errors; the containers have no D-Bus daemon.
        r"ERROR:dbus/",
        r"Failed to connect to (the bus|socket /run/dbus)",
        r"org\.freedesktop\.DBus",
        r"Failed to call method: org\.freedesktop",
        # Google Cloud Messaging stale endpoint.
        r"DEPRECATED_ENDPOINT",
        # TensorFlow Lite delegate initialisation (routine, not an error).
        r"Created TensorFlow Lite XNNPACK delegate",
        # VNC / noVNC boot chatter.
        r"WebSocket server settings:",
        r"proxying from :\d+ to",
        r"Web root:",
        r"No SSL/TLS support",
        r"Listen on :\d+",
        # Chrome startup argument dump.
        r"--remote-allow-origins",
        r"--no-first-run",
        r"--disable-",
        r"--no-sandbox",
        r"--remote-debugging",
        r"--user-data-dir",
        r"--homepage=about:blank",
        r"--no-pings",
        r"--password-store",
        r"enabling autodiscover targets",
        r"detected root usage",
        r"executable\s*:",
        r"arguments:",
        # X11 / VNC teardown noise (logged on every container stop).
        r"X connection to .* broken",
        r"ComparingUpdateTracker:",
        r"pixels in / \d+ pixels out",
        r"\(1:-nan ratio\)",
        r"^In exit$",
        # VNC encoder stats (high volume).
        r"EncodeManager:",
        r"\bSolid:\s+\d",
        r"\bBitmap RLE:\s+\d",
        r"\bIndexed RLE:\s+\d",
        r"\bFull Colour:\s+\d",
        r"\bTight\s*(\(JPEG\))?:\s+\d",
        r"\bTotal:\s+\d",
        r"\d+ (B|KiB|MiB) \(1:",  # ratio lines: "128 KiB (1:4.2 ratio)"
        r"Framebuffer updates:",
        # VNC connection chatter.
        r"Connections:\s+(Accepted|Closed):",
        r"\bSConnection:",
        r"\bVNCSConnST:",
        r"Plain non-SSL",
        r"Path: '/websockify'",
        r"connecting to:\s+127\.0\.0\.1",
        r"Socket:\s+Failed to flush",
        # VNC / window manager boot banners.
        r"\[VNC\]\s+(Starting|Stopping|Started|Stopped)",
        r"\[WM\]\s+(Starting|Stopping|Started|Stopped)",
        r"\[VNC-Web\]\s+(Starting|Stopping|Started|Stopped)",
        r"\[Monitor\]\s+(Starting|Stopping|Started|Stopped)",
        # X11 initialisation.
        r"\[mi\] mieq:",
        r"Could not find any render nodes",
        r"Failed to initialize DRI3",
        r"vncext:",
        # Blank lines and pure whitespace.
        r"^\s*$",
    ]
]


def _is_noise(line: str) -> bool:
    return any(p.search(line) for p in _NOISE_PATTERNS)


class LogCollector:
    def __init__(
        self,
        docker_client: docker.DockerClient,
        container_filter: bool = True,
        extra_drop_patterns: list[str] | None = None,
    ) -> None:
        self._client = docker_client
        self._followers: dict[str, threading.Thread] = {}
        self._stop_event = threading.Event()
        self._container_filter = container_filter
        if extra_drop_patterns:
            self._extra = [re.compile(p) for p in extra_drop_patterns]
        else:
            self._extra = []

    def _should_drop(self, line: str) -> bool:
        if not self._container_filter:
            return False
        if _is_noise(line):
            return True
        return any(p.search(line) for p in self._extra)

    async def run_loop(self, poll_interval: float = 3.0) -> None:
        _LOG.info("LogCollector started (poll_interval=%.1fs)", poll_interval)
        try:
            while True:
                await asyncio.sleep(poll_interval)
                if self._stop_event.is_set():
                    break
                try:
                    await asyncio.to_thread(self._sync_followers)
                except Exception as exc:  # noqa: BLE001
                    _LOG.debug("LogCollector sync error: %s", exc)
        except asyncio.CancelledError:
            pass
        finally:
            self._stop_event.set()
            _LOG.info("LogCollector stopped")

    def stop(self) -> None:
        self._stop_event.set()

    def _sync_followers(self) -> None:
        # Drop dead followers so a respawned container is followed again.
        dead = [name for name, t in self._followers.items() if not t.is_alive()]
        for name in dead:
            self._followers.pop(name, None)
            _LOG.debug("LogCollector: follower for %s exited", name)

        try:
            containers = self._client.containers.list(filters={"name": "pairtab-"})
        except docker.errors.DockerException as exc:
            _LOG.debug("LogCollector: docker list error: %s", exc)
            return

        for container in containers:
            name: str = container.name or ""
            if not _NAME_RE.match(name):
                continue
            if name in self._followers:
                continue
            thread = threading.Thread(
                target=self._follow,
                args=(name,),
                name=f"logcollector-{name}",
                daemon=True,
            )
            thread.start()
            self._followers[name] = thread
            _LOG.info("LogCollector: attached to %s", name)

    def _follow(self, container_name: str) -> None:
        try:
            container = self._client.containers.get(container_name)
        except docker.errors.NotFound:
            _LOG.debug("LogCollector: %s vanished before attach", container_name)
            return
        except docker.errors.DockerException as exc:
            _LOG.debug("LogCollector: cannot get %s: %s", container_name, exc)
            return

        try:
            stream = container.logs(
                stream=True,
                follow=True,
                tail=_TAIL_LINES,
                timestamps=False,
            )
            for chunk in stream:
                if self._stop_event.is_set():
                    break
                # docker-py yields bytes; each chunk may contain multiple lines.
                text = chunk.decode("utf-8", errors="replace")
                for line in text.splitlines():
                    line = line.strip()
                    if line and not self._should_drop(line):
                        _CONTAINER_LOG.info("[%s] %s", container_name, line)
        except Exception as exc:  # noqa: BLE001
            # Container removed or stream closed: expected.
            _LOG.debug("LogCollector: follow ended for %s (%s)", container_name, exc)
