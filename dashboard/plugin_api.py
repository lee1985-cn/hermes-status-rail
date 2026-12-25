"""Hermes status rail — backend half.

Mounted at /api/plugins/hermes-status-rail/:
  GET /state                     status snapshot (frontend polling fallback; also
                                 carries the `ui` block when the agent half is newer)
  GET /session-stats             focused session's turns / tool steps / start time
                                 and compaction count: state.db read-only plus the
                                 profile's logs/agent.log* (for the rail's Context card)
  GET /config                    resolved presentation settings (debug / debugging UI)
  GET /assets/<rel path>         avatar media (mp4/jpg/png/svg); plugins cannot import
                                 media, so it is served from here
  GET /health                    self-check: where the state file and media dir are
  GET /sets                      list avatar sets and active/rotate metadata
  POST /sets                     create a new avatar set
  PATCH /sets/{set_id}           rename an avatar set
  DELETE /sets/{set_id}          delete an avatar set and its media
  PUT /sets/active               switch active avatar set
  PUT /sets/rotate               update rotation mode and interval
  PUT /sets/{set_id}/rotate      include/exclude one set from the rotation pool
  POST /sets/{set_id}/media/{state}    upload state video or poster
  DELETE /sets/{set_id}/media/{state}  delete state video or poster
  POST /sample-pack              download + verify the pinned CC0 sample look pack
                                 and install it as a look (only outbound request)
  GET /media/{set_id}/{state}    serve state video or poster from a set
  GET /todos                     pending-task ledger: rows + summary (read-only)
  POST /todos/{tid}/action       done / postpone / drop / undo / detail — via todo_ledger
  POST /todos                    add a ledger row — via todo_ledger

Settings come from plugin.yaml `config_schema` via config.yaml
(`plugins.entries.hermes-status-rail.settings`), with defaults from config.defaults.json.
No personal path is baked into the code.
"""
from __future__ import annotations

import asyncio
import functools
import gzip
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import logging
import math
import os
import re
import secrets
import shutil
import struct
import sys
import threading
import time
import types
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Body, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse

router = APIRouter()
logger = logging.getLogger("hermes.plugins.hermes_status_rail")

PLUGIN_ID = "hermes-status-rail"
_ROOT = Path(__file__).resolve().parents[1]

try:  # resolved per call, so each profile keeps its own snapshot and media
    from hermes_constants import get_hermes_home
except Exception:  # pragma: no cover - older Hermes without hermes_constants
    def get_hermes_home() -> Path:
        return Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))

_FALLBACK = {
    "display_name": "Hermes",
    "tagline": "Hermes",
    "language": "auto",
    "avatar": "builtin",
    "media_dir": "",
    "media_map": {},
    "state_file": "",
    "show_context": True,
    "show_session_stats": True,
    "show_todos": True,
    "show_preview": True,
    "show_plan": True,
    "show_history": True,
}


def _flag(cfg: dict, key: str) -> bool:
    """Bool setting, forgiving: absent → True, strings parsed."""
    value = cfg.get(key, True)
    if isinstance(value, str):
        return value.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(value)


def _version() -> str:
    """plugin.yaml version — shown in the rail footer so a stale copy is visible."""
    try:
        for line in (_ROOT / "plugin.yaml").read_text(encoding="utf-8").splitlines():
            if line.startswith("version:"):
                return line.split(":", 1)[1].strip().strip("\"'")
    except Exception:
        pass
    return ""

_cache: dict = {"at": 0.0, "cfg": None}

STATES = ("idle", "thinking", "working", "creating", "milestone")
# Optional slots: a set may carry its own done / error clip; when it does not,
# the rail falls back to the set's idle clip. They never affect `complete`.
OPTIONAL_STATES = ("done", "error")
ALL_STATES = STATES + OPTIONAL_STATES
SET_ID_RE = r"^[a-z0-9][a-z0-9-]{0,31}$"
VIDEO_EXT = {".mp4", ".webm"}
POSTER_EXT = {".jpg", ".jpeg", ".png", ".webp"}
MAX_VIDEO_BYTES = 80 * 1024 * 1024
MAX_POSTER_BYTES = 8 * 1024 * 1024

_SET_ID_PATTERN = re.compile(SET_ID_RE)
_MEDIA_TYPES = {
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
_ROTATE_MODES = ("interval", "manual")
_UPLOAD_CHUNK_BYTES = 1024 * 1024

# Sample look pack: five 512x512 clips + covers (CC0), shipped as a GitHub
# Release asset so no media lives in the repo (a shallow `hermes plugins
# install` clone stays small). Installing it from the Looks drawer is the
# plugin's only outbound request and it only happens when the user clicks the
# button (POST /sample-pack). The URL is pinned to the tag that published the
# artifact and the bytes must match the sha256 + size below — a replaced,
# truncated or unexpected asset is rejected instead of extracted.
SAMPLE_PACK_URL = (
    "https://github.com/lee1985-cn/hermes-status-rail/releases/download/v0.9.4/"
    "hermes-status-rail-sample-look.zip"
)
SAMPLE_PACK_SHA256 = "c786b20e80fbd20dcfb3852bf95804123f7512cb9f0db1584636389389185b89"
SAMPLE_PACK_BYTES = 431061
# Fixed id so a second install replaces the same look instead of piling up copies.
SAMPLE_PACK_SET_ID = "sample-look"
SAMPLE_PACK_MAX_UNZIPPED = 64 * 1024 * 1024
SAMPLE_PACK_MAX_ENTRIES = 64
SAMPLE_PACK_TIMEOUT = 20.0
_SAMPLE_LOCK = threading.Lock()
# Serializes every write to the sets directory / index.json (the /sets routes
# and the sample pack install) so a reinstall cannot race a delete or an upload.
# A plain Lock, not an RLock: the /sets routes hold it across an await, and a
# reentrant lock would let a second request on the same event loop thread slip
# straight through instead of waiting. Every decorated handler must keep a
# synchronous body (no await inside) so that cannot deadlock.
_SETS_LOCK = threading.Lock()


def _defaults() -> dict:
    cfg = dict(_FALLBACK)
    try:
        data = json.loads((_ROOT / "config.defaults.json").read_text(encoding="utf-8"))
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if v is not None})
    except Exception:
        pass
    return cfg


def _settings() -> dict:
    """Defaults ← config.yaml plugin settings. Cached for a second."""
    now = time.monotonic()
    cached = _cache.get("cfg")
    if cached is not None and now - float(_cache.get("at") or 0) < 1.0:
        return cached
    cfg = _defaults()
    try:
        from hermes_cli.config import load_config_readonly

        entries = ((load_config_readonly() or {}).get("plugins") or {}).get("entries") or {}
        entry = entries.get(PLUGIN_ID) if isinstance(entries, dict) else None
        settings = (entry or {}).get("settings") if isinstance(entry, dict) else None
        if isinstance(settings, dict):
            for key, value in settings.items():
                if key in cfg and value is not None:
                    cfg[key] = value
    except Exception:
        pass
    _cache.update(at=now, cfg=cfg)
    return cfg


def _state_file() -> Path:
    cfg = _settings().get("state_file")
    if isinstance(cfg, str) and cfg.strip():
        return Path(cfg).expanduser()
    return get_hermes_home() / "plugin-data" / PLUGIN_ID / "state.json"


def _assets_dir() -> Path:
    # 1) The agent half resolved it (state.ui.assets_dir) — no config access
    #    needed here, which matters inside the plugin host.
    try:
        data = json.loads(_state_file().read_text(encoding="utf-8"))
        ui = data.get("ui") if isinstance(data, dict) else None
        resolved = ui.get("assets_dir") if isinstance(ui, dict) else None
        if isinstance(resolved, str) and resolved.strip():
            path = Path(resolved).expanduser()
            if path.is_absolute():
                return path
    except Exception:
        pass
    cfg = _settings().get("media_dir")
    if isinstance(cfg, str) and cfg.strip():
        path = Path(cfg).expanduser()
        return path if path.is_absolute() else (_ROOT / path)
    return _ROOT / "assets"


def _language() -> str:
    value = str(_settings().get("language") or "auto").strip().lower()
    if value in ("zh", "en"):
        return value
    try:
        from hermes_cli.config import load_config_readonly

        app_lang = str(((load_config_readonly() or {}).get("display") or {}).get("language") or "").lower()
        if app_lang.startswith("zh") or app_lang.startswith("en"):
            return "zh" if app_lang.startswith("zh") else "en"
    except Exception:
        pass
    env = str(os.environ.get("LC_ALL") or os.environ.get("LANG") or "").lower()
    return "zh" if env.startswith("zh") else "en"


def _legacy_media_base(cfg: dict) -> Path:
    """Base dir for legacy media_map paths, resolved from the given cfg."""
    value = cfg.get("media_dir")
    if isinstance(value, str) and value.strip():
        path = Path(value).expanduser()
        return path if path.is_absolute() else (_ROOT / path)
    return _assets_dir()


def _legacy_media_exists(rel: str, base: Path) -> bool:
    """True when a legacy media path points at a real file under media_dir."""
    try:
        path = Path(str(rel)).expanduser()
        if not path.is_absolute():
            path = base / path
        return path.is_file()
    except Exception:
        return False


def _media_map(cfg: dict, base: Path | None = None) -> dict:
    base = base or _legacy_media_base(cfg)
    override = cfg.get("media_map") if isinstance(cfg.get("media_map"), dict) else {}
    out = {}
    for state in STATES:
        item = override.get(state) if isinstance(override.get(state), dict) else {}
        out[state] = {
            "video": str(item.get("video") or f"videos/{state}.mp4"),
            "poster": str(item.get("poster") or f"posters/{state}.jpg"),
        }
    for state in OPTIONAL_STATES:
        item = override.get(state) if isinstance(override.get(state), dict) else {}
        default_video = f"videos/{state}.mp4"
        default_poster = f"posters/{state}.jpg"
        own_video = item.get("video") or (
            default_video if _legacy_media_exists(default_video, base) else None
        )
        own_poster = item.get("poster") or (
            default_poster if _legacy_media_exists(default_poster, base) else None
        )
        out[state] = {
            "video": str(own_video or out["idle"]["video"]),
            "poster": str(own_poster or out["idle"]["poster"]),
        }
    return out


def _ui(cfg: dict) -> dict:
    name = str(cfg.get("display_name") or _FALLBACK["display_name"]).strip() or _FALLBACK["display_name"]
    avatar = "media" if str(cfg.get("avatar") or "").strip().lower() == "media" else "builtin"
    # A look wins over the legacy media_map: uploading one must take effect
    # without also flipping the avatar setting.
    look = _active_look()
    media = _media_map(cfg)
    set_info = None
    if look:
        avatar = "media"
        sid = look["id"]
        base = f"/api/plugins/{PLUGIN_ID}/media/{sid}/"
        media = {}
        for st in STATES:
            has_v = _find_media_file(sid, st, "video") is not None
            has_p = _find_media_file(sid, st, "poster") is not None
            media[st] = {
                "video": f"{base}{st}?kind=video" if has_v else None,
                "poster": f"{base}{st}?kind=poster" if has_p else None,
            }
        # Optional slots: the set's own clip when it exists, else borrow idle's.
        for st in OPTIONAL_STATES:
            has_v = _find_media_file(sid, st, "video") is not None
            has_p = _find_media_file(sid, st, "poster") is not None
            media[st] = {
                "video": f"{base}{st}?kind=video" if has_v else media["idle"]["video"],
                "poster": f"{base}{st}?kind=poster" if has_p else media["idle"]["poster"],
            }
        set_info = {"id": sid, "name": look.get("name") or sid}
    return {
        "name": name,
        "tagline": str(cfg.get("tagline") or ""),
        "language": _language(),
        "avatar": avatar,
        "assets_dir": str(_assets_dir()),
        "media": media,
        "set": set_info,
        "show": {
            "context": _flag(cfg, "show_context"),
            "stats": _flag(cfg, "show_session_stats"),
            "todos": _flag(cfg, "show_todos"),
            "preview": _flag(cfg, "show_preview"),
            "plan": _flag(cfg, "show_plan"),
            "history": _flag(cfg, "show_history"),
        },
    }


def _media_root() -> Path:
    """Return the avatar-sets root directory under the Hermes home."""
    return get_hermes_home() / "plugin-data" / PLUGIN_ID / "media"


def _safe_media_path(*parts: str) -> Path:
    """Resolve a path under MEDIA_ROOT and reject escapes with 403."""
    root = _media_root().resolve()
    target = root.joinpath(*parts).resolve()
    if target == root or not target.is_relative_to(root):
        raise HTTPException(status_code=403, detail="outside media root")
    return target


def _validate_set_id(set_id: str) -> str:
    """Validate set_id against SET_ID_RE or raise 400."""
    if not isinstance(set_id, str) or not _SET_ID_PATTERN.fullmatch(set_id):
        raise HTTPException(status_code=400, detail="bad set id")
    return set_id


def _validate_media_params(set_id: str, state: str, kind: str) -> tuple[str, str, str]:
    """Validate set_id, state, and kind parameters or raise 400."""
    _validate_set_id(set_id)
    if state not in ALL_STATES:
        raise HTTPException(status_code=400, detail="bad state")
    if kind not in ("video", "poster"):
        raise HTTPException(status_code=400, detail="bad kind")
    return set_id, state, kind


def _default_index() -> dict:
    """Return a clean empty index structure."""
    return {
        "version": 1,
        "active": None,
        "rotate": {"mode": "manual", "every_min": 360},
        "rotate_exclude": [],
        "sets": [],
    }


def _clamp_every_min(value: object, fallback: int = 360) -> int:
    """Clamp rotation interval minutes to 1..10080."""
    if isinstance(value, bool):
        return fallback
    try:
        parsed = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return fallback
    return max(1, min(10080, parsed))


def _rotation_pool(index: dict) -> list[dict]:
    """Sets that take part in auto rotation (everything not excluded)."""
    excluded = {sid for sid in (index.get("rotate_exclude") or []) if isinstance(sid, str)}
    return [item for item in (index.get("sets") or []) if item.get("id") not in excluded]


def _active_look() -> dict | None:
    """Which look to render. Auto-rotate (interval) beats the stored active.

    Only the rotation pool takes turns: a look the user excluded is skipped and
    never rendered by the clock. An empty pool falls back to the stored active.
    """
    index = _load_index()
    sets = index.get("sets") or []
    if not sets:
        return None
    rotate = index.get("rotate") or {}
    pool = _rotation_pool(index)
    if rotate.get("mode") == "interval" and pool:
        if len(pool) == 1:
            return pool[0]
        every = _clamp_every_min(rotate.get("every_min"), 360)
        return pool[int(time.time() // (every * 60)) % len(pool)]
    active = index.get("active")
    for item in sets:
        if item.get("id") == active:
            return item
    return sets[0]


def _load_index() -> dict:
    """Load index.json safely; return empty defaults if missing or corrupt."""
    path = _media_root() / "index.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return _default_index()
    if not isinstance(raw, dict) or not isinstance(raw.get("sets"), list):
        return _default_index()

    raw_rotate = raw.get("rotate") if isinstance(raw.get("rotate"), dict) else {}
    mode = raw_rotate.get("mode") if raw_rotate.get("mode") in _ROTATE_MODES else "manual"
    every_min = _clamp_every_min(raw_rotate.get("every_min"), 360)

    sets: list[dict] = []
    seen_ids: set[str] = set()
    for item in raw["sets"]:
        if not isinstance(item, dict):
            continue
        sid = item.get("id")
        if not isinstance(sid, str) or not _SET_ID_PATTERN.fullmatch(sid) or sid in seen_ids:
            continue
        seen_ids.add(sid)
        sets.append(
            {
                "id": sid,
                "name": str(item.get("name") or sid),
                "created": str(item.get("created") or ""),
            }
        )

    active = raw.get("active")
    if not isinstance(active, str) or active not in seen_ids:
        active = None

    raw_exclude = raw.get("rotate_exclude")
    rotate_exclude: list[str] = []
    if isinstance(raw_exclude, list):
        for sid in raw_exclude:
            if isinstance(sid, str) and sid in seen_ids and sid not in rotate_exclude:
                rotate_exclude.append(sid)

    return {
        "version": 1,
        "active": active,
        "rotate": {"mode": mode, "every_min": every_min},
        "rotate_exclude": rotate_exclude,
        "sets": sets,
    }


def _save_index(data: dict) -> None:
    """Atomically write index.json via index.json.tmp and os.replace."""
    root = _media_root()
    root.mkdir(parents=True, exist_ok=True)
    tmp = root / "index.json.tmp"
    target = root / "index.json"
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def _find_set(index: dict, set_id: str) -> dict:
    """Return the set metadata dict or raise 404."""
    for item in index["sets"]:
        if item["id"] == set_id:
            return item
    raise HTTPException(status_code=404, detail="unknown set")


def _kind_extensions(kind: str) -> set[str]:
    """Return allowed extensions for video or poster."""
    return VIDEO_EXT if kind == "video" else POSTER_EXT


def _kind_rel_parts(set_id: str, kind: str) -> tuple[str, ...]:
    """Return path components relative to MEDIA_ROOT for a set's video or poster dir."""
    return ("sets", set_id) if kind == "video" else ("sets", set_id, "posters")


def _find_media_file(set_id: str, state: str, kind: str) -> tuple[Path, str, str] | None:
    """Locate an existing media file for (set_id, state, kind) on disk."""
    rel_parts = _kind_rel_parts(set_id, kind)
    for ext in sorted(_kind_extensions(kind)):
        candidate = _safe_media_path(*rel_parts, f"{state}{ext}")
        if candidate.is_file():
            rel_name = f"{state}{ext}" if kind == "video" else f"posters/{state}{ext}"
            return candidate, ext, rel_name
    return None


def _scan_set_states(set_id: str) -> tuple[dict, bool]:
    """Inspect disk files for every state of a set and compute completeness.

    `complete` only counts the five required states; done / error are optional
    and are reported alongside them so the panel can offer their upload rows.
    """
    states: dict[str, dict[str, str | None]] = {}
    complete = True
    for st in ALL_STATES:
        video = _find_media_file(set_id, st, "video")
        poster = _find_media_file(set_id, st, "poster")
        video_rel = video[2] if video else None
        poster_rel = poster[2] if poster else None
        if st in STATES and video_rel is None:
            complete = False
        states[st] = {"video": video_rel, "poster": poster_rel}
    return states, complete


_SAMPLE_DEADLINE_ATTR = "_sample_pack_deadline"


class _DiscardedBody:
    """Stand-in for a 3xx response body the redirect handler throws away.

    The stdlib handler drains it with `fp.read()` "so the connection can be
    reused", but urllib opens a fresh connection per request anyway — and
    draining is a free slot for a trickling server to hold the request well
    past the deadline. Closing without reading is enough.
    """

    def __init__(self, fp) -> None:
        self._fp = fp

    def read(self, n: int = -1) -> bytes:
        return b""

    def close(self) -> None:
        self._fp.close()


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow redirects only to https, all hops sharing one deadline.

    GitHub 302s release assets to objects.githubusercontent.com; a downgrade
    to http/ftp is refused (and the rejected response body closed right away).
    Each hop only gets what is left of the whole request's deadline — the
    stdlib handler would hand every hop a fresh socket timeout — and the
    discarded 3xx body is read with a bound.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme.lower() != "https":
            if fp is not None:
                fp.close()
            raise urllib.error.HTTPError(
                newurl, code, "redirect to non-https blocked", headers, None
            )
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        # The stdlib builds a fresh Request and copies nothing custom: without
        # this the deadline would be lost after the first hop and every later
        # hop would get a full-length socket timeout again.
        deadline = getattr(req, _SAMPLE_DEADLINE_ATTR, None)
        if new is not None and deadline is not None:
            setattr(new, _SAMPLE_DEADLINE_ATTR, deadline)
        return new

    def http_error_302(self, req, fp, code, msg, headers):
        deadline = getattr(req, _SAMPLE_DEADLINE_ATTR, None)
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if fp is not None:
                    fp.close()
                raise TimeoutError("sample pack download deadline exceeded")
            req.timeout = remaining
        body = _DiscardedBody(fp) if fp is not None else None
        return super().http_error_302(req, body, code, msg, headers)

    # The stdlib class aliases 301/303/307/308 to its own http_error_302 at
    # class-creation time, so the override above must be aliased too.
    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


_SAMPLE_OPENER = urllib.request.build_opener(_HttpsOnlyRedirectHandler())


def _tighten_socket_timeout(resp, remaining: float) -> None:
    """Cap the next socket wait at what is left of the request deadline."""
    raw = getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None)
    if raw is None:
        return
    try:
        raw.settimeout(remaining)
    except OSError:  # closed socket; the read below will surface it
        pass


def _sample_pack_fetch() -> bytes:
    """Fetch the pinned sample pack zip (blocking; patched in tests).

    https only, one deadline for the whole request (a socket timeout alone only
    bounds a single idle read, so a trickle could hold the install lock for
    minutes): every read is a single recv (`read1`) after tightening the socket
    timeout to what is left, and redirect hops share the same deadline. The
    read is bounded too: at most SAMPLE_PACK_BYTES + 1 bytes, so a changed
    asset cannot balloon memory — the size and sha256 checks in
    _sample_pack_media reject it either way.
    """
    req = urllib.request.Request(
        SAMPLE_PACK_URL,
        headers={"User-Agent": f"hermes-status-rail/{_version()}"},
    )
    deadline = time.monotonic() + SAMPLE_PACK_TIMEOUT
    setattr(req, _SAMPLE_DEADLINE_ATTR, deadline)
    cap = SAMPLE_PACK_BYTES + 1
    chunks: list[bytes] = []
    size = 0
    with _SAMPLE_OPENER.open(req, timeout=SAMPLE_PACK_TIMEOUT) as resp:
        while size < cap:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("sample pack download deadline exceeded")
            _tighten_socket_timeout(resp, remaining)
            # read1 returns after at most one recv; resp.read() would loop
            # inside the buffer until it filled 64 KiB, past the deadline check.
            read = getattr(resp, "read1", None) or resp.read
            chunk = read(min(65536, cap - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    return b"".join(chunks)


def _sample_pack_media(blob: bytes) -> dict[tuple[str, str], tuple[str, bytes]]:
    """Verify the sample pack and return {(state, kind): (ext, bytes)}.

    Only `<pack>/videos/<state>.<ext>` and `<pack>/posters/<state>.<ext>` are
    installed (LICENSE / README.md in the pack are ignored). Rejects, with a
    fixed short reason and nothing written, on: wrong size or sha256, not a zip,
    too many entries, an absolute / `..` / backslash path, a symlink entry, an
    entry over the per-kind limit, more unzipped bytes than the whole-pack
    budget, a corrupt entry, and a pack missing any required state clip.
    """
    if len(blob) != SAMPLE_PACK_BYTES:
        raise HTTPException(status_code=502, detail="sample pack size mismatch")
    if hashlib.sha256(blob).hexdigest() != SAMPLE_PACK_SHA256:
        raise HTTPException(status_code=502, detail="sample pack checksum mismatch")
    try:
        archive = zipfile.ZipFile(io.BytesIO(blob))
    except (
        zipfile.BadZipFile,
        UnicodeDecodeError,
        NotImplementedError,
        struct.error,
        ValueError,
    ) as exc:
        # A malformed central directory can raise more than BadZipFile
        # (unsupported extract_version, bad UTF-8 names, broken extra fields);
        # all of those are the upstream pack's fault → 502, not a local 500.
        raise HTTPException(status_code=502, detail="sample pack is not a zip") from exc

    media: dict[tuple[str, str], tuple[str, bytes]] = {}
    total = 0
    with archive:
        infos = archive.infolist()
        if len(infos) > SAMPLE_PACK_MAX_ENTRIES:
            raise HTTPException(status_code=502, detail="sample pack has too many entries")
        for info in infos:
            # Unix mode lives in the top 16 bits; S_IFLNK = 0o120000. Checked
            # before the directory early-out so a symlink or `../` directory
            # entry is rejected too, not silently skipped.
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise HTTPException(status_code=502, detail="sample pack has a symlink entry")
            name = info.filename
            trimmed = name.rstrip("/")
            parts = trimmed.split("/")
            if (
                name.startswith("/")
                or "\\" in name
                or not trimmed
                or any(p in ("", ".", "..") for p in parts)
            ):
                raise HTTPException(status_code=502, detail="sample pack has an unsafe path")
            if info.is_dir():
                continue
            if len(parts) != 3 or parts[1] not in ("videos", "posters"):
                continue
            kind = "video" if parts[1] == "videos" else "poster"
            stem, dot, ext = parts[2].rpartition(".")
            ext = "." + ext.lower()
            if not dot or stem not in ALL_STATES or ext not in _kind_extensions(kind):
                continue
            limit = MAX_VIDEO_BYTES if kind == "video" else MAX_POSTER_BYTES
            # Bounded read: never decompress more than the smaller of the
            # per-kind limit and what is left of the whole-pack budget (the zip
            # header's file_size is attacker-controlled, the read is not).
            read_cap = min(limit, max(0, SAMPLE_PACK_MAX_UNZIPPED - total)) + 1
            try:
                with archive.open(info) as handle:
                    data = handle.read(read_cap)
            except (
                zipfile.BadZipFile,
                zlib.error,
                OSError,
                EOFError,
                NotImplementedError,
                RuntimeError,
            ) as exc:
                raise HTTPException(status_code=502, detail="sample pack is corrupt") from exc
            if len(data) > limit:
                raise HTTPException(status_code=502, detail="sample pack entry too large")
            total += len(data)
            if total > SAMPLE_PACK_MAX_UNZIPPED:
                raise HTTPException(status_code=502, detail="sample pack too large")
            media[(stem, kind)] = (ext, data)

    if not media:
        raise HTTPException(status_code=502, detail="sample pack has no media")
    if any((st, "video") not in media for st in STATES):
        raise HTTPException(status_code=502, detail="sample pack is missing required states")
    return media


def _install_sample_pack(media: dict[tuple[str, str], tuple[str, bytes]]) -> dict:
    """Write the verified clips as the fixed sample set and register it.

    Everything is written into a temp dir under the media root *before*
    `_SETS_LOCK` is taken; the lock only covers the directory swap and the
    index update, so writing up to 64 MB of clips never blocks the /sets
    routes waiting on the same lock. The swap is os.replace (same filesystem),
    so a failure half way leaves the previously installed look untouched.
    """
    root = _media_root()
    root.mkdir(parents=True, exist_ok=True)
    set_dir = _safe_media_path("sets", SAMPLE_PACK_SET_ID)
    set_dir.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(4)
    tmp_dir = root / f".sample-pack-{token}"
    old_dir = root / f".sample-old-{token}"
    written = 0

    try:
        (tmp_dir / "posters").mkdir(parents=True, exist_ok=True)
        for (state, kind), (ext, data) in media.items():
            dest = tmp_dir / (f"posters/{state}{ext}" if kind == "poster" else f"{state}{ext}")
            dest.write_bytes(data)
            written += len(data)
        with _SETS_LOCK:
            had_old = set_dir.exists()
            if had_old:
                os.replace(set_dir, old_dir)
            try:
                os.replace(tmp_dir, set_dir)
            except Exception:
                if had_old:
                    os.replace(old_dir, set_dir)
                raise

            index = _load_index()
            entry = next((item for item in index["sets"] if item["id"] == SAMPLE_PACK_SET_ID), None)
            if entry is None:
                name = "示例形象套" if _language() == "zh" else "Sample Look"
                index["sets"].append(
                    {
                        "id": SAMPLE_PACK_SET_ID,
                        "name": name,
                        "created": datetime.now().astimezone().isoformat(timespec="seconds"),
                    }
                )
                if index["active"] is None:
                    index["active"] = SAMPLE_PACK_SET_ID
                entry = index["sets"][-1]
                try:
                    _save_index(index)
                except Exception:
                    # Never leave a look on disk that index.json does not know
                    # about: drop the unregistered new dir, and put back the one
                    # it replaced so a failed first registration does not destroy
                    # a look that was already there.
                    shutil.rmtree(set_dir, ignore_errors=True)
                    if had_old:
                        os.replace(old_dir, set_dir)
                    raise
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        shutil.rmtree(old_dir, ignore_errors=True)
    return {
        "ok": True,
        "set_id": SAMPLE_PACK_SET_ID,
        "name": entry["name"],
        "files": len(media),
        "bytes": written,
    }


def _sets_locked(fn):
    """Serialize a /sets write route with the sample pack install.

    `_SETS_LOCK` is a plain (non-reentrant) Lock held across the await below,
    so every decorated handler must keep a synchronous body: an await inside
    would let a second request on the same event loop thread re-enter and
    deadlock. All of them only touch the index / swap files synchronously.
    """

    @functools.wraps(fn)
    async def wrapper(*args, **kwargs):
        with _SETS_LOCK:
            return await fn(*args, **kwargs)

    return wrapper


@router.get("/health")
async def health():
    cfg = _settings()
    state = _state_file()
    assets = _assets_dir()
    return {
        "ok": True,
        "state_file": str(state),
        "state_exists": state.is_file(),
        "assets_dir": str(assets),
        "assets_exists": assets.is_dir(),
        "display_name": _ui(cfg)["name"],
        "avatar": _ui(cfg)["avatar"],
        "language": _language(),
    }


@router.get("/config")
async def config():
    cfg = _settings()
    return JSONResponse(
        {
            "settings": {k: cfg.get(k) for k in _FALLBACK},
            "ui": _ui(cfg),
            "state_file": str(_state_file()),
            "assets_dir": str(_assets_dir()),
        },
        headers={"Cache-Control": "no-store"},
    )


@router.get("/state")
async def state():
    cfg = _settings()
    path = _state_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except FileNotFoundError:
        data = {"state": "idle", "task": "", "tasks": [], "history": [], "updated": ""}
    except Exception as exc:  # a broken file still needs to render as something
        data = {"state": "error", "task": f"state file unreadable: {exc}", "tasks": [], "history": [], "updated": ""}
    ui = _ui(cfg)
    # The fresh ui block is the base: the settings the user just flipped must
    # show up now, and a missing snapshot must still carry media/assets_dir/set
    # (otherwise a media avatar stays blank until the first agent turn writes
    # state.json). Snapshot-only keys are kept for older agent halves.
    raw_ui = data.get("ui")
    merged: dict = dict(ui)
    if isinstance(raw_ui, dict):
        for key, value in raw_ui.items():
            if key not in merged:
                merged[key] = value
    data["ui"] = merged
    data.setdefault("display_name", ui["name"])
    data["version"] = _version()
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@router.get("/session-stats")
async def session_stats(session_id: str = Query(default="")):
    """Turn / step / elapsed counters for one session, read-only from state.db.

    The rail's Context card shows "N turns · M steps · Xm" next to the context
    meter. Hermes keeps these numbers in the profile's session store (the
    `sessions` row: started_at, tool_call_count, ended_at; user turns are the
    `role='user'` messages), so this route answers straight from SQLite without
    touching the live agent. `available: false` (never a 500) for a bad id, a
    missing store or an unknown session — the card simply hides the line.
    """
    result = await asyncio.to_thread(_session_stats, session_id)
    if not result.get("available"):
        _note_stats_miss(str(session_id or ""), str(result.get("reason") or ""))
    else:
        _note_stats_hit(result)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


def _short_sid(session_id: str) -> str:
    """Log-safe session id: enough to tell local-… from an 8-hex runtime id."""
    sid = str(session_id or "")
    return sid[:12] + ("..." if len(sid) > 12 else "")


_STATS_MISS_LOCK = threading.Lock()
_STATS_MISS_SEEN: dict = {}
_DEDUPE_TTL = 300.0
_DEDUPE_CAP = 200
_DIAG_SHOW_KEYS = ("context", "stats", "todos", "preview", "plan", "history")


def _dedupe_fresh(key, now: float | None = None) -> bool:
    """Shared bounded TTL dedupe table for diag / stats hit / stats miss.

    Entries older than the TTL are dropped on every call and each category
    (key[0]) is trimmed to its own cap, so a long-running gateway cannot grow
    the table without bound and one path cannot evict another's entries.
    """
    now = time.monotonic() if now is None else now
    category = key[0] if isinstance(key, tuple) and key else ""
    with _STATS_MISS_LOCK:
        expired = [k for k, t in _STATS_MISS_SEEN.items() if now - float(t or 0) >= _DEDUPE_TTL]
        for k in expired:
            _STATS_MISS_SEEN.pop(k, None)
        last = _STATS_MISS_SEEN.get(key)
        if last is not None and now - float(last) < _DEDUPE_TTL:
            return False
        _STATS_MISS_SEEN[key] = now
        same = [
            k for k in _STATS_MISS_SEEN
            if (k[0] if isinstance(k, tuple) and k else "") == category
        ]
        if len(same) > _DEDUPE_CAP:
            overflow = len(same) - _DEDUPE_CAP
            oldest = sorted(same, key=lambda k: _STATS_MISS_SEEN.get(k, 0.0))[:overflow]
            for k in oldest:
                _STATS_MISS_SEEN.pop(k, None)
        return True


def _note_stats_hit(result: dict) -> None:
    """One info line per session per 5 min when the route answers — proves the
    client is sending a usable stored id without flooding the log."""
    sid = str(result.get("session_id") or "")
    if not _dedupe_fresh(("hit", sid)):
        return
    try:
        logger.info(
            "session-stats ok: session_id=%r turns=%s steps=%s compressions=%s(%s)",
            _short_sid(sid),
            result.get("turns"),
            result.get("steps"),
            result.get("compressions"),
            result.get("compressions_source"),
        )
    except Exception:
        pass


@router.post("/diag")
async def diag(body: dict = Body(default=None)):
    """Client capability report — one deduped log line per client shape.

    The desktop half posts what its shell actually exposes (plugin version,
    whether the shell has focusedStoredSessionId / focusedUsage, the id prefix
    it would query). This is how a hidden optional block is told apart from a
    stale loaded plugin copy without guessing from the UI.
    """
    info = body if isinstance(body, dict) else {}
    raw_show = info.get("show")
    if not isinstance(raw_show, dict):
        raw_show = {}
    shape = {
        "version": str(info.get("version") or "")[:24],
        "has_stored": bool(info.get("has_stored")),
        "has_usage": bool(info.get("has_usage")),
        "stored_prefix": str(info.get("stored_prefix") or "")[:12],
        # Only the known switches, coerced to bool: an arbitrary payload can
        # neither bloat the log line nor grow the dedupe key.
        "show": {key: bool(raw_show.get(key)) for key in _DIAG_SHOW_KEYS},
    }
    key = ("diag", json.dumps(shape, sort_keys=True, ensure_ascii=False))
    if _dedupe_fresh(key):
        try:
            logger.info("client diag: %s", shape)
        except Exception:
            pass
    return JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})


def _note_stats_miss(session_id: str, reason: str) -> None:
    """Log a miss once per (id, reason) every 5 minutes.

    The rail polls this route every 5 s; without the dedupe a bad id would
    flood the log. The first line is what tells an operator whether the client
    sent a stored id (`local-…`) or a runtime id (8 hex) — the two cases look
    identical in the UI (row hidden).
    """
    sid = str(session_id or "")
    short_reason = str(reason or "")[:80]
    if not _dedupe_fresh(("miss", sid[:128], short_reason)):
        return
    try:
        logger.info(
            "session-stats miss: session_id=%r reason=%s",
            _short_sid(sid),
            short_reason,
        )
    except Exception:
        pass


_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")


def _safe_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _safe_float(value, default: float = 0.0) -> float:
    try:
        out = float(value)
        return out if math.isfinite(out) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _safe_float_or_none(value):
    try:
        out = float(value)
        return out if math.isfinite(out) else None
    except (TypeError, ValueError, OverflowError):
        return None


# ------------------------------------------------------- compaction counting
#
# The host's usage.compressions is an in-process counter that resets whenever
# the session id rotates on compression (and never sees automatic in-turn
# compaction), so the rail counts compactions itself:
#   1. scan logs/agent.log + rotations for
#      "agent.conversation_compression: context compression done: session=<id>"
#      and sum over the conversation's session lineage;
#   2. fall back to messages._compressed_summary='1' rows in state.db, which
#      undercounts because an in-place compaction overwrites the same row.
_COMPRESSION_LOG_NAME = re.compile(r"^agent\.log(?:\.\d+)?(?:\.gz)?$")
_COMPRESSION_LINE = re.compile(
    r"agent\.conversation_compression: context compression done: session=([A-Za-z0-9_.:-]+)"
)
_ROLLBACK_LINE = re.compile(
    r"Compression rotation aborted and rolled back to the parent session \(([A-Za-z0-9_.:-]+)\)"
)
_SPLIT_FAILED_MARK = "Session DB compression split failed"
# A rotation file older than the newer one by more than this is not contiguous
# (e.g. a leftover .gz from weeks ago) and must not extend the covered window.
_LOG_CHAIN_MAX_GAP = 6 * 3600
_LOG_TS = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
_LOG_SESSION_PREFIX = re.compile(r"^[^\[]*\[([A-Za-z0-9_.:-]+)\]")
# A warning only applies to the "done" line emitted by the same commit attempt;
# anything later than this is a new, legitimate compaction.
_PENDING_WARN_TTL = 30.0
_COMPRESSION_MARK = "context compression done"
_COMPRESSION_LOG_CACHE: dict = {}
_COMPRESSION_LOG_LOCK = threading.Lock()
_COMPRESSION_CACHE_FILE = "compressions.json"
_COMPRESSION_CACHE_MAX = 500
_COMPRESSION_CACHE_LOCK = threading.Lock()
# Per-cache-path memory of the counts already accounted for by a scan. Without
# it, sessions evicted by the 500-entry trim look "new" on every 5 s poll and
# rewrite compressions.json forever when the log window holds >500 sessions.
_COMPRESSION_LAST_SEEN: dict = {}


def _parse_log_ts(text: str) -> float | None:
    """Epoch seconds for a Hermes log timestamp.

    The log formatter writes naive local wall-clock time (no offset), so the
    local zone is attached explicitly instead of relying on a bare
    `.timestamp()` reading of a naive datetime. Anything unparseable returns
    None and the caller skips that timestamp.
    """
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").astimezone().timestamp()
    except Exception:
        return None


def _parse_compression_log(path: Path) -> tuple[list, float | None, float | None]:
    """(events, first line's timestamp, last line's timestamp).

    Events are emitted in file order and resolved across rotation files by
    `_resolve_compression_events`: a "rolled back" / "split failed" WARNING
    only suppresses the matching "done" line for the same session within
    `_PENDING_WARN_TTL`, and the warning may sit at the tail of the previous
    rotation while its "done" lands at the head of the next file. Hermes logs
    "done" even after a rolled-back rotation / failed split, but it logs a
    WARNING just before that one. A messages=N->N line alone is NOT skipped: a
    manual /compress can legitimately keep the same message count.
    """
    events: list = []
    first_ts = None
    last_ts = None
    if path.suffix == ".gz":
        handle = gzip.open(path, "rt", encoding="utf-8", errors="replace")
    else:
        handle = open(path, "rt", encoding="utf-8", errors="replace")
    with handle:
        for line in handle:
            ts_match = _LOG_TS.match(line)
            if ts_match:
                ts = _parse_log_ts(ts_match.group(1))
                if ts is not None:
                    if first_ts is None:
                        first_ts = ts
                    last_ts = ts
            else:
                ts = None
            if "rolled back to the parent session" in line:
                m = _ROLLBACK_LINE.search(line)
                if m:
                    events.append(("rollback", m.group(1), ts))
                continue
            if _SPLIT_FAILED_MARK in line:
                # This warning carries no session id in its text; the log
                # prefix does ([<session_id>]). Without a prefix the warning
                # cannot be scoped, so it is dropped: a wildcard pending entry
                # would swallow the next "done" of any session within
                # `_PENDING_WARN_TTL` and silently undercount a real
                # compaction elsewhere.
                sm = _LOG_SESSION_PREFIX.match(line)
                if sm:
                    events.append(("split", sm.group(1), ts))
                continue
            if _COMPRESSION_MARK not in line:
                continue
            match = _COMPRESSION_LINE.search(line)
            if not match:
                continue
            events.append(("done", line.strip(), match.group(1), ts))
    return events, first_ts, last_ts


def _resolve_compression_events(parsed: dict, order: list) -> dict:
    """Resolve done/warning events from files in chronological order.

    Pending warnings are scoped to the session id from the log prefix and
    expire after `_PENDING_WARN_TTL`, so an unrelated session's compaction or
    a much later real one is never swallowed. A warning without a timestamp
    cannot be aged and is ignored rather than kept forever.
    """
    lines: dict = {}
    pending: list = []  # (kind, sid, ts) still waiting for a same-session done

    def prune(ts):
        if ts is None:
            return
        pending[:] = [item for item in pending if ts - item[2] <= _PENDING_WARN_TTL]

    for path in order:
        events = parsed[path][0]
        for event in events:
            kind = event[0]
            if kind != "done":
                ts = event[2]
                if ts is None:
                    continue
                prune(ts)
                # Do not collapse identical (kind, sid, ts): two independent
                # failures can land in the same second, and each one needs its
                # own pending entry to suppress its own "done" line.
                pending.append((kind, event[1], ts))
                continue
            _, key, sid, ts = event
            prune(ts)
            matched = None
            for i, (_kind, psid, pts) in enumerate(pending):
                if psid != sid:
                    continue
                if ts is not None and ts - pts > _PENDING_WARN_TTL:
                    continue
                matched = i
                break
            if matched is not None:
                pending.pop(matched)
                continue
            lines[key] = sid
    return lines


def _log_rotation_rank(name: str) -> int:
    if name.startswith("agent.log."):
        digits = name[len("agent.log."):].split(".", 1)[0]
        return _safe_int(digits, 1)
    return 0


def _compression_log_counts() -> tuple[dict, bool, float | None]:
    """Merged session-id counts over logs/agent.log*, whether any log exists,
    and the start of the *contiguous* retained log window.

    Per-file parse results are cached by (inode, mtime_ns, size) so the 5 s
    poll only re-reads a file after Hermes appends or rotates it. The coverage
    window walks agent.log → .1 → .2 … and stops at a missing rank or a time
    gap, so a leftover agent.log.2.gz from weeks ago cannot hide the gap
    between it and today's rotations.
    """
    logs = get_hermes_home() / "logs"
    try:
        entries = sorted(
            p for p in logs.iterdir() if p.is_file() and _COMPRESSION_LOG_NAME.match(p.name)
        )
    except Exception:
        entries = []
    merged_lines: dict = {}
    any_log = False
    parsed: dict = {}
    prefix = str(logs) + os.sep
    with _COMPRESSION_LOG_LOCK:
        live = {str(p) for p in entries}
        for key in list(_COMPRESSION_LOG_CACHE):
            # Only drop stale files under this logs dir: another profile's
            # entries must survive so interleaved polling does not re-scan them.
            if key.startswith(prefix) and key not in live:
                _COMPRESSION_LOG_CACHE.pop(key, None)
        for path in entries:
            try:
                st = path.stat()
            except OSError:
                continue
            key = str(path)
            signature = (st.st_ino, st.st_mtime_ns, st.st_size)
            cached = _COMPRESSION_LOG_CACHE.get(key)
            if cached and cached[0] == signature:
                events, first_ts, last_ts = cached[1], cached[2], cached[3]
            else:
                try:
                    events, first_ts, last_ts = _parse_compression_log(path)
                except Exception as exc:
                    if _dedupe_fresh(("logparse", path.name, type(exc).__name__)):
                        try:
                            logger.info(
                                "compression log skipped: %s (%s)", path.name, type(exc).__name__
                            )
                        except Exception:
                            pass
                    continue
                _COMPRESSION_LOG_CACHE[key] = (signature, events, first_ts, last_ts)
            any_log = True
            parsed[path] = (events, first_ts, last_ts)
    by_rank: dict = {}
    for path in parsed:
        by_rank.setdefault(_log_rotation_rank(path.name), []).append(path)
    order: list = []
    for rank in sorted(by_rank, reverse=True):
        files = by_rank[rank]
        # agent.log.N and agent.log.N.gz are two copies of the same rotation;
        # replaying both would turn every warning in that file into two
        # pending entries and swallow a later real "done".
        plain = [p for p in files if not p.name.endswith(".gz")]
        order.extend(sorted(plain if plain else files, key=lambda p: p.name))
    merged_lines = _resolve_compression_events(parsed, order)
    counts: dict = {}
    for sid in merged_lines.values():
        counts[sid] = counts.get(sid, 0) + 1
    oldest_ts = None
    current = by_rank.get(0) or []
    if current:
        # Prefer the plain file when both agent.log.N and agent.log.N.gz exist.
        head = sorted(current, key=lambda p: p.name.endswith(".gz"))[0]
        head_first, head_last = parsed[head][1], parsed[head][2]
        oldest_ts = head_first
        # Each older rotation must connect to the file merged just before it:
        # its last timestamp within `_LOG_CHAIN_MAX_GAP` of that file's first
        # timestamp. `boundary` carries that start forward; no separate
        # "chain end" is tracked because the gap that matters is always the
        # seam between two adjacent rotations.
        boundary = head_first
        if head_first is not None and head_last is not None:
            for rank in range(1, len(by_rank) + 100):
                files = by_rank.get(rank)
                if not files:
                    break
                older = sorted(files, key=lambda p: p.name.endswith(".gz"))[0]
                o_first, o_last = parsed[older][1], parsed[older][2]
                if o_first is None or o_last is None:
                    break
                if o_last < boundary - _LOG_CHAIN_MAX_GAP:
                    break
                oldest_ts = min(oldest_ts, o_first)
                boundary = o_first
    return counts, any_log, oldest_ts


def _compression_cache_path() -> Path:
    return get_hermes_home() / "plugin-data" / PLUGIN_ID / _COMPRESSION_CACHE_FILE


def _load_compression_cache() -> dict:
    try:
        data = json.loads(_compression_cache_path().read_text(encoding="utf-8"))
    except Exception:
        return {}
    sessions = data.get("sessions") if isinstance(data, dict) else None
    if not isinstance(sessions, dict):
        return {}
    out: dict = {}
    for sid, entry in sessions.items():
        if not isinstance(sid, str) or not sid:
            continue
        if isinstance(entry, dict):
            count = _safe_int(entry.get("count"))
            at = _safe_float(entry.get("at"))
        else:
            count = _safe_int(entry)
            at = 0.0
        if count > 0:
            out[sid] = {"count": count, "at": at}
    return out


def _merge_persisted_compressions(counts: dict, lineage: list[str]) -> dict:
    """High-water mark: max of the log scan and what we stored earlier.

    agent.log keeps only a few 5 MB rotations (about a day here), so without a
    persisted max a long conversation's count would shrink as old lines rotate
    out. Only this plugin's own data dir is written, and only on increases.
    """
    cache_key = str(_compression_cache_path())
    with _COMPRESSION_CACHE_LOCK:
        stored = _load_compression_cache()
        changed = False
        now = time.time()
        totals: dict = {}
        last_seen = _COMPRESSION_LAST_SEEN.setdefault(cache_key, {})
        # Persist the high-water mark for every session the scan saw, not only
        # the focused lineage: background channels' compactions would otherwise
        # be lost once the log rotates out. A session that was trimmed out of
        # the cache must not be re-added on every poll unless its count grew.
        seen_now = set()
        lineage_set = set(lineage)
        for sid, raw_seen in counts.items():
            seen = _safe_int(raw_seen)
            if seen <= 0:
                continue
            seen_now.add(sid)
            entry = stored.get(sid)
            if entry is None:
                # Focused lineage is exempt from the last_seen suppression:
                # when the cache is full its segments can be trimmed right
                # after being added, and without a re-write the next poll
                # would read their counts as 0.
                if sid in lineage_set or seen > _safe_int(last_seen.get(sid, 0)):
                    stored[sid] = {"count": seen, "at": now}
                    changed = True
            elif seen > _safe_int(entry.get("count", 0)):
                stored[sid] = {"count": seen, "at": now}
                changed = True
            if seen > _safe_int(last_seen.get(sid, 0)):
                last_seen[sid] = seen
        for sid in list(last_seen):
            if sid not in seen_now:
                last_seen.pop(sid, None)
        for sid in lineage:
            # Never report less than this scan actually saw, even if the
            # persisted entry was trimmed or not yet written.
            stored_count = _safe_int((stored.get(sid) or {}).get("count", 0))
            totals[sid] = max(stored_count, _safe_int(counts.get(sid, 0)))
        if changed:
            # Refresh the whole focused lineage so an active long conversation
            # keeps all its segments at the same freshness and cannot evict its
            # own oldest segment when the 500-entry cache is trimmed.
            for sid in lineage:
                if sid in stored:
                    stored[sid]["at"] = now
            try:
                items = sorted(
                    stored.items(), key=lambda kv: kv[1].get("at", 0.0), reverse=True
                )[:_COMPRESSION_CACHE_MAX]
                payload = {"sessions": dict(items)}
                path = _compression_cache_path()
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_name(f"{path.name}.tmp{os.getpid()}")
                tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, path)
            except Exception:
                pass
        return totals


def _compression_lineage(con, sid: str) -> list[str]:
    """Stored session ids of one conversation across its compactions (root → tip).

    Mirrors Hermes' own compression-lineage rules: an edge is a continuation
    only when the parent ended with end_reason='compression' AND the child is
    not a branch / delegate / reset fork (a model_config marker naming the
    parent) and not a source='tool' run. A /new reset, branch or delegate
    session is its own conversation. Older stores without these columns simply
    return [sid].
    """
    try:
        cols = {row[1] for row in con.execute("PRAGMA table_info(sessions)").fetchall()}
    except Exception:
        return [sid]
    if not {"parent_session_id", "end_reason"} <= cols:
        return [sid]
    wanted = [c for c in ("id", "parent_session_id", "end_reason", "started_at", "model_config", "source") if c in cols]
    select = ", ".join(wanted)
    # Downward picks the newest continuation: a parent can end up with two
    # compression children (rollback then a fresh compaction, or resuming an
    # older segment) and the live one is the latest, not the earliest.
    down_order = "started_at DESC, id DESC" if "started_at" in cols else "id DESC"

    def load(row_id):
        try:
            raw = con.execute(f"SELECT {select} FROM sessions WHERE id = ?", (row_id,)).fetchone()
        except Exception:
            return None
        return dict(zip(wanted, raw)) if raw else None

    def is_fork(row, include_reset: bool = True) -> bool:
        if (row.get("source") or "") == "tool":
            return True
        cfg = row.get("model_config")
        if isinstance(cfg, str):
            try:
                cfg = json.loads(cfg)
            except Exception:
                return False
        if not isinstance(cfg, dict):
            return False
        markers = (cfg.get("_branched_from"), cfg.get("_delegate_from"))
        if include_reset:
            markers += (cfg.get("_reset_from"),)
        parent_id = row.get("parent_session_id")
        return (parent_id in markers) if parent_id else any(m is not None for m in markers)

    def is_compression_child(child) -> bool:
        parent_id = child.get("parent_session_id")
        if not parent_id or is_fork(child):
            return False
        parent = load(parent_id)
        return bool(parent and parent.get("end_reason") == "compression")

    me = load(sid)
    # Mirrors Hermes get_compression_lineage: a branch/delegate/tool row is its
    # own conversation, but a /new reset root still walks its own downward
    # compression chain (the upward walk stops because is_compression_child
    # treats reset children as forks).
    if me is None or is_fork(me, include_reset=False):
        return [sid]
    # Walk up from the focused session to its conversation root. The lineage is
    # anchored on the focused session: ancestors + sid + sid's own downward
    # chain. Walking down from the root instead would greedily follow the
    # earliest compression child and, when a parent has two (rollback then
    # re-compress, or resuming an older segment), pick the sibling branch and
    # drop every ancestor count for the focused session.
    chain = [sid]
    seen = {sid}
    current = me
    for _ in range(128):
        if not is_compression_child(current):
            break
        parent = load(current.get("parent_session_id"))
        if not parent or parent.get("id") in seen:
            break
        seen.add(parent.get("id"))
        chain.append(parent.get("id"))
        current = parent
    chain.reverse()
    lineage = chain
    current = me
    for _ in range(128):
        if current.get("end_reason") != "compression":
            break
        try:
            rows = con.execute(
                f"SELECT {select} FROM sessions WHERE parent_session_id = ? ORDER BY {down_order}",
                (current.get("id"),),
            ).fetchall()
        except Exception:
            break
        next_child = None
        for raw in rows:
            child = dict(zip(wanted, raw))
            if child.get("id") in seen:
                continue
            if is_compression_child(child):
                next_child = child
                break
        if not next_child:
            break
        lineage.append(next_child.get("id"))
        seen.add(next_child.get("id"))
        current = next_child
    return lineage


def _lineage_started_at(con, ids: list[str]):
    if not ids:
        return None
    try:
        marks = ",".join("?" for _ in ids)
        row = con.execute(
            f"SELECT MIN(started_at) FROM sessions WHERE id IN ({marks})", ids
        ).fetchone()
        return _safe_float_or_none(row[0]) if row else None
    except Exception:
        return None


def _messages_has_summary_column(con) -> bool:
    try:
        return any(
            row[1] == "_compressed_summary" for row in con.execute("PRAGMA table_info(messages)").fetchall()
        )
    except Exception:
        return False


def _summary_compression_rows(con, ids: list[str]) -> int:
    """Fallback count: `_compressed_summary='1'` rows across the lineage.

    Under-counts: an in-place compaction overwrites the same summary row, so N
    compactions can leave fewer than N rows behind.
    """
    if not ids:
        return 0
    try:
        marks = ",".join("?" for _ in ids)
        row = con.execute(
            f"SELECT COUNT(*) FROM messages WHERE session_id IN ({marks})"
            " AND _compressed_summary = '1'",
            ids,
        ).fetchone()
        return _safe_int(row[0]) if row else 0
    except Exception:
        return 0


def _session_stats(session_id: str) -> dict:
    sid = str(session_id or "").strip()
    if not sid or not _SESSION_ID_RE.match(sid):
        return {"available": False, "reason": "bad session id"}
    db = get_hermes_home() / "state.db"
    if not db.is_file():
        return {"available": False, "reason": "no session store"}
    import sqlite3

    try:
        # as_uri() percent-encodes ? # % in the home path; a raw f-string URI
        # would split the path or drop the query.
        con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=1.0)
    except Exception:
        return {"available": False, "reason": "session store unreadable"}
    try:
        row = con.execute(
            "SELECT started_at, last_activity_at, ended_at, message_count, tool_call_count, api_call_count"
            " FROM sessions WHERE id = ?",
            (sid,),
        ).fetchone()
        if not row:
            return {"available": False, "reason": "unknown session"}
        turns = con.execute(
            "SELECT COUNT(*) FROM messages WHERE session_id = ? AND role = 'user'",
            (sid,),
        ).fetchone()[0]
        started_at, last_activity_at, ended_at, message_count, tool_call_count, api_call_count = row
        lineage = _compression_lineage(con, sid)
        log_counts, logs_present, oldest_log_ts = _compression_log_counts()
        persisted = _merge_persisted_compressions(log_counts, lineage)
        log_total = sum(_safe_int(persisted.get(item, 0)) for item in lineage)
        summary_total = _summary_compression_rows(con, lineage)
        if log_total >= summary_total:
            compressions = log_total
            compressions_source = "log" if (logs_present or log_total > 0) else "none"
        else:
            # Fallback only: in-place compaction overwrites the summary row, so
            # counting `_compressed_summary='1'` rows can undercount.
            compressions = summary_total
            compressions_source = "summary"
        lineage_started = _lineage_started_at(con, lineage)
        has_summary_col = _messages_has_summary_column(con)
        never_compressed = log_total == 0 and summary_total == 0 and len(lineage) == 1
        if compressions_source == "log" and never_compressed and has_summary_col:
            # Every committed compaction leaves a _compressed_summary row (or
            # grows the lineage), so a single-segment conversation with no
            # summary rows is treated as never compressed instead of "~0". An
            # extremely old conversation whose summary rows were purged looks
            # the same; that rare mis-label is accepted because flagging every
            # old chat approximate is worse.
            compressions_partial = False
        else:
            compressions_partial = bool(
                compressions_source == "log"
                and (
                    oldest_log_ts is None
                    or (lineage_started is not None and lineage_started < oldest_log_ts - 60)
                )
            )
        if (
            not has_summary_col
            and log_total == 0
            and lineage_started is not None
            and oldest_log_ts is not None
            and lineage_started < oldest_log_ts - 60
        ):
            # Legacy store with no summary column and logs that do not reach
            # back to this conversation: nothing trustworthy to show.
            compressions = 0
            compressions_source = "none"
            compressions_partial = False
        return {
            "available": True,
            "session_id": sid,
            "turns": _safe_int(turns),
            "steps": _safe_int(tool_call_count),
            "messages": _safe_int(message_count),
            "api_calls": _safe_int(api_call_count),
            "started_at": _safe_float(started_at),
            "last_activity_at": _safe_float(last_activity_at),
            "ended_at": _safe_float_or_none(ended_at) if ended_at not in (None, "") else None,
            "compressions": compressions,
            "compressions_source": compressions_source,
            "compressions_partial": compressions_partial,
            "compressions_log": log_total,
            "compressions_summary": summary_total,
            "lineage_size": len(lineage),
        }
    except Exception:
        # Never leak local paths / exception text to the client; the log has
        # the short reason and the operator can inspect state.db directly.
        return {"available": False, "reason": "session store query failed"}
    finally:
        con.close()


@router.get("/assets/{rel_path:path}")
async def asset(rel_path: str):
    root = _assets_dir().resolve()
    target = (root / rel_path).resolve()
    # Only files inside the media dir may be served.
    if not str(target).startswith(str(root) + os.sep):
        raise HTTPException(status_code=403, detail="outside assets dir")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="not found")
    suffix = target.suffix.lower()
    media = {
        ".mp4": "video/mp4",
        ".webm": "video/webm",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".svg": "image/svg+xml",
    }.get(suffix, "application/octet-stream")
    # Short cache: replacing media under the same name must show up soon.
    return FileResponse(str(target), media_type=media, headers={"Cache-Control": "public, max-age=600"})


@router.get("/sets")
async def list_sets():
    """Return all avatar sets, their on-disk state media, and rotation settings.

    `active` is the look being rendered right now — the rotated one when auto
    rotation is on — so the rail and the panel agree without extra polling.
    `selected` is the stored pick that manual mode falls back to.
    """
    index = _load_index()
    excluded = set(index["rotate_exclude"])
    enriched = []
    for entry in index["sets"]:
        states, complete = _scan_set_states(entry["id"])
        enriched.append(
            {
                "id": entry["id"],
                "name": entry["name"],
                "created": entry["created"],
                "complete": complete,
                "rotate": entry["id"] not in excluded,
                "states": states,
            }
        )
    look = _active_look()
    return {
        "active": look["id"] if look else None,
        "selected": index["active"],
        "rotate": index["rotate"],
        "pool": len(_rotation_pool(index)),
        "sets": enriched,
        # `sample` is what the Looks drawer's one-click install needs: whether the
        # pinned pack is already installed, the fixed set id, and the zip URL.
        # An older backend does not send this key — the drawer then keeps just
        # the plain download link.
        "sample": {
            "set_id": SAMPLE_PACK_SET_ID,
            "installed": any(item["id"] == SAMPLE_PACK_SET_ID for item in index["sets"]),
            "url": SAMPLE_PACK_URL,
        },
    }


@router.post("/sample-pack")
async def install_sample_pack():
    """Download the pinned sample look pack and install it as a look.

    The plugin's only outbound request, and only on this explicit call. The
    download, the verification and the disk writes each run off the event loop;
    one non-blocking lock makes a double click answer 409 instead of racing two
    installs. Failures keep the download and the local install apart: a network
    error is 502, a local disk error is 500 — both with a fixed short reason and
    no local paths.
    """
    if not _SAMPLE_LOCK.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="sample pack install already running")
    try:
        try:
            blob = await asyncio.to_thread(_sample_pack_fetch)
        except HTTPException:
            raise
        except Exception as exc:  # network error: fixed reason, no local paths
            if isinstance(exc, urllib.error.HTTPError):
                try:
                    exc.close()  # release the response socket now, not at GC
                except Exception:
                    pass
            logger.warning("sample pack download failed: %s", type(exc).__name__)
            raise HTTPException(status_code=502, detail="sample pack download failed") from exc

        try:
            info = await asyncio.to_thread(_prepare_sample_pack, blob)
        except HTTPException:
            raise
        except Exception as exc:  # local disk error: fixed reason, no local paths
            logger.warning("sample pack install failed: %s", type(exc).__name__)
            raise HTTPException(status_code=500, detail="sample pack install failed") from exc
    finally:
        _SAMPLE_LOCK.release()
    return info


def _prepare_sample_pack(blob: bytes) -> dict:
    """Verify the downloaded bytes and install them (runs in a worker thread)."""
    return _install_sample_pack(_sample_pack_media(blob))


@router.post("/sets", status_code=201)
@_sets_locked
async def create_set(payload: dict | None = Body(default=None)):
    """Create a new avatar set directory and register it in index.json."""
    index = _load_index()
    raw_name = (payload or {}).get("name") if isinstance(payload, dict) else ""
    name = str(raw_name or "").strip() or f"Set {len(index['sets']) + 1}"

    existing_ids = {item["id"] for item in index["sets"]}
    set_id = f"set-{secrets.token_hex(4)}"
    while set_id in existing_ids:
        set_id = f"set-{secrets.token_hex(4)}"

    set_dir = _safe_media_path("sets", set_id)
    posters_dir = _safe_media_path("sets", set_id, "posters")
    set_dir.mkdir(parents=True, exist_ok=True)
    posters_dir.mkdir(parents=True, exist_ok=True)

    created = datetime.now().astimezone().isoformat(timespec="seconds")
    index["sets"].append({"id": set_id, "name": name, "created": created})
    if index["active"] is None:
        index["active"] = set_id
    _save_index(index)
    return {"id": set_id, "name": name}


@router.put("/sets/active")
@_sets_locked
async def set_active(payload: dict = Body(...)):
    """Set the active avatar set id."""
    raw_id = payload.get("id")
    set_id = _validate_set_id(raw_id if isinstance(raw_id, str) else "")
    index = _load_index()
    _find_set(index, set_id)
    index["active"] = set_id
    _save_index(index)
    return {"active": set_id}


@router.put("/sets/rotate")
@_sets_locked
async def set_rotate(payload: dict | None = Body(default=None)):
    """Update rotation mode and/or interval minutes."""
    data = payload or {}
    index = _load_index()
    rotate = dict(index["rotate"])

    if "mode" in data and data["mode"] is not None:
        if data["mode"] not in _ROTATE_MODES:
            raise HTTPException(status_code=400, detail="bad mode")
        rotate["mode"] = data["mode"]

    if "every_min" in data and data["every_min"] is not None:
        raw_min = data["every_min"]
        if isinstance(raw_min, bool):
            raise HTTPException(status_code=400, detail="bad every_min")
        try:
            parsed = int(raw_min)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="bad every_min") from exc
        rotate["every_min"] = max(1, min(10080, parsed))

    index["rotate"] = rotate
    _save_index(index)
    return rotate


@router.put("/sets/{set_id:path}/rotate")
@_sets_locked
async def set_set_rotate(set_id: str, payload: dict | None = Body(default=None)):
    """Include or exclude one set in auto rotation (`{"enabled": false}` skips it)."""
    _validate_set_id(set_id)
    index = _load_index()
    _find_set(index, set_id)
    enabled = (payload or {}).get("enabled")
    if not isinstance(enabled, bool):
        raise HTTPException(status_code=400, detail="bad enabled")
    rest = [sid for sid in index["rotate_exclude"] if sid != set_id]
    index["rotate_exclude"] = rest if enabled else rest + [set_id]
    _save_index(index)
    return {"id": set_id, "rotate": enabled, "pool": len(_rotation_pool(index))}


@router.patch("/sets/{set_id:path}")
@_sets_locked
async def rename_set(set_id: str, payload: dict = Body(...)):
    """Rename an existing avatar set."""
    _validate_set_id(set_id)
    index = _load_index()
    entry = _find_set(index, set_id)
    name = str(payload.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="bad name")
    entry["name"] = name
    _save_index(index)
    return {"id": set_id, "name": name}


@router.post("/sets/{set_id:path}/media/{state}")
async def upload_set_media(
    set_id: str,
    state: str,
    kind: str = Query(default="video"),
    file: UploadFile = File(...),
):
    """Upload a state video or poster into a set under a fixed filename."""
    _validate_media_params(set_id, state, kind)
    index = _load_index()
    _find_set(index, set_id)

    ext = Path(file.filename or "").suffix.lower()
    allowed = _kind_extensions(kind)
    if ext not in allowed:
        raise HTTPException(status_code=400, detail="bad file type")

    max_bytes = MAX_VIDEO_BYTES if kind == "video" else MAX_POSTER_BYTES
    rel_parts = _kind_rel_parts(set_id, kind)
    dest_dir = _safe_media_path(*rel_parts)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = _safe_media_path(*rel_parts, f"{state}{ext}")
    # Random suffix: two uploads of the same slot must not share a temp file,
    # and a reinstall that swapped the directory cannot mistake ours for its own.
    tmp_path = _safe_media_path(*rel_parts, f".{state}.{kind}.{secrets.token_hex(4)}.tmp")

    total = 0
    try:
        with tmp_path.open("wb") as out:
            while True:
                chunk = await file.read(_UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise HTTPException(status_code=413, detail="file too large")
                out.write(chunk)
        with _SETS_LOCK:
            # A sample pack reinstall (or a delete) swaps the whole set dir; if
            # that happened while the upload was streaming, our temp file is
            # gone even though a directory with the same name exists again. The
            # index plus the temp file itself are the authority on whether this
            # upload still belongs to the set it started in.
            index = _load_index()
            if (
                not tmp_path.is_file()
                or not dest_dir.is_dir()
                or not any(item["id"] == set_id for item in index["sets"])
            ):
                raise HTTPException(status_code=409, detail="set changed during upload")
            os.replace(tmp_path, dest_path)
            # Only now drop the old extensions: doing it before the check would
            # delete clips a concurrent reinstall had just put in place.
            for old_ext in allowed:
                old_path = _safe_media_path(*rel_parts, f"{state}{old_ext}")
                if old_path != dest_path:
                    old_path.unlink(missing_ok=True)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    written = dest_path.stat().st_size
    rel_file = f"{state}{ext}" if kind == "video" else f"posters/{state}{ext}"
    return {"state": state, "kind": kind, "file": rel_file, "bytes": written}


@router.delete("/sets/{set_id:path}/media/{state}")
@_sets_locked
async def delete_set_media(set_id: str, state: str, kind: str = Query(default="video")):
    """Delete all files for a set's given state and media kind."""
    _validate_media_params(set_id, state, kind)
    index = _load_index()
    _find_set(index, set_id)

    rel_parts = _kind_rel_parts(set_id, kind)
    for ext in _kind_extensions(kind):
        target = _safe_media_path(*rel_parts, f"{state}{ext}")
        target.unlink(missing_ok=True)
    return {"ok": True}


@router.delete("/sets/{set_id:path}")
@_sets_locked
async def delete_set(set_id: str):
    """Delete an avatar set directory and fall back active if needed."""
    _validate_set_id(set_id)
    if set_id == SAMPLE_PACK_SET_ID and _SAMPLE_LOCK.locked():
        # Otherwise the install in flight would write the look straight back.
        raise HTTPException(status_code=409, detail="sample pack install in progress")
    index = _load_index()
    _find_set(index, set_id)

    index["sets"] = [item for item in index["sets"] if item["id"] != set_id]
    index["rotate_exclude"] = [sid for sid in index["rotate_exclude"] if sid != set_id]
    if index["active"] == set_id:
        index["active"] = index["sets"][0]["id"] if index["sets"] else None

    set_dir = _safe_media_path("sets", set_id)
    if set_dir.exists():
        shutil.rmtree(set_dir)
    _save_index(index)
    return {"ok": True, "active": index["active"]}


@router.get("/media/{set_id:path}/{state}")
async def get_set_media(set_id: str, state: str, kind: str = Query(default="video")):
    """Serve a set's state video or poster with short cache headers."""
    _validate_media_params(set_id, state, kind)
    found = _find_media_file(set_id, state, kind)
    if found is None:
        raise HTTPException(status_code=404, detail="not found")
    target, ext, _ = found
    media_type = _MEDIA_TYPES.get(ext, "application/octet-stream")
    return FileResponse(
        str(target),
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=60"},
    )


# ---------------------------------------------------------------- todos
#
# The pending-task ledger (`<hermes home>/memory/pending-tasks.md`) is the single
# source of truth; `~/.hermes/scripts/todo_ledger.py` is the single write path
# (it serialises with flock, bumps T-numbers, keeps the undo stack and refreshes
# the live Feishu card). This module only reads the markdown for display and
# calls todo_ledger for every mutation, so the rail, the Feishu card and the CLI
# can never drift apart.

_TODO_ROW = re.compile(r"^\|\s*(T\d+)\s*\|(.*)\|\s*$")
_TODO_CLOSED = re.compile(r"^- ✅ (\d\d-\d\d) (T\d+) (.*)$")
# 状态里带 ✅ / 已拍板 / 已结案 的行 = 主人已经表过态。它们还留在台账里当决策记录，
# 但**不该**再算「等你拍板」，也不该继续挂「完成 / 推迟」——那会把一条休眠决策
# 变成一次新动作。分档只看「卡在谁」时，卡片就会出现「等你拍板 4 条」而四条全写着
# 「已拍板」的自相矛盾（主人 12-14 当场指出）。
_TODO_DECIDED = re.compile(r"[✅☑✔]|已拍板|已结案|已完成")
_TID_RE = re.compile(r"^T\d{2,}$")

_TODO_ACTIONS = ("done", "postpone", "drop", "undo", "detail")
_TODO_WARN_DAYS = 7
_TODO_CLOSED_LIMIT = 8


def _ledger_path() -> Path:
    return get_hermes_home() / "memory" / "pending-tasks.md"


def _scripts_dir() -> Path:
    return get_hermes_home() / "scripts"


_LEDGER_LOCK = threading.RLock()
_LEDGER_GRAPHS: dict[str, "_LedgerGraph"] = {}


def _memory_paths(home: Path) -> tuple[tuple[str, str], ...]:
    memory = home / "memory"
    return (
        ("BASE", str(memory)),
        ("LEDGER", str(memory / "pending-tasks.md")),
        ("UNDO", str(memory / ".todo-undo.json")),
        ("STATE", str(memory / ".todo-card-state.json")),
        ("QUEUE", str(memory / ".todo-notify-queue.json")),
        ("LOCK", str(memory / ".todo-ledger.lock")),
    )


def _apply_memory_paths(module: types.ModuleType, home: Path, *, force: bool) -> None:
    """Point a profile script's module-level paths at this profile's memory/."""
    for attr, value in _memory_paths(home):
        if force or hasattr(module, attr):
            setattr(module, attr, value)


class _ImportlibProxy:
    """Module-local ``importlib`` wrapper: reload/import stay inside the graph."""

    def __init__(self, graph: "_LedgerGraph"):
        import importlib as _importlib

        self._graph = graph
        self._real = _importlib

    def __getattr__(self, name):
        return getattr(self._real, name)

    def reload(self, module):
        with _LEDGER_LOCK:
            graph = self._graph
            logical = next((n for n, m in graph.siblings.items() if m is module), None)
            if logical is not None and logical in graph.paths:
                return graph.load(
                    logical,
                    graph.paths[logical],
                    search_locations=graph.search.get(logical),
                    force_paths=(logical == "todo_ledger"),
                    target=module,
                )
            saved_path = list(sys.path)
            try:
                return self._real.reload(module)
            finally:
                sys.path[:] = saved_path

    def import_module(self, name, package=None):
        with _LEDGER_LOCK:
            graph = self._graph
            if package and name.startswith("."):
                pkg = package
                if pkg.startswith(graph.prefix + "_"):
                    pkg = pkg[len(graph.prefix) + 1 :]
                dots = len(name) - len(name.lstrip("."))
                parts_pkg = pkg.split(".") if pkg else []
                drop = dots - 1
                if drop >= len(parts_pkg):
                    raise ImportError("attempted relative import beyond top-level package")
                base = ".".join(parts_pkg[: len(parts_pkg) - drop])
                tail = name[dots:]
                name = f"{base}.{tail}" if tail else base
            parts = name.split(".")
            if parts and (
                _sibling_path(graph, parts[0]) is not None or parts[0] in graph.siblings
            ):
                top = _load_sibling(graph, parts[0])
                if top is not None:
                    if len(parts) == 1:
                        return top
                    _load_dotted(graph, top, parts[0], parts[1:], ())
                    return graph.siblings.get(name, top)
            return self._real.import_module(name, package)


class _LedgerGraph:
    """One profile's isolated script module graph."""

    def __init__(self, key: str, home: Path, scripts_dir: Path):
        self.key = key
        self.home = home
        self.scripts_dir = scripts_dir
        self.prefix = "_hermes_status_rail_" + hashlib.sha1(
            key.encode("utf-8")
        ).hexdigest()[:12]
        self.siblings: dict[str, types.ModuleType] = {}
        self.stamps: dict[Path, tuple[int, int]] = {}
        self.paths: dict[str, Path] = {}
        self.search: dict[str, list[str] | None] = {}
        self.loading: set[str] = set()
        self.registered: dict[str, types.ModuleType] = {}
        self.main: types.ModuleType | None = None

    def stamp(self, path: Path) -> tuple[int, int]:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)

    def valid(self) -> bool:
        if self.main is None:
            return False
        for path, expected in self.stamps.items():
            try:
                if not path.is_file() or self.stamp(path) != expected:
                    return False
            except OSError:
                return False
        return True

    def module_name(self, name: str) -> str:
        return f"{self.prefix}_{name}"

    def dispose(self) -> None:
        for mod_name, module in self.registered.items():
            if sys.modules.get(mod_name) is module:
                sys.modules.pop(mod_name, None)
        self.registered.clear()
        for mod_name in list(sys.modules):
            if mod_name == self.prefix or mod_name.startswith(self.prefix + "_"):
                sys.modules.pop(mod_name, None)

    def load(
        self,
        name: str,
        path: Path,
        *,
        search_locations: list[str] | None = None,
        force_paths: bool = False,
        target: types.ModuleType | None = None,
    ) -> types.ModuleType:
        with _LEDGER_LOCK:
            return self._load(
                name,
                path,
                search_locations=search_locations,
                force_paths=force_paths,
                target=target,
            )

    def _load(
        self,
        name: str,
        path: Path,
        *,
        search_locations: list[str] | None = None,
        force_paths: bool = False,
        target: types.ModuleType | None = None,
    ) -> types.ModuleType:
        module_name = self.module_name(name)
        is_namespace = path.is_dir()
        if is_namespace:
            spec = importlib.machinery.ModuleSpec(
                module_name, None, is_package=True
            )
            spec.submodule_search_locations = list(
                search_locations or [str(path)]
            )
            if target is not None:
                module = target
            else:
                module = types.ModuleType(module_name)
            module.__path__ = list(spec.submodule_search_locations)
            module.__file__ = None
            module.__package__ = module_name
            module.__spec__ = spec
            module.__loader__ = None
            module.__dict__["__builtins__"] = _profile_import_hook(self, name)
            self.siblings[name] = module
            self.paths[name] = path
            self.search[name] = search_locations
            self.registered[module_name] = module
            sys.modules[module_name] = module
            return module
        spec = importlib.util.spec_from_file_location(
            module_name, path, submodule_search_locations=search_locations
        )
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load {path}")
        if target is not None:
            module = target
            module.__spec__ = spec
            module.__loader__ = spec.loader
            module.__package__ = spec.parent
            module.__file__ = str(path)
            if search_locations:
                module.__path__ = list(search_locations)
        else:
            module = importlib.util.module_from_spec(spec)
        module.__dict__["__builtins__"] = _profile_import_hook(self, name)
        # Register before exec: import cycles resolve to the in-progress module,
        # and dataclasses / typing / pickle can find it through sys.modules.
        previous = self.siblings.get(name)
        previous_path = self.paths.get(name)
        previous_search = self.search.get(name)
        self.siblings[name] = module
        self.paths[name] = path
        self.search[name] = search_locations
        self.loading.add(name)
        self.registered[module_name] = module
        sys.modules[module_name] = module
        saved_path = list(sys.path)
        before_modules = set(sys.modules)
        try:
            spec.loader.exec_module(module)
        except BaseException:
            if previous is None:
                self.siblings.pop(name, None)
                self.paths.pop(name, None)
                self.search.pop(name, None)
            else:
                self.siblings[name] = previous
                if previous_path is not None:
                    self.paths[name] = previous_path
                if previous_search is not None:
                    self.search[name] = previous_search
            if sys.modules.get(module_name) is module:
                if previous is not None:
                    sys.modules[module_name] = previous
                else:
                    sys.modules.pop(module_name, None)
            if previous is not None:
                self.registered[module_name] = previous
            else:
                self.registered.pop(module_name, None)
            raise
        finally:
            self.loading.discard(name)
            sys.path[:] = saved_path
        _apply_memory_paths(module, self.home, force=force_paths)
        self.stamps[path] = self.stamp(path)
        _adopt_leaked_modules(self, before_modules)
        return module


def _sibling_path(graph: "_LedgerGraph", name: str) -> tuple[Path, list[str] | None] | None:
    file_path = graph.scripts_dir / f"{name}.py"
    if file_path.is_file():
        return file_path, None
    pkg_dir = graph.scripts_dir / name
    if not pkg_dir.is_dir():
        return None
    init = pkg_dir / "__init__.py"
    if init.is_file():
        return init, [str(pkg_dir)]
    return pkg_dir, [str(pkg_dir)]


def _load_graph_module(
    graph: "_LedgerGraph",
    name: str,
    path: Path,
    search_locations: list[str] | None = None,
) -> types.ModuleType:
    with _LEDGER_LOCK:
        cached = graph.siblings.get(name)
        if cached is not None:
            if name in graph.loading:
                return cached
            expected = graph.stamps.get(path)
            try:
                fresh = expected is not None and graph.stamp(path) == expected
            except OSError:
                fresh = False
            if fresh:
                return cached
        return graph.load(name, path, search_locations=search_locations)


def _profile_import_hook(graph: "_LedgerGraph", own_name: str):
    """Module-local ``__import__`` that resolves siblings from this profile.

    A profile's ``todo_ledger.py`` (and its helpers such as ``todo_card.py``)
    import sibling files with a bare ``import name``. Resolving those through
    the process import path would hand one profile's helpers to another, so
    files that live in this profile's own ``scripts/`` directory are loaded by
    path into per-profile module objects; everything else uses normal imports.
    """
    import builtins

    real_import = builtins.__import__

    def _import(name, globals=None, locals=None, fromlist=(), level=0):
        with _LEDGER_LOCK:
            return _import_locked(name, globals, locals, fromlist, level)

    def _import_locked(name, globals=None, locals=None, fromlist=(), level=0):
        if level > 0:
            pkg = (globals or {}).get("__package__") or ""
            if pkg.startswith(graph.prefix + "_"):
                logical = pkg[len(graph.prefix) + 1 :]
                parts_pkg = logical.split(".") if logical else []
                drop = level - 1
                if drop:
                    parts_pkg = parts_pkg[:-drop] if drop < len(parts_pkg) else []
                base = ".".join(parts_pkg)
                full = f"{base}.{name}" if name else base
                top_name = full.split(".")[0]
                if top_name and (
                    _sibling_path(graph, top_name) is not None
                    or top_name in graph.siblings
                ):
                    top_mod = _load_sibling(graph, top_name)
                    if top_mod is not None:
                        return _load_dotted(
                            graph, top_mod, top_name, full.split(".")[1:], fromlist
                        )
                return real_import(name, globals, locals, fromlist, level)
        if name:
            parts = name.split(".")
            if parts[0] == "importlib":
                real_mod = real_import(name, globals, locals, fromlist, level)
                if len(parts) > 1 and fromlist:
                    return real_mod
                return _ImportlibProxy(graph)
            if len(parts) == 1 and parts[0] == own_name:
                current = graph.siblings.get(own_name)
                if current is not None:
                    return current
            if (
                _sibling_path(graph, parts[0]) is not None
                or parts[0] in graph.siblings
            ):
                mod = _load_sibling(graph, parts[0])
                if mod is not None:
                    if len(parts) > 1:
                        return _load_dotted(graph, mod, parts[0], parts[1:], fromlist)
                    if fromlist:
                        _load_fromlist(graph, mod, parts[0], fromlist)
                    return mod
        return real_import(name, globals, locals, fromlist, level)

    namespace = dict(vars(builtins))
    namespace["__import__"] = _import
    return namespace


def _load_sibling(graph: "_LedgerGraph", name: str) -> types.ModuleType | None:
    with _LEDGER_LOCK:
        found = _sibling_path(graph, name)
        if found is None:
            return graph.siblings.get(name)
        path, search_locations = found
        return _load_graph_module(graph, name, path, search_locations)


def _load_fromlist(
    graph: "_LedgerGraph", top_mod: types.ModuleType, top_name: str, fromlist
) -> None:
    with _LEDGER_LOCK:
        base = graph.scripts_dir.joinpath(*top_name.split("."))
        for item in fromlist or ():
            if not isinstance(item, str) or item == "*" or hasattr(top_mod, item):
                continue
            full = f"{top_name}.{item}"
            fp = base / f"{item}.py"
            pkg = base / item
            init = pkg / "__init__.py"
            if fp.is_file():
                setattr(top_mod, item, _load_graph_module(graph, full, fp))
            elif init.is_file():
                setattr(top_mod, item, _load_graph_module(graph, full, init, [str(pkg)]))
            elif pkg.is_dir():
                setattr(top_mod, item, _load_graph_module(graph, full, pkg, [str(pkg)]))
            elif full in graph.siblings:
                setattr(top_mod, item, graph.siblings[full])


def _load_dotted(
    graph: "_LedgerGraph",
    top_mod: types.ModuleType,
    top_name: str,
    rest: list[str],
    fromlist,
) -> types.ModuleType:
    with _LEDGER_LOCK:
        parent = top_mod
        parent_name = top_name
        parent_dir = graph.scripts_dir.joinpath(*top_name.split("."))
        for part in rest:
            full = f"{parent_name}.{part}"
            fp = parent_dir / f"{part}.py"
            pkg = parent_dir / part
            init = pkg / "__init__.py"
            is_pkg = pkg.is_dir()
            if fp.is_file():
                child = _load_graph_module(graph, full, fp)
            elif init.is_file():
                child = _load_graph_module(graph, full, init, [str(pkg)])
            elif is_pkg:
                child = _load_graph_module(graph, full, pkg, [str(pkg)])
            elif full in graph.siblings:
                child = graph.siblings[full]
            else:
                raise ModuleNotFoundError(f"No module named {full!r}", name=full)
            setattr(parent, part, child)
            parent = child
            parent_name = full
            parent_dir = pkg if is_pkg else parent_dir / part
        if fromlist:
            if hasattr(parent, "__path__"):
                _load_fromlist(graph, parent, parent_name, fromlist)
            return parent
        return top_mod


def _adopt_leaked_modules(graph: "_LedgerGraph", before_modules: set[str]) -> None:
    """Pop modules that escaped through the standard importer into this graph."""
    for mod_name, module in list(sys.modules.items()):
        if mod_name in before_modules or mod_name.startswith(graph.prefix):
            continue
        files: list[Path] = []
        file = getattr(module, "__file__", None) or ""
        if file:
            try:
                files.append(Path(file).resolve())
            except Exception:
                pass
        for entry in getattr(module, "__path__", ()) or ():
            try:
                files.append(Path(entry).resolve())
            except Exception:
                pass
        if not any(
            graph.scripts_dir == p or graph.scripts_dir in p.parents for p in files
        ):
            continue
        sys.modules.pop(mod_name, None)
        if mod_name not in graph.siblings:
            graph.siblings[mod_name] = module
            module.__dict__["__builtins__"] = _profile_import_hook(graph, mod_name)
            _apply_memory_paths(module, graph.home, force=False)
            for p in files:
                try:
                    if p.is_file():
                        graph.stamps[p] = graph.stamp(p)
                        graph.paths.setdefault(mod_name, p)
                except OSError:
                    pass


def _ledger_module():
    """Load this profile's ``scripts/todo_ledger.py`` into its own module graph.

    One dashboard process can serve several profiles. Each profile gets its own
    graph of modules loaded by file path and cached on ``(scripts dir, home)``:
    nothing is shared through plain ``todo_ledger`` / ``todo_card`` names in
    ``sys.modules``, no per-request ``reload`` mutates shared state, sibling
    helpers resolve from the same profile's ``scripts/`` directory, and any
    ``sys.path`` change made by a script is restored after loading.
    """
    home = get_hermes_home().resolve()
    scripts_dir = _scripts_dir().resolve()
    key = f"{scripts_dir}\0{home}"
    script = scripts_dir / "todo_ledger.py"
    with _LEDGER_LOCK:
        graph = _LEDGER_GRAPHS.get(key)
        if graph is not None and graph.valid():
            return graph.main
        if graph is not None:
            graph.dispose()
        graph = _LedgerGraph(key, home, scripts_dir)
        graph.main = graph.load("todo_ledger", script, force_paths=True)
        _LEDGER_GRAPHS[key] = graph
        return graph.main


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _raised_days(value: str, now: datetime) -> float | None:
    """Days since a `MM-DD` 提出 cell. Year is inferred: never in the future."""
    try:
        month, day = (int(part) for part in str(value).strip()[:5].split("-"))
        guess = datetime(now.year, month, day)
    except Exception:
        return None
    if guess - now > timedelta(days=1):
        try:
            guess = datetime(now.year - 1, month, day)
        except Exception:
            return None
    return max(0.0, (now - guess).total_seconds() / 86400)


def _todo_decided(state: str) -> bool:
    return bool(_TODO_DECIDED.search(str(state or "")))


def _todo_bucket(who: str, state: str = "") -> str:
    if _todo_decided(state):
        # Owner already ruled (不换 / 搁置 / 放着 / 不动): dormant, not pending.
        return "decided"
    who = str(who or "")

    if "主人" in who or "等你" in who:
        return "you"
    if "上游" in who or "外部" in who:
        return "external"
    if "自动" in who or "cron" in who.lower():
        return "auto"
    if "条件" in who:
        return "cond"
    if "我" in who:
        return "mine"
    return "other"


def _todos_snapshot() -> dict:
    """Parse the ledger into rows + a summary the rail can paint in one line."""
    path = _ledger_path()
    now = datetime.now()
    out = {
        "ok": True,
        "ledger": str(path),
        "exists": path.exists(),
        # The ledger is a profile-local integration point, not a feature this
        # plugin ships: it only exists where the profile has its own write path
        # (scripts/todo_ledger.py). No script → the UI never registers, so other
        # installs see no ledger surface at all.
        "available": _flag(_settings(), "show_todos") and (_scripts_dir() / "todo_ledger.py").is_file(),
        # Writing needs that same script; a profile that has the markdown but
        # lost the script gets a read-only page, never a 500.
        "writable": (_scripts_dir() / "todo_ledger.py").is_file(),
        "updated": "",
        "open": [],
        "closed": [],
        "closed_total": 0,
        "summary": {
            "total": 0,
            "you": 0,
            "mine": 0,
            "external": 0,
            "auto": 0,
            "cond": 0,
            "other": 0,
            "decided": 0,
            "warn": 0,
            "oldest": None,
        },
    }
    if not path.exists():
        return out
    try:
        out["updated"] = datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")
        text = path.read_text(encoding="utf-8")
    except Exception as exc:
        out.update(ok=False, error=f"{type(exc).__name__}: {exc}")
        return out

    for line in text.splitlines():
        row = _TODO_ROW.match(line)
        if row:
            cells = _cells(line)
            if len(cells) < 5 or cells[0] == "ID":
                continue
            cells += ["—"] * (7 - len(cells))
            days = _raised_days(cells[2], now)
            bucket = _todo_bucket(cells[3], cells[4])
            out["open"].append(
                {
                    "id": cells[0],
                    "title": cells[1],
                    "raised": cells[2],
                    "who": cells[3],
                    "state": cells[4],
                    "checked": cells[5],
                    "next": cells[6],
                    "bucket": bucket,
                    "days": None if days is None else round(days, 1),
                    "warn": bool(days is not None and days >= _TODO_WARN_DAYS),
                }
            )
            continue
        closed = _TODO_CLOSED.match(line)
        if closed:
            out["closed"].append(
                {"date": closed.group(1), "id": closed.group(2), "title": closed.group(3)}
            )

    # Newest first: todo_ledger._append_closed inserts each close under the
    # heading, so the head of the section is the most recent. Keep the list short
    # for the rail but report the real count — truncating the tail silently hid a
    # fresh close (主人 12-14 点了两条结案，列表里看不到).
    out["closed_total"] = len(out["closed"])
    out["closed"] = out["closed"][:_TODO_CLOSED_LIMIT]
    summary = out["summary"]
    summary["total"] = len(out["open"])
    for item in out["open"]:
        summary[item["bucket"]] = summary.get(item["bucket"], 0) + 1
        if item["warn"]:
            summary["warn"] += 1
    aged = [item for item in out["open"] if item["days"] is not None]
    if aged:
        oldest = max(aged, key=lambda item: item["days"])
        summary["oldest"] = {"id": oldest["id"], "days": oldest["days"], "title": oldest["title"]}
    return out


@router.get("/todos")
async def list_todos():
    """The ledger as rows + summary. Read-only; safe to poll."""
    return await asyncio.to_thread(_todos_snapshot)


def _ledger_apply(tid: str, action: str) -> str:
    return _ledger_module().apply_action(tid, action)


def _ledger_add(title: str, who: str, state: str, next_: str) -> dict:
    return _ledger_module().add(title, who=who, state=state, next_=next_)


@router.post("/todos/{tid}/action")
async def todo_action(tid: str, payload: dict | None = Body(default=None)):
    """Apply one ledger action (done / postpone / drop / undo / detail)."""
    action = str((payload or {}).get("action") or "").strip()
    if action not in _TODO_ACTIONS:
        raise HTTPException(status_code=400, detail=f"action must be one of {_TODO_ACTIONS}")
    if not _TID_RE.match(tid or ""):
        raise HTTPException(status_code=400, detail="bad task id")
    if not (_scripts_dir() / "todo_ledger.py").is_file():
        raise HTTPException(
            status_code=409,
            detail=f"read-only: {_scripts_dir() / 'todo_ledger.py'} not found",
        )
    try:
        # Loading and writing touch disk (and may PATCH a chat card): keep the
        # whole call off the event loop.
        message = await asyncio.to_thread(_ledger_apply, tid, action)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"ledger write failed: {exc}")
    body = await asyncio.to_thread(_todos_snapshot)
    body.update(ok=True, message=message, tid=tid, action=action)
    return body


@router.post("/todos", status_code=201)
async def todo_add(payload: dict | None = Body(default=None)):
    """Add a ledger row through the shared write path."""
    data = payload or {}
    title = " ".join(str(data.get("title") or "").split())
    if not title:
        raise HTTPException(status_code=400, detail="title required")
    who = str(data.get("who") or "主人").strip() or "主人"
    state = str(data.get("state") or "新提出").strip() or "新提出"
    next_ = str(data.get("next") or "").strip()
    if not (_scripts_dir() / "todo_ledger.py").is_file():
        raise HTTPException(
            status_code=409,
            detail=f"read-only: {_scripts_dir() / 'todo_ledger.py'} not found",
        )
    try:
        added = await asyncio.to_thread(_ledger_add, title, who, state, next_)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"ledger write failed: {exc}")
    body = await asyncio.to_thread(_todos_snapshot)
    body.update(ok=True, message=f"➕ {added.get('id')} {added.get('title')}", added=added)
    return body
