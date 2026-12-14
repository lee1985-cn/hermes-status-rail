"""Hermes status rail — backend half.

Mounted at /api/plugins/hermes-status-rail/:
  GET /state                     status snapshot (frontend polling fallback; also
                                 carries the `ui` block when the agent half is newer)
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
  GET /media/{set_id}/{state}    serve state video or poster from a set
  GET /todos                     pending-task ledger: rows + summary (read-only)
  POST /todos/{tid}/action       done / postpone / undo / detail — via todo_ledger
  POST /todos                    add a ledger row — via todo_ledger

Settings come from plugin.yaml `config_schema` via config.yaml
(`plugins.entries.hermes-status-rail.settings`), with defaults from config.defaults.json.
No personal path is baked into the code.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import shutil
import time
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Body, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse

router = APIRouter()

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
}

_cache: dict = {"at": 0.0, "cfg": None}

STATES = ("idle", "thinking", "working", "creating", "milestone")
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


def _media_map(cfg: dict) -> dict:
    override = cfg.get("media_map") if isinstance(cfg.get("media_map"), dict) else {}
    out = {}
    for state in ("idle", "thinking", "working", "creating", "milestone"):
        item = override.get(state) if isinstance(override.get(state), dict) else {}
        out[state] = {
            "video": str(item.get("video") or f"videos/{state}.mp4"),
            "poster": str(item.get("poster") or f"posters/{state}.jpg"),
        }
    out["done"] = dict(out["idle"])
    out["error"] = dict(out["idle"])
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
        media["done"] = dict(media["idle"])
        media["error"] = dict(media["idle"])
        set_info = {"id": sid, "name": look.get("name") or sid}
    return {
        "name": name,
        "tagline": str(cfg.get("tagline") or ""),
        "language": _language(),
        "avatar": avatar,
        "media": media,
        "set": set_info,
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
    if state not in STATES:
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
    """Inspect disk files for all 5 states of a set and compute completeness."""
    states: dict[str, dict[str, str | None]] = {}
    complete = True
    for st in STATES:
        video = _find_media_file(set_id, st, "video")
        poster = _find_media_file(set_id, st, "poster")
        video_rel = video[2] if video else None
        poster_rel = poster[2] if poster else None
        if video_rel is None:
            complete = False
        states[st] = {"video": video_rel, "poster": poster_rel}
    return states, complete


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
    data.setdefault("display_name", ui["name"])
    data.setdefault("ui", ui)
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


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
    }


@router.post("/sets", status_code=201)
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
    tmp_path = _safe_media_path(*rel_parts, f".{state}.{kind}.tmp")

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
        for old_ext in allowed:
            old_path = _safe_media_path(*rel_parts, f"{state}{old_ext}")
            if old_path != dest_path:
                old_path.unlink(missing_ok=True)
        os.replace(tmp_path, dest_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    written = dest_path.stat().st_size
    rel_file = f"{state}{ext}" if kind == "video" else f"posters/{state}{ext}"
    return {"state": state, "kind": kind, "file": rel_file, "bytes": written}


@router.delete("/sets/{set_id:path}/media/{state}")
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
async def delete_set(set_id: str):
    """Delete an avatar set directory and fall back active if needed."""
    _validate_set_id(set_id)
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

_TODO_ACTIONS = ("done", "postpone", "undo", "detail")
_TODO_WARN_DAYS = 7
_TODO_CLOSED_LIMIT = 8


def _ledger_path() -> Path:
    return get_hermes_home() / "memory" / "pending-tasks.md"


def _scripts_dir() -> Path:
    return get_hermes_home() / "scripts"


def _ledger_module():
    """Import (fresh) the shared write path, pinned to this profile's home."""
    import importlib
    import sys

    scripts = str(_scripts_dir())
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import todo_ledger

    # todo_ledger resolves BASE from ~/.hermes at import time; a profile with its
    # own home must not write into the default profile's ledger.
    home = get_hermes_home() / "memory"
    base = str(home)
    if os.path.abspath(todo_ledger.BASE) != os.path.abspath(base):
        todo_ledger = importlib.reload(todo_ledger)
        todo_ledger.BASE = base
        todo_ledger.LEDGER = str(home / "pending-tasks.md")
        todo_ledger.UNDO = str(home / ".todo-undo.json")
        todo_ledger.STATE = str(home / ".todo-card-state.json")
        todo_ledger.QUEUE = str(home / ".todo-notify-queue.json")
        todo_ledger.LOCK = str(home / ".todo-ledger.lock")
    return todo_ledger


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
        "available": (_scripts_dir() / "todo_ledger.py").exists(),
        # Writing needs that same script; a profile that has the markdown but
        # lost the script gets a read-only page, never a 500.
        "writable": (_scripts_dir() / "todo_ledger.py").exists(),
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


@router.post("/todos/{tid}/action")
async def todo_action(tid: str, payload: dict | None = Body(default=None)):
    """Apply one ledger action (done / postpone / undo / detail)."""
    action = str((payload or {}).get("action") or "").strip()
    if action not in _TODO_ACTIONS:
        raise HTTPException(status_code=400, detail=f"action must be one of {_TODO_ACTIONS}")
    if not _TID_RE.match(tid or ""):
        raise HTTPException(status_code=400, detail="bad task id")
    if not (_scripts_dir() / "todo_ledger.py").exists():
        raise HTTPException(
            status_code=409,
            detail=f"read-only: {_scripts_dir() / 'todo_ledger.py'} not found",
        )
    mod = _ledger_module()
    try:
        # Writes touch disk under flock and may PATCH the Feishu card: keep it
        # off the event loop.
        message = await asyncio.to_thread(mod.apply_action, tid, action)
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
    if not (_scripts_dir() / "todo_ledger.py").exists():
        raise HTTPException(
            status_code=409,
            detail=f"read-only: {_scripts_dir() / 'todo_ledger.py'} not found",
        )
    mod = _ledger_module()
    try:
        added = await asyncio.to_thread(
            lambda: mod.add(title, who=who, state=state, next_=next_)
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"ledger write failed: {exc}")
    body = await asyncio.to_thread(_todos_snapshot)
    body.update(ok=True, message=f"➕ {added.get('id')} {added.get('title')}", added=added)
    return body
