from __future__ import annotations

import asyncio
import base64
import logging
import os
import re
import shutil
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote_to_bytes

from pairtab_api.jsonfile import read_json, write_json

_LOG = logging.getLogger(__name__)

BUNDLE_VERSION = 1
LIST_SUMMARY_VERSION = 1
_LIST_SUMMARY_NAME = "summary.json"
_SIDECAR_SKIP = frozenset({"relative", "path", "version"})
_TS_FORMAT = "%Y-%m-%dT%H-%M-%SZ"
SCREENSHOT_MEDIA = {"viewport": "image/jpeg", "full": "image/jpeg"}
_SHOT_SUFFIX = {"viewport": ".viewport.jpg", "full": ".full.jpg"}


def recordings_root() -> Path:
    raw = (os.environ.get("SESSION_RECORDINGS_ROOT") or "").strip()
    return Path(raw or "session_recordings").resolve()


_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9:_.-]{1,128}")


def _base(root: Path | None) -> Path:
    return (root or recordings_root()).resolve()


def _profile_key(profile: str | None) -> str:
    name = (profile or "").strip() or "anonymous"
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in name)[:80]


def dir_size_bytes(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path, followlinks=False):
        for name in files:
            fp = Path(root) / name
            try:
                if not fp.is_symlink():
                    total += fp.stat().st_size
            except OSError:
                continue
    return total


def resolve_recording_dir(recording_dir: str, *, root: Path | None = None) -> Path:
    # Exactly two levels under the root; rejects .. and symlinks out.
    base = _base(root)
    path = (base / recording_dir).resolve()  # an absolute recording_dir replaces base
    if not path.is_relative_to(base) or len(path.relative_to(base).parts) != 2:
        raise ValueError("recording path must be <profile>/<recording>")
    if not path.is_dir():
        raise FileNotFoundError(f"recording not found: {recording_dir}")
    return path


def _relative_to_root(path: Path, *, root: Path | None = None) -> str:
    try:
        return str(path.resolve().relative_to(_base(root))).replace("\\", "/")
    except ValueError:
        return str(path.resolve())


def _load_manifest(dest: Path) -> dict[str, Any]:
    return read_json(dest / "manifest.json", {})


def _load_requests(dest: Path, recording_dir: str) -> list[dict[str, Any]]:
    net_path = dest / "network.json"
    if not net_path.is_file():
        raise FileNotFoundError(f"network.json missing in {recording_dir}")
    reqs = read_json(net_path, {}).get("requests")
    return [r for r in reqs if isinstance(r, dict)] if isinstance(reqs, list) else []


def _shot_rows(doc: Any) -> list[dict[str, Any]]:
    shots = doc.get("screenshots") if isinstance(doc, dict) else None
    return [r for r in shots if isinstance(r, dict)] if isinstance(shots, list) else []


def _load_screenshots_index(dest: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in _shot_rows(read_json(dest / "screenshots.json")):
        rid = str(row.get("request_id") or "").strip()
        if rid:
            out.append(
                {
                    "request_id": rid,
                    "url": row.get("url") or "",
                    "wall_time": row.get("wall_time"),
                    **{k: row.get(k) for k in _SHOT_SUFFIX},
                    **{f"has_{k}": bool(row.get(k)) for k in _SHOT_SUFFIX},
                }
            )
    return out


def _summary_fields(
    dest: Path, payload: dict[str, Any] | None = None
) -> dict[str, Any]:
    payload = payload or {}
    raw_files = payload.get("files")
    given = raw_files if isinstance(raw_files, dict) else {}

    def doc(name: str) -> dict[str, Any]:
        val = given.get(name)
        return val if isinstance(val, dict) else read_json(dest / name, {})

    man = (
        payload.get("manifest")
        if isinstance(payload.get("manifest"), dict) and payload["manifest"]
        else None
    )
    man = man or _load_manifest(dest)
    sess, net = doc("session.json"), doc("network.json")
    reqs = net.get("requests")
    req_count = len(reqs) if isinstance(reqs, list) else int(net.get("count") or 0)
    shots = _shot_rows(doc("screenshots.json"))
    has = {kind: any(r.get(kind) for r in shots) for kind in _SHOT_SUFFIX}
    cookies = sess.get("cookies")
    return {
        "profile": man.get("profile") or sess.get("profile"),
        "browser_id": man.get("browser_id") or sess.get("browser_id"),
        "created_at": man.get("created_at"),
        "finished_at": None,
        "snapshot_id": man.get("snapshot_id") or payload.get("snapshot_id"),
        "request_count": req_count,
        "cookie_count": len(cookies) if isinstance(cookies, list) else 0,
        "proxy": sess.get("proxy"),
        "bytes": 0,
        "has_screenshot": has["viewport"],
        "has_full_screenshot": has["full"],
    }


def _read_list_summary_file(dest: Path) -> dict[str, Any] | None:
    data = read_json(dest / _LIST_SUMMARY_NAME, {})
    return data if data.get("version") == LIST_SUMMARY_VERSION else None


def _list_bytes(dest: Path) -> int:
    raw = (_read_list_summary_file(dest) or {}).get("bytes")
    if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw >= 0:
        return int(raw)
    return dir_size_bytes(dest)


def _list_row_from_cached(
    dest: Path, data: dict[str, Any], *, root: Path
) -> dict[str, Any]:
    return {
        "relative": _relative_to_root(dest, root=root),
        "path": str(dest),
        **{
            k: data.get(k)
            for k in (
                "profile",
                "browser_id",
                "created_at",
                "finished_at",
                "snapshot_id",
                "proxy",
                "bytes",
            )
        },
        "request_count": int(data.get("request_count") or 0),
        "cookie_count": int(data.get("cookie_count") or 0),
        "has_screenshot": bool(data.get("has_screenshot")),
        "has_full_screenshot": bool(data.get("has_full_screenshot")),
    }


def write_list_summary(
    dest: Path,
    *,
    payload: dict[str, Any] | None = None,
    root: Path | None = None,
    updates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    base = _base(root)
    existing = _read_list_summary_file(dest)
    row = (
        _summary_fields(dest, payload)
        if payload is not None or existing is None
        else dict(existing)
    )
    row.update(updates or {})
    row["bytes"] = dir_size_bytes(dest)
    sidecar = {k: v for k, v in row.items() if k not in _SIDECAR_SKIP}
    sidecar["version"] = LIST_SUMMARY_VERSION
    write_json(dest / _LIST_SUMMARY_NAME, sidecar)
    return _list_row_from_cached(dest, sidecar, root=base)


def _load_list_row(dest: Path, *, root: Path | None = None) -> dict[str, Any]:
    cached = _read_list_summary_file(dest)
    if cached is not None:
        return _list_row_from_cached(dest, cached, root=_base(root))
    return write_list_summary(dest, root=root)


def _profile_dirs(base: Path, profile: str | None = None) -> list[Path]:
    if profile:
        pdir = base / _profile_key(profile)
        return [pdir] if pdir.is_dir() else []
    return [p for p in base.iterdir() if p.is_dir()] if base.is_dir() else []


def _collect_recording_dirs(base: Path, *, profile: str | None = None) -> list[Path]:
    return [
        p for pdir in _profile_dirs(base, profile) for p in pdir.iterdir() if p.is_dir()
    ]


def _recording_newest_key(dest: Path) -> float:
    try:
        return (
            datetime.strptime(dest.name[:20], _TS_FORMAT)
            .replace(tzinfo=UTC)
            .timestamp()
        )
    except ValueError:
        pass
    created = _load_manifest(dest).get("created_at")
    if isinstance(created, (int, float)):
        return float(created)
    try:
        return dest.stat().st_mtime
    except OSError:
        return 0.0


def list_recordings(
    profile: str | None = None,
    *,
    root: Path | None = None,
    limit: int = 200,
    order: str = "newest",
) -> list[dict[str, Any]]:
    base = _base(root)
    dirs = _collect_recording_dirs(base, profile=profile)
    if (order or "").strip().lower() == "size":
        dirs.sort(key=lambda p: (_list_bytes(p), p.name), reverse=True)
    else:
        dirs.sort(key=lambda p: (_recording_newest_key(p), p.name), reverse=True)
    out: list[dict[str, Any]] = []
    for dest in dirs[: max(0, int(limit))]:
        try:
            out.append(_load_list_row(dest, root=base))
        except OSError as e:
            _LOG.warning("skip recording %s: %s", dest, e)
    return out


def recordings_usage(
    *, root: Path | None = None, profile: str | None = None
) -> dict[str, Any]:
    base = _base(root)
    by_profile: dict[str, dict[str, Any]] = {}
    for dest in _collect_recording_dirs(base, profile=profile):
        prof = dest.parent.name
        row = by_profile.setdefault(prof, {"profile": prof, "bytes": 0, "count": 0})
        row["bytes"] += _list_bytes(dest)
        row["count"] += 1
    rows = sorted(by_profile.values(), key=lambda r: r["bytes"], reverse=True)
    return {
        "total_bytes": sum(r["bytes"] for r in rows),
        "count": sum(r["count"] for r in rows),
        "by_profile": rows,
    }


def delete_recording(recording_dir: str, *, root: Path | None = None) -> dict[str, Any]:
    dest = resolve_recording_dir(recording_dir, root=root)
    rel = _relative_to_root(dest, root=root)
    shutil.rmtree(dest)
    return {"deleted": True, "relative": rel}


def bulk_delete_recordings(
    paths: list[str], *, root: Path | None = None
) -> dict[str, Any]:
    deleted: list[str] = []
    errors: list[dict[str, Any]] = []
    for raw in paths:
        rel = str(raw or "").strip()
        if rel:
            try:
                deleted.append(delete_recording(rel, root=root)["relative"])
            except (OSError, ValueError) as e:
                errors.append({"relative": rel, "error": str(e)})
    return {"deleted": deleted, "errors": errors, "deleted_count": len(deleted)}


def prune_recordings_keep(
    keep: int, *, root: Path | None = None, profile: str | None = None
) -> dict[str, Any]:
    keep_n = max(0, int(keep))
    removed = 0
    for pdir in _profile_dirs(_base(root), (profile or "").strip() or None):
        # Folder names start with a UTC timestamp, so name order is age order.
        dirs = sorted((p for p in pdir.iterdir() if p.is_dir()), key=lambda p: p.name)
        for old in dirs[: max(0, len(dirs) - keep_n)]:
            try:
                shutil.rmtree(old)
                removed += 1
            except OSError as e:
                _LOG.warning("Failed to prune %s: %s", old, e)
    return {"keep": keep_n, "removed": removed}


def load_recording_summary(
    recording_dir: str, *, root: Path | None = None
) -> dict[str, Any]:
    from pairtab_api.network_capture import summarize_entry

    dest = resolve_recording_dir(recording_dir, root=root)
    rows = (
        [summarize_entry(e) for e in _load_requests(dest, recording_dir)]
        if (dest / "network.json").is_file()
        else []
    )
    sess = read_json(dest / "session.json", {})
    cookies = sess.get("cookies")
    session_meta = (
        {
            **{
                k: sess.get(k)
                for k in ("profile", "browser_id", "proxy", "proxies", "exported_at")
            },
            "cookie_count": len(cookies) if isinstance(cookies, list) else 0,
        }
        if sess
        else {}
    )
    return {
        **_load_list_row(dest, root=root),
        "manifest": _load_manifest(dest),
        "session": session_meta,
        "network": {"version": 1, "count": len(rows), "requests": rows},
        "screenshots": _load_screenshots_index(dest),
    }


def _with_page_url(entry: dict[str, Any], reqs: list[dict[str, Any]]) -> dict[str, Any]:
    from pairtab_api.network_capture import resolve_page_url_from_siblings

    row = dict(entry)
    if page := resolve_page_url_from_siblings(row, reqs):
        row["page_url"] = page
    return row


def matching_recording_search(
    recording_dir: str,
    text_contains: str,
    *,
    text_side: str = "all",
    text_in: str = "all",
    root: Path | None = None,
) -> tuple[list[str], dict[str, list[str]]]:
    from pairtab_api.network_capture import entry_text_match_hits

    needle = (text_contains or "").strip().lower()
    if not needle:
        return [], {}
    dest = resolve_recording_dir(recording_dir, root=root)
    reqs = _load_requests(dest, recording_dir)
    match_in: dict[str, list[str]] = {}
    for row in (_with_page_url(e, reqs) for e in reqs):
        rid = str(row.get("request_id") or "").strip()
        if rid and (
            hits := entry_text_match_hits(row, needle, side=text_side, field=text_in)
        ):
            match_in[rid] = hits
    return list(match_in), match_in


def load_network_entry(
    recording_dir: str, request_id: str, *, root: Path | None = None
) -> dict[str, Any]:
    dest = resolve_recording_dir(recording_dir, root=root)
    reqs = _load_requests(dest, recording_dir)
    rid = (request_id or "").strip()
    for entry in reqs:
        if str(entry.get("request_id") or "") == rid:
            return _with_page_url(entry, reqs)
    raise FileNotFoundError(f"request not found: {request_id}")


def _image_media_from_magic(raw: bytes) -> str | None:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


def _decode_data_image_url(url: str) -> tuple[bytes, str] | None:
    header, sep, payload = (url or "").strip().partition(",")
    if not sep or not header.lower().startswith("data:"):
        return None
    meta = header[5:]
    media = meta.split(";", 1)[0].strip().lower() or "application/octet-stream"
    if "svg" in media:
        return None
    try:
        raw = (
            base64.b64decode(payload)
            if ";base64" in meta.lower()
            else unquote_to_bytes(payload)
        )
    except ValueError:
        return None
    if media.startswith("image/"):
        return raw, media
    sniffed = _image_media_from_magic(raw)
    return (raw, sniffed) if sniffed else None


def image_bytes_from_entry(entry: dict[str, Any]) -> tuple[bytes, str] | None:
    if from_data := _decode_data_image_url(str(entry.get("url") or "")):
        return from_data
    mime = str(entry.get("mime_type") or "")
    mime_l = mime.lower()
    body = entry.get("response_body")
    if "svg" in mime_l or not isinstance(body, str) or not body:
        return None
    if entry.get("resource_type") != "Image" and not mime_l.startswith("image/"):
        return None
    if entry.get("response_body_base64"):
        try:
            raw = base64.b64decode(body)
        except ValueError:
            return None
        return raw, mime if mime_l.startswith("image/") else (
            _image_media_from_magic(raw) or "application/octet-stream"
        )
    raw = body.encode("latin-1", errors="replace")
    sniffed = _image_media_from_magic(raw)
    return (raw, mime if mime_l.startswith("image/") else sniffed) if sniffed else None


def load_session_doc(recording_dir: str, *, root: Path | None = None) -> dict[str, Any]:
    return read_json(
        resolve_recording_dir(recording_dir, root=root) / "session.json", {}
    )


def load_session_jar(
    recording_dir: str, *, root: Path | None = None
) -> list[dict[str, Any]]:
    cookies = load_session_doc(recording_dir, root=root).get("cookies")
    return (
        [c for c in cookies if isinstance(c, dict)] if isinstance(cookies, list) else []
    )


def recording_session_export(
    recording_dir: str, *, root: Path | None = None
) -> dict[str, Any]:
    from pairtab_api.session_export import build_session_export

    sess = load_session_doc(recording_dir, root=root)
    return build_session_export(
        load_session_jar(recording_dir, root=root),
        sess.get("proxy"),
        profile=sess.get("profile"),
        browser_id=sess.get("browser_id"),
        exported_at=sess.get("exported_at"),
    )


def load_recording_screenshot(
    recording_dir: str,
    *,
    request_id: str | None = None,
    kind: str = "viewport",
    root: Path | None = None,
) -> tuple[bytes, str]:
    dest = resolve_recording_dir(recording_dir, root=root)
    k = str(kind or "").lower()
    kind = "full" if k in ("full", "fullpage", "full_page") else "viewport"
    suffix, media = _SHOT_SUFFIX[kind], SCREENSHOT_MEDIA[kind]
    rid = (request_id or "").strip()
    if rid and not _REQUEST_ID_RE.fullmatch(rid):
        raise ValueError("invalid request_id")
    if rid:
        path = dest / "screenshots" / f"{rid}{suffix}"
        if path.is_file():
            return path.read_bytes(), media
        raise FileNotFoundError(
            f"screenshot not found for request_id={rid} kind={kind}"
        )
    for row in reversed(_shot_rows(read_json(dest / "screenshots.json"))):
        rel = row.get(kind)
        if isinstance(rel, str) and (path := dest / rel).is_file():
            return path.read_bytes(), media
    raise FileNotFoundError("screenshot not found")


async def build_bundle_payload(
    driver: Any,
    *,
    profile: str | None,
    browser_id: int,
    proxy: str | None,
    profiles_root: Path | None = None,
) -> dict[str, Any]:
    from pairtab_api.geo_lookup import profile_geo_path, read_geo
    from pairtab_api.session_export import build_session_export

    jar: list[Any] = []
    try:
        jar = (await driver.cookies()).get("cookies") or []
    except Exception as e:  # noqa: BLE001
        _LOG.warning("tape cookies failed: %s", e)
    session_doc: dict[str, Any] = build_session_export(
        jar, proxy, profile=profile, browser_id=browser_id
    )
    if (
        profile
        and profiles_root
        and (geo := read_geo(profile_geo_path(profiles_root, profile)))
    ):
        session_doc["geo"] = {
            k: getattr(geo, k, None)
            for k in ("ip", "timezone", "locale", "latitude", "longitude")
        }

    buf = driver._network_buffer()
    await buf.ingest()
    entries = await buf.dump_entries()
    shots = buf.dump_screenshots()
    files: dict[str, Any] = {
        "session.json": session_doc,
        "network.json": {"version": 1, "count": len(entries), "requests": entries},
    }
    if shots:
        files["screenshots.json"] = {
            "version": 1,
            "count": len(shots),
            "screenshots": shots,
        }

    snapshot_id = uuid.uuid4().hex
    return {
        "manifest": {
            "version": BUNDLE_VERSION,
            "snapshot_id": snapshot_id,
            "profile": profile,
            "browser_id": browser_id,
            "created_at": time.time(),
            "files": sorted(files),
        },
        "files": files,
        "binaries": dict(buf.iter_screenshot_binaries()),
        "snapshot_id": snapshot_id,
    }


def write_bundle_dir(
    payload: dict[str, Any],
    *,
    profile: str | None,
    browser_id: int,
    root: Path | None = None,
    dest: Path | None = None,
) -> Path:
    base = root or recordings_root()
    if dest is None:
        snap = str(payload.get("snapshot_id") or uuid.uuid4().hex)[:8]
        dest = (
            base
            / _profile_key(profile)
            / f"{datetime.now(UTC).strftime(_TS_FORMAT)}_b{browser_id}_{snap}"
        )
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    if isinstance(payload.get("manifest"), dict):
        write_json(dest / "manifest.json", payload["manifest"])
    for name, data in (payload.get("files") or {}).items():
        write_json(dest / name, data)
    for rel, raw in (payload.get("binaries") or {}).items():
        if isinstance(raw, (bytes, bytearray)):
            path = dest / str(rel)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(bytes(raw))
    write_list_summary(dest, payload=payload, root=base)
    _LOG.info("Wrote session bundle %s", dest)
    return dest


def _bundle_info(dest: Path, snapshot_id: str | None) -> dict[str, Any]:
    return {
        "path": str(dest),
        "snapshot_id": snapshot_id,
        "at": time.time(),
        "relative": _relative_to_root(dest),
    }


def forget_visit_tape(slot: Any = None, recorder: Any = None) -> None:
    if slot is not None:
        slot.recording_dir = None
        if recorder is None and slot.driver is not None:
            recorder = slot.driver._session_recorder
    if recorder is not None:
        recorder._last_autosaved = None


def _resolve_tape_dest(dest_rel: str | None) -> Path | None:
    rel = (dest_rel or "").strip()
    if not rel:
        return None
    try:
        return resolve_recording_dir(rel)
    except (FileNotFoundError, ValueError):
        return None


def _profiles_root(pool: Any) -> Path | None:
    root: Path | None = pool.s.profiles_root if pool is not None else None
    return root


async def persist_visit_tape(
    slot: Any,
    pool: Any = None,
    *,
    dest_rel: str | None = None,
    only_if_dirty: bool = True,
    skip_clean_only_with_tape: bool = False,
) -> dict[str, Any] | None:
    if slot.driver is None:
        return None
    rec = slot.driver.session_recorder(profile=slot.profile, browser_id=slot.id)
    info = await rec.persist(
        dest_rel=slot.recording_dir if dest_rel is None else dest_rel,
        only_if_dirty=only_if_dirty,
        skip_clean_only_with_tape=skip_clean_only_with_tape,
        proxy=slot.proxy,
        profiles_root=_profiles_root(pool),
    )
    if info and info.get("relative"):
        slot.recording_dir = str(info["relative"])
    return info


def stamp_finished(saved: dict[str, Any] | None) -> None:
    dest = _resolve_tape_dest(
        (saved or {}).get("relative") or (saved or {}).get("path")
    )
    if dest is not None:
        try:
            write_list_summary(dest, updates={"finished_at": time.time()})
        except OSError as e:
            _LOG.warning("stamp finished_at failed for %s: %s", dest, e)


async def finish_visit_tape(
    slot: Any,
    pool: Any = None,
    *,
    stop_timeout: float = 15.0,
) -> dict[str, Any] | None:
    # If Stop times out, the buffers are still written.
    if slot.driver is None:
        return None
    rec = slot.driver.session_recorder(profile=slot.profile, browser_id=slot.id)
    saved: dict[str, Any] | None = None
    try:
        res = await asyncio.wait_for(
            rec.stop_network(
                proxy=slot.proxy,
                profiles_root=_profiles_root(pool),
                dest_rel=slot.recording_dir,
            ),
            timeout=stop_timeout,
        )
        saved = res.get("autosaved")
    except Exception as e:  # noqa: BLE001
        _LOG.warning("[browser %s] stop_network on finish failed: %s", slot.id, e)
    if not saved:
        saved = await persist_visit_tape(slot, pool)
        stamp_finished(saved)
    if saved and saved.get("relative"):
        slot.recording_dir = str(saved["relative"])
    return saved


class SessionRecorder:
    def __init__(self, driver: Any, *, profile: str | None, browser_id: int) -> None:
        self.driver = driver
        self.profile = profile
        self.browser_id = browser_id
        self._last_snapshot_id: str | None = None
        self._last_gen = 0
        self._last_autosaved: dict[str, Any] | None = None
        self._lock = asyncio.Lock()

    async def buffers_dirty(self) -> bool:
        buf = self.driver._network_buffer()
        await buf.ingest()
        gen: int = buf.generation()
        return gen != self._last_gen and gen != 0

    async def persist(
        self,
        *,
        dest_rel: str | None = None,
        only_if_dirty: bool = True,
        skip_clean_only_with_tape: bool = False,
        proxy: str | None = None,
        profiles_root: Path | None = None,
    ) -> dict[str, Any] | None:
        async with self._lock:
            last = self._last_autosaved or {}
            resolved = _resolve_tape_dest(dest_rel) or _resolve_tape_dest(
                last.get("relative") or last.get("path")
            )
            man = _load_manifest(resolved) if resolved is not None else {}
            dirty = await self.buffers_dirty()
            if skip_clean_only_with_tape:
                if resolved is not None and not dirty:
                    return self._last_autosaved or _bundle_info(
                        resolved, self._last_snapshot_id
                    )
            elif only_if_dirty and not dirty:
                return self._last_autosaved

            payload = await build_bundle_payload(
                self.driver,
                profile=self.profile,
                browser_id=self.browser_id,
                proxy=proxy,
                profiles_root=profiles_root,
            )
            if man.get("snapshot_id"):
                payload["snapshot_id"] = payload["manifest"]["snapshot_id"] = man[
                    "snapshot_id"
                ]
                if man.get("created_at") is not None:
                    payload["manifest"]["created_at"] = man["created_at"]
            written = write_bundle_dir(
                payload,
                profile=self.profile,
                browser_id=self.browser_id,
                dest=resolved,
            )
            if resolved is not None:
                # A checkpoint, not an end: finished_at is stamped when capture stops.
                write_list_summary(
                    written, payload=payload, updates={"updated_at": time.time()}
                )
            info = _bundle_info(written, payload["snapshot_id"])
            self._last_snapshot_id = payload["snapshot_id"]
            self._last_gen = self.driver._network_buffer().generation()
            self._last_autosaved = info
            return info

    async def stop_network(
        self,
        *,
        proxy: str | None = None,
        profiles_root: Path | None = None,
        dest_rel: str | None = None,
    ) -> dict[str, Any]:
        result = await self.driver.network_stop()
        try:
            saved = await self.persist(
                dest_rel=dest_rel,
                proxy=proxy,
                profiles_root=profiles_root,
            )
            stamp_finished(saved)
            result["autosaved"] = saved
        except Exception as e:  # noqa: BLE001
            # Never raise here, so Stop always returns.
            _LOG.exception("persist after stop failed: %s", e)
            result["autosaved"] = None
            result["autosave_error"] = str(e)
        return result
