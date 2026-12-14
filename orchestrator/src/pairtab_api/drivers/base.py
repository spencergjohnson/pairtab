from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from pairtab_api.fingerprint_profile import FingerprintInfo
from pairtab_api.geo_lookup import GeoInfo

# Selector, else src/title/name/id. Resolves iframe_ref.
FRAME_FIND_FN = r"""function(f) {
  var el = null;
  try { el = document.querySelector(f); } catch (e) {}
  if (el && /^(IFRAME|FRAME)$/.test(el.tagName)) return el;
  var all = document.querySelectorAll('iframe,frame'), fallback = null;
  for (var i = 0; i < all.length; i++) {
    var x = all[i];
    var hay = [x.src, x.title, x.name, x.id].join(' ');
    if (hay.indexOf(f) < 0) continue;
    var r = x.getBoundingClientRect();
    if (r.width > 1 && r.height > 1) return x;
    fallback = fallback || x;
  }
  return fallback;
}"""

MODIFIER_KEYS = ("Alt", "Control", "Meta", "Shift")
NAMED_KEYS = (
    "Enter",
    "Tab",
    "Escape",
    "Backspace",
    "Delete",
    "ArrowUp",
    "ArrowDown",
    "ArrowLeft",
    "ArrowRight",
    "Home",
    "End",
    "PageUp",
    "PageDown",
)


class DriverGone(Exception):
    pass


class ScriptError(Exception):
    pass


class NoPage(Exception):
    pass


@dataclass(frozen=True)
class Frame:
    ref: str
    url: str


@dataclass
class PageEvent:
    kind: str
    url: str = ""


@dataclass(frozen=True)
class StagedFile:
    host_path: str  # on the orchestrator (for drivers that send the bytes)
    browser_path: str  # inside the browser container (CDP passes the path)


class FileChooser(Protocol):
    async def set_files(self, files: list[StagedFile]) -> None: ...


PageHandler = Callable[[PageEvent], None]
ChooserHandler = Callable[[FileChooser], Awaitable[None]]


class Driver(Protocol):
    name: str
    # xdotool --name pattern for the browser window in the slot's X display.
    window_name: str

    async def connect(self) -> None: ...
    async def close(self) -> None: ...
    async def quit(self) -> None: ...
    async def alive(self) -> bool: ...
    async def version(self) -> str: ...

    async def pages(self) -> list[Frame]: ...
    @property
    def page(self) -> str: ...
    def use_page(self, ref: str) -> None: ...
    async def goto(self, url: str) -> None: ...
    async def reload(self) -> None: ...
    async def bring_to_front(self) -> None: ...

    async def evaluate(
        self, js: str, frame: str | None = None, timeout: float = 30.0
    ) -> Any: ...
    async def frames(self) -> list[Frame]: ...
    async def iframe_ref(self, selector: str) -> str | None: ...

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
    ) -> None: ...
    async def key_down(self, key: str) -> None: ...
    async def key_up(self, key: str) -> None: ...
    async def insert_text(self, text: str) -> None: ...

    async def screenshot(self, full: bool = False) -> bytes: ...
    async def cookies(self) -> list[dict[str, Any]]: ...
    def on_page_event(self, handler: PageHandler | None) -> None: ...
    async def set_input_files(
        self, element_js: str, files: list[StagedFile]
    ) -> bool: ...
    async def intercept_file_chooser(self, handler: ChooserHandler | None) -> None: ...

    async def apply_identity(
        self, geo: GeoInfo | None, fp: FingerprintInfo | None
    ) -> None: ...
