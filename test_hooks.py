"""Regression probes for the agent half (`__init__.py`).

The dashboard half has its own suites (`dashboard/test_sets.py`,
`dashboard/test_todos.py`). This one pins the layer that runs on every single
turn: the four lifecycle hooks, the snapshot they write, and the settings /
presentation the frontend reads out of it.

Why it matters: `pre_tool_call` is a policy hook — a callback that raises BLOCKS
the tool, so "never raise, always return None" is a hard invariant, not a style
choice. The rest are contracts the desktop half relies on (key names, when
`tasks_ts` moves, how a plan is captured and dropped), and they are exactly the
things an innocent refactor breaks silently.

Everything runs against a throwaway HERMES_HOME: the module's
`get_hermes_home` is patched, so no test can touch the real state file.

Run: python3 -m unittest test_hooks -v   (from the plugin root)
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent

_spec = importlib.util.spec_from_file_location("hsr_agent_under_test", ROOT / "__init__.py")
assert _spec is not None and _spec.loader is not None
agent = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(agent)

PLUGIN_YAML = (ROOT / "plugin.yaml").read_text(encoding="utf-8")

# Keys the desktop half reads off the snapshot (desktop/plugin.js). Dropping one
# of these blanks a card without any error anywhere.
SNAPSHOT_KEYS = {
    "state", "task", "tasks", "tasks_ts", "tasks_owner", "tasks_by_session",
    "history", "updated", "source", "turn_tools", "live", "bg",
    "display_name", "ui",
}


def _yaml_list_after(header: str) -> list[str]:
    """Tiny reader for the `key:\n  - item` shape in plugin.yaml (no PyYAML)."""
    lines = PLUGIN_YAML.splitlines()
    try:
        start = lines.index(f"{header}:")
    except ValueError:  # pragma: no cover - manifest must have it
        return []
    out = []
    for line in lines[start + 1:]:
        if not line.startswith("  - "):
            break
        out.append(line[4:].strip())
    return out


def _yaml_block_keys(header: str) -> list[str]:
    """Two-space keys of a nested mapping block in plugin.yaml."""
    lines = PLUGIN_YAML.splitlines()
    try:
        start = lines.index(f"{header}:")
    except ValueError:  # pragma: no cover
        return []
    out = []
    for line in lines[start + 1:]:
        if line and not line.startswith(" "):
            break
        m = re.match(r"^  ([a-z0-9_]+):\s*$", line)
        if m:
            out.append(m.group(1))
    return out


class RailTestCase(unittest.TestCase):
    """Isolated home + known settings for every test."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.state_path = self.home / "plugin-data" / agent.PLUGIN_ID / "state.json"
        self._patches = [
            patch.object(agent, "get_hermes_home", lambda: self.home),
            patch.object(agent, "_CFG", agent._read_defaults()),
            patch.object(agent, "_LANG", "zh"),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self._patches):
            p.stop()
        self._tmp.cleanup()

    # ── helpers ────────────────────────────────────────────────────────
    def state(self) -> dict:
        return json.loads(self.state_path.read_text(encoding="utf-8"))

    def seed_state(self, **fields) -> dict:
        data = {
            "state": "idle", "task": "", "tasks": [], "tasks_ts": "",
            "tasks_owner": "", "tasks_by_session": {}, "history": [],
            "updated": datetime.now().astimezone().isoformat(timespec="seconds"),
            "source": "plugin", "turn_tools": 0, "live": True, "bg": False,
        }
        data.update(fields)
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return data


# ── register(): the surface Hermes actually wires up ────────────────────

class RegisterSurfaceTests(RailTestCase):
    def test_registers_exactly_the_hooks_the_manifest_declares(self) -> None:
        registered: dict = {}

        class Ctx:
            def register_hook(self, name, fn):
                registered[name] = fn

            def get_config(self, key, default=None):
                return default

        agent.register(Ctx())
        self.assertEqual(set(registered), set(_yaml_list_after("provides_hooks")))
        # Every wired callback is callable with no arguments and returns None.
        for name, fn in registered.items():
            self.assertIsNone(fn(), msg=name)

    def test_every_declared_hook_has_a_callback(self) -> None:
        for hook in _yaml_list_after("provides_hooks"):
            # Naming convention: pre_llm_call -> _on_pre_llm_call, but
            # on_session_end -> _on_session_end (the "on" is not doubled).
            attr = f"_on_{hook[3:] if hook.startswith('on_') else hook}"
            self.assertTrue(callable(getattr(agent, attr, None)),
                            msg=f"plugin.yaml declares {hook} but __init__.py has no {attr}")

    def test_config_schema_and_defaults_agree(self) -> None:
        # A setting that exists in only one place is a dead switch: either the
        # rail never reads it, or the plugin advertises a knob that does nothing.
        self.assertEqual(set(_yaml_block_keys("config_schema")), set(agent._FALLBACK))

    def test_settings_are_read_from_the_host(self) -> None:
        values = {"display_name": "艾玛", "tagline": "值班中", "language": "zh",
                  "avatar": "media", "media_dir": "/tmp/looks", "state_file": ""}

        class Ctx:
            def register_hook(self, name, fn):
                pass

            def get_config(self, key, default=None):
                return values.get(key, default)

        agent.register(Ctx())
        self.assertEqual(agent._CFG["display_name"], "艾玛")
        self.assertEqual(agent._LANG, "zh")
        self.assertEqual(agent._ui()["name"], "艾玛")

    def test_broken_config_does_not_break_registration(self) -> None:
        seen: list = []

        class Ctx:
            def register_hook(self, name, fn):
                seen.append(name)

            def get_config(self, key, default=None):
                raise RuntimeError("config backend down")

        agent.register(Ctx())
        self.assertEqual(len(seen), len(_yaml_list_after("provides_hooks")))
        self.assertEqual(agent._CFG["display_name"], "Hermes")  # package default


# ── the snapshot: keys and bookkeeping the frontend depends on ─────────

class SnapshotTests(RailTestCase):
    def test_snapshot_carries_every_key_the_frontend_reads(self) -> None:
        agent._write("working", "跑命令：ls")
        self.assertEqual(set(self.state()), SNAPSHOT_KEYS)
        self.assertEqual(self.state()["source"], "plugin")

    def test_write_is_atomic_and_leaves_no_temp_file(self) -> None:
        agent._write("working", "x")
        self.assertEqual([p.name for p in self.state_path.parent.iterdir()], ["state.json"])

    def test_unwritable_state_path_never_raises(self) -> None:
        # A directory in place of the file: os.replace fails, the hook must not.
        self.state_path.mkdir(parents=True)
        self.assertIsNone(agent._on_pre_tool_call(tool_name="read_file", args={}))

    def test_history_is_deduped_and_capped(self) -> None:
        for i in range(12):
            agent._write("working", f"step {i}")
        hist = self.state()["history"]
        self.assertEqual(len(hist), 8)
        self.assertEqual(hist[0]["t"], "step 11")  # newest first
        # Repeating the same task must not push a duplicate row.
        agent._write("working", "step 11")
        self.assertEqual(len(self.state()["history"]), 8)

    def test_idle_and_done_states_do_not_touch_history(self) -> None:
        agent._write("done", "这一轮说完了")
        self.assertEqual(self.state()["history"], [])

    def test_tasks_ts_only_moves_when_the_plan_changes(self) -> None:
        old_ts = "2020-01-01T00:00:00+08:00"
        plan = [{"id": "1", "t": "x", "done": False}]
        self.seed_state(tasks=plan, tasks_ts=old_ts)
        agent._write("working", "b")  # plan untouched → timestamp stays put
        self.assertEqual(self.state()["tasks_ts"], old_ts)
        agent._write("working", "c", tasks=[{"id": "1", "t": "x", "done": True}])
        self.assertNotEqual(self.state()["tasks_ts"], old_ts)
        # Two writes in the same second must still be a distinct, newer value.
        self.assertGreater(self.state()["tasks_ts"], old_ts)

    def test_tasks_owner_only_follows_a_real_plan_change(self) -> None:
        plan = [{"id": "1", "t": "x", "done": False}]
        agent._write("working", "a", tasks=plan, tasks_owner="s1", tasks_session="s1")
        agent._write("working", "b", tasks=plan, tasks_owner="s2", tasks_session="s2")
        self.assertEqual(self.state()["tasks_owner"], "s1")  # unchanged plan
        agent._write("working", "c", tasks=plan + [{"id": "2", "t": "y", "done": False}],
                     tasks_owner="s2", tasks_session="s2")
        self.assertEqual(self.state()["tasks_owner"], "s2")

    def test_per_session_plans_are_capped_and_age_out(self) -> None:
        old = (datetime.now().astimezone() - timedelta(days=4)).isoformat(timespec="seconds")
        fresh = (datetime.now().astimezone() - timedelta(hours=1)).isoformat(timespec="seconds")
        by_sess = {f"old{i}": {"tasks": [{"id": "1", "t": "x", "done": False}], "ts": old}
                   for i in range(3)}
        by_sess.update({f"s{i}": {"tasks": [{"id": "1", "t": "x", "done": False}], "ts": fresh}
                        for i in range(20)})
        self.seed_state(tasks_by_session=by_sess)
        agent._write("working", "x")
        kept = self.state()["tasks_by_session"]
        self.assertEqual(len(kept), 12)
        self.assertFalse([k for k in kept if k.startswith("old")])

    def test_malformed_state_file_is_treated_as_empty(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text("{not json", encoding="utf-8")
        agent._on_pre_tool_call(tool_name="read_file", args={})
        self.assertEqual(self.state()["turn_tools"], 1)


# ── pre_llm_call ───────────────────────────────────────────────────────

class PreLlmCallTests(RailTestCase):
    def test_first_turn_resets_the_step_counter_and_seeds_the_message(self) -> None:
        self.seed_state(turn_tools=7, state="done")
        agent._on_pre_llm_call(session_id="s1", user_message="搞 status-rail", is_first_turn=True)
        data = self.state()
        self.assertEqual(data["state"], "thinking")
        self.assertEqual(data["turn_tools"], 0)
        self.assertTrue(data["live"])
        self.assertEqual(data["tasks"][0]["t"], "搞 status-rail")
        self.assertEqual(data["tasks"][0]["id"], "turn")

    def test_mid_turn_call_keeps_the_step_counter(self) -> None:
        self.seed_state(turn_tools=5, state="working")
        agent._on_pre_llm_call(session_id="s1", user_message="继续", is_first_turn=False)
        self.assertEqual(self.state()["turn_tools"], 5)
        self.assertEqual(self.state()["state"], "thinking")

    def test_cron_and_subagent_turns_do_not_seed_a_placeholder(self) -> None:
        for platform in ("cron", "subagent", "batch"):
            self.seed_state(state="done")
            agent._on_pre_llm_call(session_id="c1", user_message="daily digest",
                                   is_first_turn=True, platform=platform)
            self.assertEqual(self.state()["tasks"], [], msg=platform)

    def test_a_running_plan_survives_a_new_turn(self) -> None:
        plan = [{"id": "1", "t": "摸底", "done": True}, {"id": "2", "t": "写测试", "done": False}]
        self.seed_state(state="working", tasks=plan)
        agent._on_pre_llm_call(session_id="s1", user_message="next", is_first_turn=True)
        self.assertEqual(self.state()["tasks"], plan)

    def test_a_settled_turn_starts_from_the_new_request(self) -> None:
        # Settled snapshot + first turn of a new one → the card shows what was
        # just asked, not the previous turn's finished plan. (Known trade-off:
        # this also overwrites this session's entry in tasks_by_session; the
        # plan comes back as soon as the agent calls todo_list again.)
        plan = [{"id": "1", "t": "摸底", "done": True}]
        self.seed_state(state="done", tasks=plan)
        agent._on_pre_llm_call(session_id="s1", user_message="搞 status-rail", is_first_turn=True)
        self.assertEqual([t["id"] for t in self.state()["tasks"]], ["turn"])

    def test_placeholder_is_truncated_and_flattened(self) -> None:
        agent._on_pre_llm_call(session_id="s1",
                               user_message="  line one\n\nline two " + "x" * 60,
                               is_first_turn=True)
        seed = self.state()["tasks"][0]["t"]
        self.assertNotIn("\n", seed)
        self.assertLessEqual(len(seed), 37)
        self.assertTrue(seed.endswith("…"))

    def test_list_and_dict_messages_are_understood(self) -> None:
        agent._on_pre_llm_call(session_id="s1", is_first_turn=True,
                               user_message=[{"content": "from dict"}, "from str"])
        self.assertEqual(self.state()["tasks"][0]["t"], "from dict from str")
        self.seed_state(state="done")  # next call must start a fresh turn
        agent._on_pre_llm_call(session_id="s1", is_first_turn=True,
                               user_message={"text": "dict message"})
        self.assertEqual(self.state()["tasks"][0]["t"], "dict message")


# ── pre_tool_call ──────────────────────────────────────────────────────

class PreToolCallTests(RailTestCase):
    def test_increments_steps_and_marks_working(self) -> None:
        agent._on_pre_tool_call(tool_name="read_file", args={"path": "/root/x/a.py"}, session_id="s1")
        data = self.state()
        self.assertEqual(data["turn_tools"], 1)
        self.assertEqual(data["state"], "working")
        self.assertEqual(data["task"], "看文件：a.py")
        agent._on_pre_tool_call(tool_name="read_file", args={"path": "/root/x/a.py"}, session_id="s1")
        self.assertEqual(self.state()["turn_tools"], 2)

    def test_writing_tools_are_creating(self) -> None:
        for name in ("write_file", "patch", "skill_manage", "image_gen"):
            agent._on_pre_tool_call(tool_name=name, args={}, session_id="s1")
            self.assertEqual(self.state()["state"], "creating", msg=name)

    def test_paths_lose_their_directory_but_commands_do_not(self) -> None:
        cases = {
            "/root/.hermes/plugins/hermes-status-rail/__init__.py": "__init__.py",
            "~/notes/todo.md": "todo.md",
            "C:\\Users\\lee\\plan.txt": "plan.txt",
            "cat /etc/hosts 2>/dev/null": "cat /etc/hosts 2>/dev/null",
        }
        for value, expected in cases.items():
            self.assertEqual(agent._tool_task("read_file", {"path": value}),
                             f"看文件：{expected}", msg=value)
            self.assertEqual(agent._tool_task("terminal", {"command": value}),
                             f"跑命令：{expected}", msg=value)

    def test_unknown_tools_fall_back_to_their_raw_name(self) -> None:
        self.assertEqual(agent._tool_task("some_new_tool", {}), "some_new_tool")

    def test_todo_list_captures_the_plan(self) -> None:
        todos = [
            {"id": "1", "content": "摸底", "status": "completed"},
            {"id": "2", "content": "写测试", "status": "in_progress", "parent": "1"},
        ]
        agent._on_pre_tool_call(tool_name="todo_list", args={"todos": todos, "merge": False},
                                session_id="s1")
        data = self.state()
        self.assertEqual([t["id"] for t in data["tasks"]], ["1", "2"])
        self.assertEqual([t["done"] for t in data["tasks"]], [True, False])
        self.assertEqual([t["lvl"] for t in data["tasks"]], [0, 1])
        self.assertEqual(data["tasks_owner"], "s1")
        self.assertEqual(data["task"], "任务清单：1/2 步")
        self.assertIn("s1", data["tasks_by_session"])

    def test_merge_only_applies_to_the_same_session(self) -> None:
        first = [{"id": "1", "content": "摸底", "status": "completed"}]
        agent._on_pre_tool_call(tool_name="todo_list", args={"todos": first}, session_id="s1")
        # Same session + merge → the existing row is updated in place.
        upd = [{"id": "1", "content": "摸底", "status": "completed"},
               {"id": "2", "content": "写测试", "status": "pending"}]
        agent._on_pre_tool_call(tool_name="todo_list", args={"todos": upd, "merge": True},
                                session_id="s1")
        self.assertEqual(len(self.state()["tasks"]), 2)
        # Different session + merge → its own plan replaces the card.
        agent._on_pre_tool_call(tool_name="todo_list",
                                args={"todos": [{"id": "9", "content": "别的会话"}], "merge": True},
                                session_id="s2")
        self.assertEqual([t["id"] for t in self.state()["tasks"]], ["9"])
        self.assertEqual(self.state()["tasks_owner"], "s2")

    def test_merge_never_drops_rows_that_were_not_resent(self) -> None:
        rows = [{"id": "1", "content": "a", "status": "completed"},
                {"id": "2", "content": "b", "status": "completed"},
                {"id": "3", "content": "c", "status": "in_progress"}]
        agent._on_pre_tool_call(tool_name="todo_list", args={"todos": rows}, session_id="s1")
        agent._on_pre_tool_call(tool_name="todo_list",
                                args={"todos": [{"id": "3", "content": "c", "status": "completed"}],
                                      "merge": True}, session_id="s1")
        tasks = self.state()["tasks"]
        self.assertEqual([t["id"] for t in tasks], ["1", "2", "3"])
        self.assertEqual(self.state()["task"], "任务清单：3/3 步")

    def test_a_real_plan_replaces_the_request_placeholder(self) -> None:
        # Turn 1 builds a plan, turn 2 starts from its request line, then the
        # agent updates the same card with merge=True. The request line must not
        # survive as a permanent "in progress" step.
        first = [{"id": "1", "content": "摸底", "status": "completed"},
                 {"id": "2", "content": "写测试", "status": "pending"}]
        agent._on_pre_llm_call(session_id="s1", user_message="大活", is_first_turn=True)
        agent._on_pre_tool_call(tool_name="todo_list", args={"todos": first}, session_id="s1")
        agent._on_post_llm_call(session_id="s1")

        agent._on_pre_llm_call(session_id="s1", user_message="继续干", is_first_turn=True)
        self.assertEqual([t["id"] for t in self.state()["tasks"]], ["turn"])

        agent._on_pre_tool_call(tool_name="todo_list", session_id="s1", args={
            "todos": [{"id": "1", "content": "摸底", "status": "completed"},
                      {"id": "2", "content": "写测试", "status": "completed"}],
            "merge": True})
        self.assertEqual([t["id"] for t in self.state()["tasks"]], ["1", "2"])
        self.assertEqual(self.state()["task"], "任务清单：2/2 步")

    def test_junk_arguments_never_raise(self) -> None:
        for args in (None, "not a dict", [], {"todos": "nope"}, {"todos": [None, {}, {"content": ""}]}):
            self.assertIsNone(agent._on_pre_tool_call(tool_name="todo_list", args=args, session_id="s1"))
            self.assertIsNone(agent._on_pre_tool_call(tool_name=None, args=args))
        self.assertEqual(self.state()["tasks"], [])

    def test_a_broken_state_read_cannot_block_a_tool(self) -> None:
        with patch.object(agent, "_load", side_effect=RuntimeError("boom")):
            self.assertIsNone(agent._on_pre_tool_call(tool_name="terminal", args={"command": "ls"}))

    def test_bg_flag_tracks_liveness(self) -> None:
        self.seed_state(live=False)
        agent._on_pre_tool_call(tool_name="terminal", args={}, session_id="s1")
        self.assertTrue(self.state()["bg"])


# ── post_llm_call ──────────────────────────────────────────────────────

class PostLlmCallTests(RailTestCase):
    def _run_tools(self, n: int) -> None:
        for _ in range(n):
            agent._on_pre_tool_call(tool_name="read_file", args={"path": "/root/a"}, session_id="s1")

    def test_eight_steps_is_a_milestone(self) -> None:
        agent._on_pre_llm_call(session_id="s1", is_first_turn=True, user_message="go")
        self._run_tools(agent.MILESTONE_TOOLS)
        agent._on_post_llm_call(session_id="s1")
        data = self.state()
        self.assertEqual(data["state"], "milestone")
        self.assertEqual(data["turn_tools"], 0)
        self.assertFalse(data["live"])
        self.assertIn("8", data["task"])

    def test_short_turns_end_in_done(self) -> None:
        self._run_tools(agent.MILESTONE_TOOLS - 1)
        agent._on_post_llm_call(session_id="s1")
        self.assertEqual(self.state()["state"], "done")
        self.assertEqual(self.state()["turn_tools"], 0)

    def test_placeholder_task_is_dropped_at_turn_end(self) -> None:
        agent._on_pre_llm_call(session_id="s1", is_first_turn=True, user_message="搞 status-rail")
        self.assertEqual(len(self.state()["tasks"]), 1)
        agent._on_post_llm_call(session_id="s1")
        self.assertEqual(self.state()["tasks"], [])
        self.assertEqual(self.state()["tasks_by_session"], {})

    def test_a_real_plan_survives_the_turn(self) -> None:
        plan = [{"id": "1", "content": "摸底", "status": "completed"}]
        agent._on_pre_tool_call(tool_name="todo_list", args={"todos": plan}, session_id="s1")
        agent._on_post_llm_call(session_id="s1")
        self.assertEqual([t["id"] for t in self.state()["tasks"]], ["1"])
        self.assertIn("s1", self.state()["tasks_by_session"])

    def test_another_sessions_placeholder_is_left_alone(self) -> None:
        agent._on_pre_llm_call(session_id="s2", is_first_turn=True, user_message="other")
        agent._on_pre_llm_call(session_id="s1", is_first_turn=False, user_message="mine")
        agent._on_post_llm_call(session_id="s1")
        self.assertIn("s2", self.state()["tasks_by_session"])


# ── on_session_end ─────────────────────────────────────────────────────

class SessionEndTests(RailTestCase):
    def test_recent_activity_is_not_overwritten_with_idle(self) -> None:
        self.seed_state(state="done", task="这一轮说完了")
        agent._on_session_end(session_id="s1")
        self.assertEqual(self.state()["state"], "done")

    def test_a_stale_snapshot_goes_idle(self) -> None:
        stale = (datetime.now().astimezone() - timedelta(minutes=5)).isoformat(timespec="seconds")
        self.seed_state(state="done", updated=stale)
        agent._on_session_end(session_id="s1")
        data = self.state()
        self.assertEqual(data["state"], "idle")
        self.assertFalse(data["live"])
        self.assertEqual(data["turn_tools"], 0)


# ── presentation / settings resolution ─────────────────────────────────

class PresentationTests(RailTestCase):
    def test_ui_block_defaults(self) -> None:
        ui = agent._ui()
        self.assertEqual(set(ui), {"name", "tagline", "language", "avatar",
                                   "assets_dir", "media", "set", "show"})
        self.assertEqual(ui["show"], {"context": True, "stats": True, "todos": True,
                                      "preview": True, "plan": True, "history": True})
        self.assertEqual(ui["name"], "Hermes")
        self.assertEqual(ui["avatar"], "builtin")
        self.assertIsNone(ui["set"])
        self.assertEqual(set(ui["media"]),
                         {"idle", "thinking", "working", "creating", "milestone", "done", "error"})
        self.assertEqual(ui["media"]["done"], ui["media"]["idle"])

    def test_a_look_beats_the_avatar_setting(self) -> None:
        media = self.home / "plugin-data" / agent.PLUGIN_ID / "media"
        (media / "sets" / "night").mkdir(parents=True)
        (media / "sets" / "night" / "thinking.mp4").write_bytes(b"\x00")
        (media / "index.json").write_text(
            json.dumps({"sets": [{"id": "night", "name": "Night"}], "active": "night"}),
            encoding="utf-8")
        ui = agent._ui()
        self.assertEqual(ui["avatar"], "media")
        self.assertEqual(ui["set"], {"id": "night", "name": "Night"})
        # Only files that exist get a URL, so a missing clip falls back to the
        # builtin avatar instead of 404ing in a <video> tag.
        self.assertIsNotNone(ui["media"]["thinking"]["video"])
        self.assertIsNone(ui["media"]["working"]["video"])

    def test_optional_slots_use_own_clip_or_fall_back_to_idle(self) -> None:
        media = self.home / "plugin-data" / agent.PLUGIN_ID / "media"
        (media / "sets" / "night").mkdir(parents=True)
        (media / "sets" / "night" / "idle.mp4").write_bytes(b"\x00")
        (media / "sets" / "night" / "done.mp4").write_bytes(b"\x00")
        (media / "index.json").write_text(
            json.dumps({"sets": [{"id": "night", "name": "Night"}], "active": "night"}),
            encoding="utf-8")
        ui = agent._ui()
        self.assertEqual(
            ui["media"]["done"]["video"],
            "/api/plugins/hermes-status-rail/media/night/done?kind=video",
        )
        # error has no file of its own yet → borrows idle's clip
        self.assertEqual(ui["media"]["error"], ui["media"]["idle"])

    def test_legacy_media_map_optional_slot_override(self) -> None:
        agent._CFG["media_map"] = {"done": {"video": "videos/finish.mp4"}}
        out = agent._media_map()
        self.assertEqual(out["done"]["video"], "videos/finish.mp4")
        self.assertEqual(out["done"]["poster"], out["idle"]["poster"])
        self.assertEqual(out["error"], out["idle"])

    def test_legacy_optional_slot_uses_file_without_override(self) -> None:
        media = self.home / "media"
        (media / "videos").mkdir(parents=True)
        (media / "posters").mkdir(parents=True)
        (media / "videos" / "idle.mp4").write_bytes(b"\x00")
        (media / "videos" / "done.mp4").write_bytes(b"\x00")
        (media / "posters" / "done.jpg").write_bytes(b"\x00")
        agent._CFG["media_dir"] = str(media)
        out = agent._media_map()
        self.assertEqual(out["done"]["video"], "videos/done.mp4")
        self.assertEqual(out["done"]["poster"], "posters/done.jpg")
        # error has no file of its own → still borrows idle
        self.assertEqual(out["error"], out["idle"])

    def test_legacy_optional_slot_missing_file_falls_back_to_idle(self) -> None:
        media = self.home / "media"
        (media / "videos").mkdir(parents=True)
        (media / "posters").mkdir(parents=True)
        (media / "videos" / "idle.mp4").write_bytes(b"\x00")
        (media / "posters" / "idle.jpg").write_bytes(b"\x00")
        # only the poster exists for done; the video is missing
        (media / "posters" / "done.jpg").write_bytes(b"\x00")
        agent._CFG["media_dir"] = str(media)
        out = agent._media_map()
        self.assertEqual(out["done"]["video"], out["idle"]["video"])
        self.assertEqual(out["done"]["poster"], "posters/done.jpg")

    def test_rotation_pool_skips_excluded_looks(self) -> None:
        media = self.home / "plugin-data" / agent.PLUGIN_ID / "media"
        media.mkdir(parents=True)
        (media / "index.json").write_text(json.dumps({
            "sets": [{"id": "a"}, {"id": "b"}],
            "active": "a",
            "rotate": {"mode": "interval", "every_min": 60},
            "rotate_exclude": ["a"],
        }), encoding="utf-8")
        self.assertEqual(agent._active_set()["id"], "b")

    def test_assets_dir_is_absolute_and_follows_the_setting(self) -> None:
        self.assertTrue(Path(agent._ui()["assets_dir"]).is_absolute())
        agent._CFG["media_dir"] = "assets2"
        self.assertEqual(agent._ui()["assets_dir"], str(ROOT / "assets2"))
        agent._CFG["media_dir"] = "/tmp/somewhere"
        self.assertEqual(agent._ui()["assets_dir"], "/tmp/somewhere")

    def test_state_file_setting_wins(self) -> None:
        agent._CFG["state_file"] = str(self.home / "custom" / "rail.json")
        agent._write("working", "x")
        self.assertTrue((self.home / "custom" / "rail.json").exists())

    def test_explicit_language_beats_the_app_language(self) -> None:
        with patch("hermes_cli.config.load_config_readonly",
                   lambda: {"display": {"language": "en"}}):
            self.assertEqual(agent._resolve_language({"language": "zh"}), "zh")
        with patch("hermes_cli.config.load_config_readonly",
                   lambda: {"display": {"language": "zh-CN"}}):
            self.assertEqual(agent._resolve_language({"language": "auto"}), "zh")

    def test_auto_language_falls_back_to_the_environment(self) -> None:
        with patch("hermes_cli.config.load_config_readonly", side_effect=RuntimeError("no config")), \
             patch.dict(os.environ, {"LANG": "zh_CN.UTF-8", "LC_ALL": ""}):
            self.assertEqual(agent._resolve_language({"language": "auto"}), "zh")
        with patch("hermes_cli.config.load_config_readonly", side_effect=RuntimeError("no config")), \
             patch.dict(os.environ, {"LANG": "C.UTF-8", "LC_ALL": "C"}):
            self.assertEqual(agent._resolve_language({"language": "auto"}), "en")

    def test_short_and_path_helpers(self) -> None:
        self.assertEqual(agent._short("a  b\n c"), "a b c")
        self.assertEqual(agent._short("x" * 40), "x" * 33 + "…")
        self.assertTrue(agent._key_is_path("/etc/hosts"))
        self.assertTrue(agent._key_is_path("~/x"))
        self.assertFalse(agent._key_is_path("cat /etc/hosts"))
        self.assertFalse(agent._key_is_path(""))
        self.assertFalse(agent._key_is_path(None))


# ── red line: a status hook must never block a tool ────────────────────

class HooksAreSafeTests(RailTestCase):
    CALLBACKS = ("_on_pre_llm_call", "_on_pre_tool_call", "_on_post_llm_call", "_on_session_end")

    def test_every_callback_swallows_internal_failures(self) -> None:
        for name in self.CALLBACKS:
            fn = getattr(agent, name)
            with patch.object(agent, "_load", side_effect=RuntimeError("boom")):
                self.assertIsNone(fn(session_id="s1", tool_name="terminal", args={},
                                     user_message="hi"), msg=name)

    def test_callbacks_tolerate_unknown_kwargs(self) -> None:
        # Hermes adds hook kwargs over time; extra ones must not raise.
        for name in self.CALLBACKS:
            fn = getattr(agent, name)
            self.assertIsNone(fn(session_id="s1", some_future_kwarg=1), msg=name)


if __name__ == "__main__":
    unittest.main()
