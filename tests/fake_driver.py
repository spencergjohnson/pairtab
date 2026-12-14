from __future__ import annotations

import asyncio
import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from PIL import Image

from pairtab_api.driver import FIND_FN, HIT_FN, BrowserDriver
from pairtab_api.drivers import Frame, PageEvent, StagedFile
from pairtab_api.drivers.base import ChooserHandler, PageHandler
from pairtab_api.fingerprint_profile import FingerprintInfo
from pairtab_api.geo_lookup import GeoInfo


def jpeg(
    w: int = 320, h: int = 200, color: tuple[int, int, int] = (240, 240, 240)
) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="JPEG")
    return buf.getvalue()


def write_flows(path: Path | str, *rows: dict[str, Any]) -> None:
    with open(path, "a", encoding="utf-8") as fh:
        fh.writelines(
            json.dumps({"method": "GET", "status": 200, **row}) + "\n" for row in rows
        )


class FakeDriver:
    name = "fake"
    window_name = "Fake"

    def __init__(
        self,
        *,
        pages: list[Frame] | None = None,
        frames: list[Frame] | None = None,
        script: Callable[[str, str | None], Any] | None = None,
        element_y: float = 300.0,
    ) -> None:
        self.pages_list = pages or [Frame("p:T1", "https://example.com/")]
        self.page_ref = self.pages_list[0].ref
        self.frames_list = frames or []
        self.script = script
        self.element_y = element_y
        self.is_alive = True
        self.connects = 0
        self.mouse_events: list[dict[str, Any]] = []
        self.keys: list[tuple[str, str]] = []
        self.identity: list[tuple[GeoInfo | None, FingerprintInfo | None]] = []
        self.cookie_jar: list[dict[str, Any]] = []
        self.page_handler: PageHandler | None = None

    async def connect(self) -> None:
        self.connects += 1
        self.is_alive = True

    async def close(self) -> None:
        self.is_alive = False

    async def quit(self) -> None:
        self.is_alive = False

    async def alive(self) -> bool:
        return self.is_alive

    async def version(self) -> str:
        return "Fake/1.0"

    async def pages(self) -> list[Frame]:
        return list(self.pages_list)

    @property
    def page(self) -> str:
        return self.page_ref

    def use_page(self, ref: str) -> None:
        self.page_ref = ref

    async def goto(self, url: str) -> None:
        return None

    async def reload(self) -> None:
        return None

    async def bring_to_front(self) -> None:
        return None

    async def evaluate(
        self, js: str, frame: str | None = None, timeout: float = 30.0
    ) -> Any:
        if self.script is not None:
            out = self.script(js, frame)
            if asyncio.iscoroutine(out):
                out = await asyncio.wait_for(out, timeout)
            return out
        return self.model(js)

    def model(self, js: str) -> Any:
        if js.startswith(f"({FIND_FN})"):
            box = {"x": 100, "y": self.element_y, "w": 120, "h": 40}
            return json.dumps(
                {"found": True, **box, "vw": 1280, "vh": 800, "tag": "button"}
            )
        if js.startswith(f"({HIT_FN})"):
            return json.dumps({"tag": "button"})
        if "innerWidth" in js:
            return json.dumps([1280, 800])
        return None

    async def frames(self) -> list[Frame]:
        return list(self.frames_list)

    async def iframe_ref(self, selector: str) -> str | None:
        return self.frames_list[0].ref if self.frames_list else None

    async def mouse(
        self,
        type_: str,
        x: float,
        y: float,
        *,
        button: str = "none",
        buttons: int = 0,
        click_count: int | None = None,
        delta_x: float | None = None,
        delta_y: float | None = None,
    ) -> None:
        if type_ == "mouseWheel":
            self.element_y -= delta_y or 0
        # Whole CSS pixels, as CdpDriver sends them.
        self.mouse_events.append(
            {
                "type": type_,
                "x": float(round(x)),
                "y": float(round(y)),
                "buttons": buttons,
            }
        )

    async def key_down(self, key: str) -> None:
        self.keys.append(("down", key))

    async def key_up(self, key: str) -> None:
        self.keys.append(("up", key))

    async def insert_text(self, text: str) -> None:
        return None

    async def screenshot(self, full: bool = False) -> bytes:
        return jpeg()

    async def cookies(self) -> list[dict[str, Any]]:
        return list(self.cookie_jar)

    def on_page_event(self, handler: PageHandler | None) -> None:
        self.page_handler = handler

    async def set_input_files(self, element_js: str, files: list[StagedFile]) -> bool:
        return False

    async def intercept_file_chooser(self, handler: ChooserHandler | None) -> None:
        return None

    async def apply_identity(
        self, geo: GeoInfo | None, fp: FingerprintInfo | None
    ) -> None:
        self.identity.append((geo, fp))

    def emit_page(self, kind: str, url: str = "https://example.com/") -> None:
        if self.page_handler is not None:
            self.page_handler(PageEvent(kind, url))


def slot_driver(
    fake: FakeDriver | None = None, *, flows: Path | None = None
) -> BrowserDriver:
    drv = BrowserDriver(
        slot_id=1,
        container_name="pairtab-1",
        port=9222,
        display_num=101,
        docker_client=MagicMock(),
        flows_path=flows,
    )
    fake = fake or FakeDriver()
    drv.d = fake
    fake.on_page_event(drv._on_page_event)
    drv._connected = True
    return drv
