# Container path is /profile/data/pairtab-uploads/<name>.

from __future__ import annotations

from pathlib import Path
from typing import Any

UPLOADS_DIRNAME = "pairtab-uploads"
CONTAINER_UPLOADS = f"/profile/data/{UPLOADS_DIRNAME}"
MAX_FILE_SIZE = 16 * 1024 * 1024


class BrowserFileError(ValueError):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


def sanitize_filename(name: str) -> str:
    raw = (name or "").strip().replace("\\", "/")
    raw = raw.split("/")[-1].replace("\x00", "")
    if raw in ("", ".", ".."):
        raise BrowserFileError("invalid filename")
    cleaned = "".join(c if (c.isalnum() or c in ".-_ ") else "_" for c in raw)
    cleaned = cleaned.strip(" .")
    if not cleaned or cleaned in (".", ".."):
        raise BrowserFileError("invalid filename")
    if len(cleaned) > 180:
        if "." in cleaned:
            stem, ext = cleaned.rsplit(".", 1)
            cleaned = f"{stem[:160]}.{ext[:20]}"
        else:
            cleaned = cleaned[:180]
    return cleaned


def uploads_dir(user_data_dir: str | Path) -> Path:
    root = Path(user_data_dir)
    if not str(root):
        raise BrowserFileError("browser has no profile data dir", 503)
    dest = root / UPLOADS_DIRNAME
    dest.mkdir(parents=True, exist_ok=True)
    return dest


def container_path(name: str) -> str:
    return f"{CONTAINER_UPLOADS}/{sanitize_filename(name)}"


def list_files(user_data_dir: str | Path) -> list[dict[str, Any]]:
    dest = uploads_dir(user_data_dir)
    out: list[dict[str, Any]] = []
    for path in sorted(dest.iterdir(), key=lambda p: p.name.lower()):
        if not path.is_file():
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        out.append({"name": path.name, "size": size})
    return out


def write_file(
    user_data_dir: str | Path,
    filename: str,
    data: bytes,
) -> dict[str, Any]:
    if data is None:
        raise BrowserFileError("empty upload body")
    if len(data) > MAX_FILE_SIZE:
        raise BrowserFileError(
            f"file too large (max {MAX_FILE_SIZE} bytes)",
            413,
        )
    name = sanitize_filename(filename)
    dest = uploads_dir(user_data_dir) / name
    dest.write_bytes(data)
    return {"name": name, "size": len(data)}


def delete_file(user_data_dir: str | Path, filename: str) -> dict[str, Any]:
    name = sanitize_filename(filename)
    dest = uploads_dir(user_data_dir) / name
    if dest.is_file():
        dest.unlink()
    return {"deleted": name}


def ensure_staged(user_data_dir: str | Path, filename: str) -> Path:
    name = sanitize_filename(filename)
    dest = uploads_dir(user_data_dir) / name
    if dest.is_file() and dest.stat().st_size > 0:
        return dest
    raise BrowserFileError(f"staged file not found: {name}", 404)
