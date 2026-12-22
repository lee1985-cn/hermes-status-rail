"""Hermes status rail — agent half (Python).

Turns Hermes lifecycle hooks into one JSON snapshot the desktop half renders:

  pre_llm_call   → thinking (a new turn resets the step counter)
  pre_tool_call  → working / creating (writing files, docs, images = creating);
                   todo_list calls are captured into the task card
  post_llm_call  → milestone when this turn ran >= 8 tools, else done
  on_session_end → idle (only when nothing wrote for 2 minutes)

Every write also broadcasts plugin_event("hermes-status-rail", "state", …) so a connected
Desktop / webapp updates instantly; the frontend additionally polls /state as a
fallback (the broadcast is a no-op when no client is attached).

Everything user-visible is configurable (plugin.yaml `config_schema`, editable
via `hermes plugins config hermes-status-rail` or Settings → Plugins):
display_name, tagline, language (auto/zh/en), avatar (builtin/media),
media_dir, media_map, state_file. Defaults live in config.defaults.json and
contain no personal paths or media.

Red line: pre_tool_call is a policy hook — a raising callback BLOCKS the tool.
Every callback is wrapped in try/except and always returns None.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

PLUGIN_ID = "hermes-status-rail"
MILESTONE_TOOLS = 8

try:  # resolved per call, so each profile keeps its own snapshot and media
    from hermes_constants import get_hermes_home
except Exception:  # pragma: no cover - older Hermes without hermes_constants
    def get_hermes_home() -> Path:
        return Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))


STATES = ("idle", "thinking", "working", "creating", "milestone", "done", "error")

_ROOT = Path(__file__).resolve().parent
_LOCK = threading.RLock()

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
_CFG: dict = dict(_FALLBACK)
_LANG = "en"


# ── 文案（中英）────────────────────────────────────────────────────────────

TOOL_LABEL = {
    "zh": {
        "terminal": "跑命令",
        "execute_code": "跑代码",
        "read_file": "看文件",
        "write_file": "写文件",
        "patch": "改文件",
        "search_files": "翻文件",
        "web_search": "上网查",
        "web_extract": "读网页",
        "browser_exec": "开浏览器",
        "vision_analyze": "看图",
        "skill_view": "翻技能本",
        "skill_manage": "记技能",
        "memory": "记事情",
        "delegate_task": "派活给分身",
        "tool_call": "调工具",
        "tool_describe": "查工具",
        "todo_list": "理待办",
        "clarify": "等你回答",
        "cronjob_manage": "排定时任务",
        "session_search": "翻聊天记录",
    },
    "en": {
        "terminal": "Running a command",
        "execute_code": "Running code",
        "read_file": "Reading a file",
        "write_file": "Writing a file",
        "patch": "Editing a file",
        "search_files": "Searching files",
        "web_search": "Searching the web",
        "web_extract": "Reading a page",
        "browser_exec": "Driving the browser",
        "vision_analyze": "Looking at an image",
        "skill_view": "Opening a skill",
        "skill_manage": "Saving a skill",
        "memory": "Saving a note",
        "delegate_task": "Delegating",
        "tool_call": "Calling a tool",
        "tool_describe": "Inspecting a tool",
        "todo_list": "Planning tasks",
        "clarify": "Waiting for you",
        "cronjob_manage": "Scheduling a job",
        "session_search": "Searching history",
    },
}

TEXT = {
    "zh": {
        "first": "收到消息，正在想怎么接",
        "next": "在想下一步怎么走",
        "plan": "任务清单：{done}/{total} 步",
        "milestone": "这一轮干完了：{n} 步",
        "done": "这一轮说完了",
        "idle": "待机，等你派活",
        "tool": "工具",
        "sep": "：",
    },
    "en": {
        "first": "Got your message — thinking it through",
        "next": "Thinking about the next step",
        "plan": "Plan: {done}/{total} steps",
        "milestone": "Turn finished: {n} steps",
        "done": "Turn complete",
        "idle": "Idle — waiting for work",
        "tool": "tool",
        "sep": ": ",
    },
}

CREATING_TOOLS = {
    "write_file", "patch", "skill_manage", "docx", "pptx", "xlsx",
    "pdf", "nano-pdf", "microsoft-office", "canvas-design", "image_gen",
}
CREATING_HINTS = ("image", "gen", "canvas", "comfy", "draw")
TOOL_DETAIL = ("command", "path", "query", "pattern", "name", "prompt", "goal", "url")


def _t(key, **fmt):
    text = TEXT.get(_LANG, TEXT["en"]).get(key, TEXT["en"].get(key, key))
    return text.format(**fmt) if fmt else text


# ── 配置 ────────────────────────────────────────────────────────────────

def _read_defaults() -> dict:
    cfg = dict(_FALLBACK)
    try:
        data = json.loads((_ROOT / "config.defaults.json").read_text(encoding="utf-8"))
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if v is not None})
    except Exception:
        pass
    return cfg


def _resolve_language(cfg) -> str:
    value = str(cfg.get("language") or "auto").strip().lower()
    if value in ("zh", "en"):
        return value
    # auto: follow the app language Hermes itself is set to
    try:
        from hermes_cli.config import load_config_readonly

        app_lang = str(((load_config_readonly() or {}).get("display") or {}).get("language") or "")
        app_lang = app_lang.strip().lower()
        if app_lang.startswith("zh") or app_lang.startswith("en"):
            return "zh" if app_lang.startswith("zh") else "en"
    except Exception:
        pass
    env = str(os.environ.get("LC_ALL") or os.environ.get("LANG") or "").strip().lower()
    return "zh" if env.startswith("zh") else "en"


def _load_settings(ctx) -> dict:
    """Package defaults ← plugin settings (config.yaml)."""
    cfg = _read_defaults()
    if ctx is not None:
        for key in list(cfg):
            try:
                value = ctx.get_config(key, default=None)
            except Exception:
                value = None
            if value is not None:
                cfg[key] = value
    return cfg


def _state_file() -> Path:
    cfg = _CFG.get("state_file")
    if isinstance(cfg, str) and cfg.strip():
        return Path(cfg).expanduser()
    return get_hermes_home() / "plugin-data" / PLUGIN_ID / "state.json"


def _legacy_media_exists(rel: str) -> bool:
    """True when a legacy media path points at a real file under media_dir.

    Optional slots (done / error) must not promise a clip that is not on disk:
    only use the default path when the file exists, otherwise borrow idle's.
    Explicit media_map overrides are trusted as-is.
    """
    try:
        path = Path(str(rel)).expanduser()
        if not path.is_absolute():
            path = Path(_assets_dir_value()) / path
        return path.is_file()
    except Exception:
        return False


def _media_map() -> dict:
    override = _CFG.get("media_map") if isinstance(_CFG.get("media_map"), dict) else {}
    out = {}
    for state in _LOOK_STATES:
        item = override.get(state) if isinstance(override.get(state), dict) else {}
        out[state] = {
            "video": str(item.get("video") or f"videos/{state}.mp4"),
            "poster": str(item.get("poster") or f"posters/{state}.jpg"),
        }
    # done / error are optional slots: a dedicated clip if one is configured
    # (or the default file exists on disk), otherwise they borrow idle's so an
    # older look never shows a blank avatar.
    for state in _OPTIONAL_LOOK_STATES:
        item = override.get(state) if isinstance(override.get(state), dict) else {}
        default_video = f"videos/{state}.mp4"
        default_poster = f"posters/{state}.jpg"
        own_video = item.get("video") or (
            default_video if _legacy_media_exists(default_video) else None
        )
        own_poster = item.get("poster") or (
            default_poster if _legacy_media_exists(default_poster) else None
        )
        out[state] = {
            "video": str(own_video or out["idle"]["video"]),
            "poster": str(own_poster or out["idle"]["poster"]),
        }
    return out


def _assets_dir_value() -> str:
    """Absolute media dir, so the backend half needs no config access of its own."""
    cfg = _CFG.get("media_dir")
    if isinstance(cfg, str) and cfg.strip():
        path = Path(cfg).expanduser()
        return str(path if path.is_absolute() else (_ROOT / path))
    return str(_ROOT / "assets")


_LOOK_STATES = ("idle", "thinking", "working", "creating", "milestone")
# Optional per-look slots. They are not required for a set to be complete; a
# missing file simply falls back to idle's clip.
_OPTIONAL_LOOK_STATES = ("done", "error")
_LOOK_VIDEO_EXT = (".mp4", ".webm")
_LOOK_POSTER_EXT = (".jpg", ".jpeg", ".png", ".webp")


def _looks_dir() -> Path:
    return get_hermes_home() / "plugin-data" / PLUGIN_ID / "media"


def _looks_index() -> dict:
    try:
        data = json.loads((_looks_dir() / "index.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _active_set():
    """Which look to render. Auto-rotate (interval) beats the stored active.

    Looks the user excluded from rotation (`rotate_exclude`) are never picked by
    the clock; an empty pool falls back to the stored active.
    """
    data = _looks_index()
    sets = [s for s in (data.get("sets") or []) if isinstance(s, dict) and s.get("id")]
    if not sets:
        return None
    rotate = data.get("rotate")
    if not isinstance(rotate, dict):
        rotate = {}
    excluded = {str(x) for x in (data.get("rotate_exclude") or []) if isinstance(x, str)}
    pool = [s for s in sets if str(s.get("id")) not in excluded]
    if str(rotate.get("mode") or "") == "interval" and pool:
        if len(pool) == 1:
            return pool[0]
        try:
            every = max(1, int(rotate.get("every_min") or 360))
        except Exception:
            every = 360
        return pool[int(time.time() // (every * 60)) % len(pool)]
    active = data.get("active")
    for item in sets:
        if item.get("id") == active:
            return item
    return sets[0]


def _set_media(set_id: str) -> dict:
    """Per-state media URLs for one look — only for files that exist on disk,
    so a missing clip falls through to the builtin avatar instead of a 404."""
    root = _looks_dir() / "sets" / set_id
    videos, posters = set(), set()
    try:
        for p in root.iterdir():
            if p.is_file() and p.suffix.lower() in _LOOK_VIDEO_EXT:
                videos.add(p.stem)
    except Exception:
        pass
    try:
        for p in (root / "posters").iterdir():
            if p.is_file() and p.suffix.lower() in _LOOK_POSTER_EXT:
                posters.add(p.stem)
    except Exception:
        pass
    base = f"/api/plugins/{PLUGIN_ID}/media/{set_id}/"
    out = {}
    for state in _LOOK_STATES:
        out[state] = {
            "video": f"{base}{state}?kind=video" if state in videos else None,
            "poster": f"{base}{state}?kind=poster" if state in posters else None,
        }
    # Optional slots: use the look's own clip when it exists, else borrow idle's.
    for state in _OPTIONAL_LOOK_STATES:
        out[state] = {
            "video": f"{base}{state}?kind=video" if state in videos else out["idle"]["video"],
            "poster": f"{base}{state}?kind=poster" if state in posters else out["idle"]["poster"],
        }
    return out


def _flag(key: str) -> bool:
    """Bool setting with a forgiving reader: config values can arrive as
    bool, "false"/"0"/"no", or be absent (→ True)."""
    value = _CFG.get(key, True)
    if isinstance(value, str):
        return value.strip().lower() not in ("0", "false", "no", "off", "")
    return bool(value)


def _ui() -> dict:
    """Presentation config the frontend needs (also served by /state)."""
    name = str(_CFG.get("display_name") or _FALLBACK["display_name"]).strip() or _FALLBACK["display_name"]
    avatar = "media" if str(_CFG.get("avatar") or "").strip().lower() == "media" else "builtin"
    # A look wins over the legacy media_map: uploading one is the whole point,
    # and it must take effect without also flipping the avatar setting.
    look = _active_set()
    set_info = None
    if look:
        avatar = "media"
        set_info = {"id": look.get("id"), "name": look.get("name") or look.get("id")}
    return {
        "name": name,
        "tagline": str(_CFG.get("tagline") or ""),
        "language": _LANG,
        "avatar": avatar,
        "assets_dir": _assets_dir_value(),
        "media": _set_media(look["id"]) if look else _media_map(),
        "set": set_info,
        # Optional blocks the user can switch off. Missing = on (old backends
        # and old settings must never hide a block by accident).
        "show": {
            "context": _flag("show_context"),
            "stats": _flag("show_session_stats"),
            "todos": _flag("show_todos"),
            "preview": _flag("show_preview"),
            "plan": _flag("show_plan"),
            "history": _flag("show_history"),
        },
    }


def _short(text, limit=34):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _load() -> dict:
    try:
        data = json.loads(_state_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _turn_tools(old) -> int:
    try:
        return int(old.get("turn_tools") or 0)
    except Exception:
        return 0


def _write(state, task, turn_tools=None, tasks=None, live=None, bg=False,
           tasks_owner=None, tasks_session=None, drop_session_tasks=False):
    """Write one snapshot. Same semantics as before, so the frontend rules hold."""
    with _LOCK:
        old = _load()
        explicit_tasks = tasks is not None
        if tasks is None:
            tasks = old.get("tasks") if isinstance(old.get("tasks"), list) else []
        else:
            tasks = list(tasks)
        hist = old.get("history") if isinstance(old.get("history"), list) else []
        now_iso = datetime.now().astimezone().isoformat(timespec="seconds")

        # Task-card change time: only bumped when the plan really changes.
        prev_tasks = old.get("tasks") if isinstance(old.get("tasks"), list) else []
        tasks_ts = old.get("tasks_ts") or now_iso
        if tasks != prev_tasks:
            tasks_ts = now_iso

        owner = str(old.get("tasks_owner") or "")
        if tasks != prev_tasks and tasks_owner is not None:
            owner = str(tasks_owner)

        by_sess = old.get("tasks_by_session")
        by_sess = {k: v for k, v in by_sess.items()
                   if isinstance(k, str) and isinstance(v, dict) and isinstance(v.get("tasks"), list)} \
            if isinstance(by_sess, dict) else {}
        sid = str(tasks_session or "")
        if explicit_tasks and sid:
            if tasks:
                prev = by_sess.get(sid) or {}
                same = prev.get("tasks") == tasks
                by_sess[sid] = {"tasks": tasks, "ts": prev.get("ts") if same and prev.get("ts") else now_iso}
            else:
                by_sess.pop(sid, None)
        if drop_session_tasks and sid:
            by_sess.pop(sid, None)

        cutoff = (datetime.now().astimezone() - timedelta(days=3)).isoformat(timespec="seconds")
        keep = [(k, v) for k, v in by_sess.items() if str(v.get("ts") or "") >= cutoff]
        keep.sort(key=lambda kv: str(kv[1].get("ts") or ""), reverse=True)
        by_sess = dict(keep[:12])

        if state in ("working", "creating") and task and (not hist or hist[0].get("t") != task):
            hist = ([{"t": task, "at": now_iso}] + hist)[:8]

        ui = _ui()
        data = {
            "state": state,
            "task": task,
            "tasks": tasks,
            "tasks_ts": tasks_ts,
            "tasks_owner": owner,
            "tasks_by_session": by_sess,
            "history": hist,
            "updated": now_iso,
            "source": "plugin",
            "turn_tools": _turn_tools(old) if turn_tools is None else int(turn_tools),
            "live": bool(old.get("live", True)) if live is None else bool(live),
            "bg": bool(bg),
            "display_name": ui["name"],
            "ui": ui,
        }

        path = _state_file()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = str(path) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except Exception:
            pass

    # Push to a connected Desktop / webapp; no client = no-op, never break the turn.
    try:
        from hermes_cli.plugin_events import broadcast_plugin_event
        broadcast_plugin_event(PLUGIN_ID, "state", data)
    except Exception:
        pass


def _key_is_path(detail):
    """Only path-like args get their directory stripped (commands contain '/')."""
    if not isinstance(detail, str):
        return False
    text = detail.strip()
    if not text or " " in text:
        return False
    return text.startswith("/") or text.startswith("~") or (len(text) > 2 and text[1] == ":")


def _tool_task(name, args):
    label = TOOL_LABEL.get(_LANG, TOOL_LABEL["en"]).get(name, name)
    args = args if isinstance(args, dict) else {}
    detail = ""
    for key in TOOL_DETAIL:
        if args.get(key):
            detail = args[key]
            break
    if _key_is_path(detail):
        detail = detail.rstrip("/\\").split("/")[-1].split("\\")[-1]
    return f"{label}{_t('sep')}{_short(detail)}" if detail else label


def _msg_text(user_message):
    """pre_llm_call's user_message → one short line, used as the turn placeholder."""
    m = user_message
    text = ""
    if isinstance(m, str):
        text = m
    elif isinstance(m, list):
        parts = []
        for part in m:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                c = part.get("content") or part.get("text")
                if isinstance(c, str):
                    parts.append(c)
        text = " ".join(parts)
    elif isinstance(m, dict):
        text = str(m.get("content") or m.get("text") or "")
    text = " ".join(str(text).split())
    if not text:
        return ""
    return text[:36] + ("…" if len(text) > 36 else "")


def _plan_items(todos):
    out = []
    for it in todos:
        if not isinstance(it, dict):
            continue
        content = str(it.get("content") or "").strip()
        if not content:
            continue
        status = str(it.get("status") or "pending")
        out.append({
            "id": str(it.get("id") or ""),
            "t": content,
            "s": status,
            "done": status == "completed",
            "lvl": 1 if it.get("parent") else 0,
        })
    return out


def _merge_plan(old, new):
    # The "turn" row is this turn's request placeholder, not a plan item: once a
    # real plan is merged in, the placeholder must be gone, not sit in front of
    # it as a permanent in-progress step (it read "继续干 · 0/3" forever).
    base = [x for x in old if x.get("id") != "turn"]
    by_id = {x.get("id"): i for i, x in enumerate(base) if x.get("id")}
    merged = list(base)
    for item in new:
        idx = by_id.get(item.get("id")) if item.get("id") else None
        if idx is None:
            merged.append(item)
        else:
            merged[idx] = item
    return merged


def _is_creating(name):
    n = str(name or "").lower()
    if n in CREATING_TOOLS:
        return True
    return any(h in n for h in CREATING_HINTS)


def _task_label(name, args, tasks):
    if name == "todo_list" and tasks:
        done = sum(1 for x in tasks if x.get("done"))
        return _t("plan", done=done, total=len(tasks))
    return _tool_task(name, args)


# ── hooks ───────────────────────────────────────────────────────────────

def _on_pre_llm_call(session_id="", user_message=None, is_first_turn=False, platform="", **kw):
    try:
        first = bool(is_first_turn)
        old = _load()
        clear = first and str(old.get("state") or "idle") in ("idle", "done", "milestone", "error")
        cur_tasks = old.get("tasks") if isinstance(old.get("tasks"), list) else []
        plat = str(platform or "").lower()
        seed = "" if any(k in plat for k in ("cron", "subagent", "batch")) else _msg_text(user_message)
        placeholder = [{"id": "turn", "t": seed, "s": "in_progress", "done": False, "lvl": 0}] if seed else []
        if clear:
            tasks = placeholder
        elif not cur_tasks:
            tasks = placeholder or None
        else:
            tasks = None
        _write(
            "thinking",
            _t("first") if first else _t("next"),
            turn_tools=0 if first else None,
            tasks=tasks,
            live=True,
            tasks_session=str(session_id or ""),
        )
    except Exception:
        pass
    return None


def _on_pre_tool_call(tool_name="", args=None, session_id="", **kw):
    try:
        old_state = _load()
        bg = not old_state.get("live", True)
        name = tool_name or _t("tool")
        if not isinstance(args, dict):
            args = {}
        n = _turn_tools(old_state) + 1
        tasks = None
        tasks_owner = None
        if name == "todo_list":
            todos = args.get("todos")
            if isinstance(todos, list) and todos:
                items = _plan_items(todos)
                base = old_state.get("tasks") if isinstance(old_state.get("tasks"), list) else []
                sid = str(session_id or "")
                same_owner = bool(sid) and sid == str(old_state.get("tasks_owner") or "")
                tasks = _merge_plan(base, items) if args.get("merge") and same_owner else items
                tasks_owner = sid
        _write(
            "creating" if _is_creating(name) else "working",
            _task_label(name, args, tasks),
            turn_tools=n,
            tasks=tasks,
            bg=bg,
            tasks_owner=tasks_owner,
            tasks_session=str(session_id or ""),
        )
    except Exception:
        pass
    return None


def _on_post_llm_call(session_id="", **kw):
    try:
        old = _load()
        cur_tasks = old.get("tasks") if isinstance(old.get("tasks"), list) else []
        leftover = [] if (len(cur_tasks) == 1 and cur_tasks[0].get("id") == "turn") else None
        n = _turn_tools(old)
        sid = str(session_id or "")
        by = old.get("tasks_by_session") if isinstance(old.get("tasks_by_session"), dict) else {}
        mine = by.get(sid) if sid else None
        mine_tasks = mine.get("tasks") if isinstance(mine, dict) and isinstance(mine.get("tasks"), list) else []
        drop_mine = len(mine_tasks) == 1 and mine_tasks[0].get("id") == "turn"
        if n >= MILESTONE_TOOLS:
            _write("milestone", _t("milestone", n=n), turn_tools=0, tasks=leftover, live=False,
                   tasks_session=sid, drop_session_tasks=drop_mine)
        else:
            _write("done", _t("done"), turn_tools=0, tasks=leftover, live=False,
                   tasks_session=sid, drop_session_tasks=drop_mine)
    except Exception:
        pass
    return None


def _on_session_end(session_id="", **kw):
    try:
        old = _load()
        try:
            age = (datetime.now().astimezone() - datetime.fromisoformat(str(old.get("updated", "")))).total_seconds()
        except Exception:
            age = 99999
        if age > 120:
            _write("idle", _t("idle"), turn_tools=0, live=False)
    except Exception:
        pass
    return None


def register(ctx):
    global _CFG, _LANG
    try:
        _CFG = _load_settings(ctx)
        _LANG = _resolve_language(_CFG)
    except Exception:
        _CFG = _read_defaults()
        _LANG = "en"
    ctx.register_hook("pre_llm_call", _on_pre_llm_call)
    ctx.register_hook("pre_tool_call", _on_pre_tool_call)
    ctx.register_hook("post_llm_call", _on_post_llm_call)
    ctx.register_hook("on_session_end", _on_session_end)
