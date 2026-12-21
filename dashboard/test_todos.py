"""Unit tests for the hermes-status-rail pending-task ledger API.

Everything runs against a throwaway HERMES_HOME: the ledger and the shared
`todo_ledger.py` write path are copied in, so a test can never touch the real
`memory/pending-tasks.md`.

Run: cd dashboard && python3 -m pytest test_todos.py -q
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path

import hermes_constants
from fastapi import FastAPI
from fastapi.testclient import TestClient

import plugin_api

BASE = "/api/plugins/hermes-status-rail"

FIXTURE = """---
owner: default
verified_at: 2026-12-11
---

# 待办台账（唯一权威源）

| ID | 事项 | 提出 | 卡在谁 | 状态 | 最后核对 | 下一步 |
|---|---|---|---|---|---|---|
| T02 | 换 fallback2 模型 | 12-10 | 主人 | 等你拍板 | 12-13（推迟） | 说「换」我就改 |
| T05 | 是否订阅某服务 | 12-08 | 主人 | 等条件 | 12-13（推迟） | 等 429 再买 |
| T07 | 四块盘长自检 | 12-11 | 主人 | 等你拍板 | 12-13 | 夜里挂 |
| T11 | smartd 告警接推送 | 12-11 | 我 | 半成品 | 12-13 | 接 QQ/TG |
| T14 | 上游渠道分节缺失 | 12-09 | 上游 | 等修复 | 12-13（核对） | 等 assignee |
| T15 | catalog pin 收尾 PR | 12-11 | 上游 teknium1 | 等批 CI | 12-13（核对） | 补 ping |
| T20 | 对比总流量 | 12-13 | 我 | 待观察 | 12-13 | 攒基线 |
| T22 | 分片按域拆分 | 12-13 | 我 | 待排期 | 12-13 | 走四道闸 |
| T06 | 新门禁复盘 | 12-09 | 自动 | 已排期 | 12-11 | cron 自动跑 |
| T10 | 电费容器恢复 | 12-10 | 条件 | cron 已暂停 | 12-13 | 等选择器修好 |

## 已结案（仅留一行供追溯，不再列入盘点）

- ✅ 12-12 T17 改后端地址（艾玛结案）
- ✅ 12-11 T12 轮换胶囊目视确认（点击结案）
"""


LEDGER_SCRIPT = '''"""Self-contained test double for a profile-local todo_ledger.py."""
import json
import os
import re
from datetime import datetime

BASE = os.path.expanduser("~/.hermes/memory")
LEDGER = os.path.join(BASE, "pending-tasks.md")
UNDO = os.path.join(BASE, ".todo-undo.json")
STATE = os.path.join(BASE, ".todo-card-state.json")
QUEUE = os.path.join(BASE, ".todo-notify-queue.json")
LOCK = os.path.join(BASE, ".todo-ledger.lock")

ROW = re.compile(r"^\\|\\s*(T\\d+)\\s*\\|(.*)\\|\\s*$")
CLOSED = re.compile(r"^- ✅ (\\d\\d-\\d\\d) (T\\d+) (.*)$")


def _today():
    return datetime.now().strftime("%m-%d")


def _read():
    with open(LEDGER, encoding="utf-8") as fh:
        return fh.read().splitlines()


def _write(lines):
    with open(LEDGER, "w", encoding="utf-8") as fh:
        fh.write("\\n".join(lines) + "\\n")


def _cells(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _find(lines, tid):
    for idx, line in enumerate(lines):
        m = ROW.match(line)
        if m and m.group(1) == tid:
            return idx, _cells(line)
    return None


def _undo_load():
    try:
        with open(UNDO, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _undo_save(stack):
    with open(UNDO, "w", encoding="utf-8") as fh:
        json.dump(stack, fh, ensure_ascii=False)


def _append_closed(lines, entry):
    for idx, line in enumerate(lines):
        if line.startswith("## 已结案"):
            lines.insert(idx + 2, entry)
            return
    lines.extend(["", "## 已结案", "", entry])


def apply_action(tid, action):
    if action == "detail":
        hit = _find(_read(), tid)
        if hit is None:
            return f"台账里找不到 `{tid}`"
        cells = hit[1]
        return f"**{tid}** {cells[1]}\\n下一步：{cells[6] if len(cells) > 6 else '—'}"
    if action == "done":
        lines = _read()
        hit = _find(lines, tid)
        if hit is None:
            return f"台账里找不到 `{tid}`（可能已经结案了）"
        idx, cells = hit
        raw = lines.pop(idx)
        entry = f"- ✅ {_today()} {tid} {cells[1]}（艾玛结案）"
        stack = _undo_load()
        stack.append({"tid": tid, "raw": raw, "entry": entry, "index": idx})
        _undo_save(stack)
        _append_closed(lines, entry)
        _write(lines)
        return f"✅ {tid} 已结案：{cells[1]}"
    if action == "postpone":
        lines = _read()
        hit = _find(lines, tid)
        if hit is None:
            return f"台账里找不到 `{tid}`"
        idx, cells = hit
        while len(cells) < 7:
            cells.append("—")
        cells[5] = f"{_today()}（推迟）"
        lines[idx] = "| " + " | ".join(cells) + " |"
        _write(lines)
        return f"⏰ {tid} 已标推迟（{_today()}）：{cells[1]}"
    if action == "drop":
        lines = _read()
        hit = _find(lines, tid)
        if hit is None:
            return f"台账里找不到 `{tid}`（可能已经结案/删除了）"
        idx, cells = hit
        raw = lines.pop(idx)
        stack = _undo_load()
        stack.append({"tid": tid, "raw": raw, "entry": "", "index": idx, "kind": "drop"})
        _undo_save(stack)
        _write(lines)
        return f"🗑 {tid} 已删除：{cells[1]}"
    if action == "undo":
        stack = _undo_load()
        if not stack:
            return "撤销栈是空的，没有可恢复的结案。"
        pos = len(stack) - 1
        for i in range(len(stack) - 1, -1, -1):
            if stack[i].get("tid") == tid:
                pos = i
                break
        item = stack.pop(pos)
        lines = _read()
        if not _find(lines, item["tid"]):
            lines.insert(min(int(item.get("index", len(lines))), len(lines)), item["raw"])
            if item["entry"] in lines:
                lines.remove(item["entry"])
            _write(lines)
        _undo_save(stack)
        return f"↩ 已撤销结案，`{item['tid']}` 回到待办表（未结案）。"
    return f"未知动作 `{action}`"


def add(title, who="主人", state="新提出", next_="", raised="", notify=True):
    title = " ".join(str(title).split())
    lines = _read()
    nums = [int(m.group(1)[1:]) for line in lines for m in [ROW.match(line)] if m]
    nums += [int(m.group(2)[1:]) for line in lines for m in [CLOSED.match(line)] if m]
    tid = f"T{max(nums or [0]) + 1:02d}"
    row = (
        f"| {tid} | {title} | {raised or _today()} | {who} | {state} | "
        f"{_today()} | {next_ or '待定'} |"
    )
    insert_at = len(lines)
    for idx, line in enumerate(lines):
        if line.startswith("## 已结案"):
            insert_at = max(0, idx - 1)
            break
    lines.insert(insert_at, row)
    _write(lines)
    return {"id": tid, "title": title, "who": who, "state": state}
'''


class TodoApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self._prev_home = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = str(self.home)
        plugin_api._cache.update(at=0.0, cfg=None)

        self.ledger = self.home / "memory" / "pending-tasks.md"
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        self.ledger.write_text(FIXTURE, encoding="utf-8")

        # The write path must be present in this home, exactly like the real
        # one is in ~/.hermes/scripts. A self-contained test double keeps the
        # suite runnable on any machine/CI and never touches a real profile.
        scripts = self.home / "scripts"
        scripts.mkdir(parents=True, exist_ok=True)
        (scripts / "todo_ledger.py").write_text(LEDGER_SCRIPT, encoding="utf-8")

        app = FastAPI()
        app.include_router(plugin_api.router, prefix=BASE)
        self.client = TestClient(app)

    def tearDown(self) -> None:
        graphs = getattr(plugin_api, "_LEDGER_GRAPHS", None)
        if graphs is not None:
            for key, graph in list(graphs.items()):
                if graph.home == self.home.resolve():
                    graph.dispose()
                    graphs.pop(key, None)
        for name in list(sys.modules):
            if name.startswith("_hermes_status_rail_"):
                sys.modules.pop(name, None)
        if self._prev_home is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = self._prev_home
        self._tmp.cleanup()

    # ---------------------------------------------------------------- read

    def test_ledger_is_parsed_into_rows_and_summary(self) -> None:
        body = self.client.get(f"{BASE}/todos").json()
        self.assertTrue(body["ok"])
        self.assertTrue(body["exists"])
        self.assertEqual(body["summary"]["total"], 10)
        self.assertEqual(len(body["open"]), 10)

        summary = body["summary"]
        self.assertEqual(summary["you"], 3)      # T02 T05 T07
        self.assertEqual(summary["mine"], 3)     # T11 T20 T22
        self.assertEqual(summary["external"], 2)  # T14 T15
        self.assertEqual(summary["auto"], 1)     # T06
        self.assertEqual(summary["cond"], 1)     # T10

        row = next(item for item in body["open"] if item["id"] == "T02")
        self.assertEqual(row["title"], "换 fallback2 模型")
        self.assertEqual(row["who"], "主人")
        self.assertEqual(row["state"], "等你拍板")
        self.assertEqual(row["checked"], "12-13（推迟）")
        self.assertEqual(row["next"], "说「换」我就改")
        self.assertEqual(row["bucket"], "you")
        self.assertIsNotNone(row["days"])

        # 7 天预警：fixture 里最老的是 T05（12-08），在这个时钟下不报警，
        # 但 oldest 必须指向它。
        self.assertEqual(summary["oldest"]["id"], "T05")
        self.assertEqual([item["id"] for item in body["closed"]], ["T17", "T12"])
        self.assertEqual(body["closed_total"], 2)

    def test_missing_ledger_returns_empty_not_error(self) -> None:
        self.ledger.unlink()
        body = self.client.get(f"{BASE}/todos").json()
        self.assertTrue(body["ok"])
        self.assertFalse(body["exists"])
        self.assertEqual(body["open"], [])
        self.assertEqual(body["summary"]["total"], 0)
        self.assertIsNone(body["summary"]["oldest"])

    # ---------------------------------------------------------------- write

    def test_done_removes_row_and_appends_closed_entry(self) -> None:
        body = self.client.post(f"{BASE}/todos/T14/action", json={"action": "done"}).json()
        self.assertTrue(body["ok"])
        self.assertIn("已结案", body["message"])
        ids = [item["id"] for item in body["open"]]
        self.assertNotIn("T14", ids)
        self.assertEqual(body["summary"]["total"], 9)
        text = self.ledger.read_text(encoding="utf-8")
        self.assertIn("T14 上游渠道分节缺失", text)
        self.assertIn("- ✅", text)
        # The archived row must be visible at once, at the top of 已结案: appending
        # it to the tail of the section pushed it past the display limit, so a
        # click on 结案归档 made the row disappear instead of showing it closed
        # (主人 12-14 点了两条，已结案里没有).
        self.assertEqual(body["closed"][0]["id"], "T14")
        self.assertEqual(body["closed_total"], 3)

    def test_closed_list_keeps_the_newest_and_reports_the_total(self) -> None:
        """Cap is a display limit on the newest N, never on the oldest N."""
        text = self.ledger.read_text(encoding="utf-8")
        # Old closes sit below the newest ones — exactly the tail the cap used to
        # keep, which is how a fresh close fell off the page.
        extra = "".join(f"- ✅ 12-10 T4{i} 旧结案 {i}\n" for i in range(12))
        self.ledger.write_text(
            text.replace(
                "- ✅ 12-11 T12 轮换胶囊目视确认（点击结案）",
                "- ✅ 12-11 T12 轮换胶囊目视确认（点击结案）\n" + extra.rstrip("\n"),
            ),
            encoding="utf-8",
        )
        body = self.client.get(f"{BASE}/todos").json()
        self.assertEqual(body["closed_total"], 14)
        self.assertEqual(len(body["closed"]), plugin_api._TODO_CLOSED_LIMIT)
        # Newest entries (top of the section) survive the cap.
        self.assertEqual(body["closed"][0]["id"], "T17")
        self.assertEqual(body["closed"][1]["id"], "T12")

    def test_postpone_marks_checked_cell(self) -> None:
        body = self.client.post(f"{BASE}/todos/T07/action", json={"action": "postpone"}).json()
        self.assertTrue(body["ok"])
        row = next(item for item in body["open"] if item["id"] == "T07")
        self.assertIn("推迟", row["checked"])

    def test_undo_restores_a_closed_row(self) -> None:
        self.client.post(f"{BASE}/todos/T11/action", json={"action": "done"})
        body = self.client.post(f"{BASE}/todos/T11/action", json={"action": "undo"}).json()
        self.assertTrue(body["ok"])
        ids = [item["id"] for item in body["open"]]
        self.assertIn("T11", ids)
        self.assertEqual(body["summary"]["total"], 10)

    def test_drop_removes_the_row_and_undo_restores_it(self) -> None:
        # `drop` is the ledger's "nothing was done, just remove it" action —
        # the API allowlist must let it through instead of 400-ing.
        body = self.client.post(f"{BASE}/todos/T20/action", json={"action": "drop"}).json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["action"], "drop")
        ids = [item["id"] for item in body["open"]]
        self.assertNotIn("T20", ids)
        self.assertEqual(body["summary"]["total"], 9)
        self.assertEqual(body["closed_total"], 2)
        # Reversible: the same undo stack puts the row back.
        body = self.client.post(f"{BASE}/todos/T20/action", json={"action": "undo"}).json()
        self.assertTrue(body["ok"])
        self.assertIn("T20", [item["id"] for item in body["open"]])
        self.assertEqual(body["summary"]["total"], 10)

    def test_detail_does_not_mutate(self) -> None:
        before = hashlib.sha256(self.ledger.read_bytes()).hexdigest()
        body = self.client.post(f"{BASE}/todos/T22/action", json={"action": "detail"}).json()
        self.assertIn("分片按域拆分", body["message"])
        after = hashlib.sha256(self.ledger.read_bytes()).hexdigest()
        self.assertEqual(before, after)

    def test_add_creates_next_id(self) -> None:
        body = self.client.post(
            f"{BASE}/todos",
            json={"title": "  新的  待办  ", "who": "主人", "next": "等他拍板"},
        ).json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["added"]["id"], "T23")
        self.assertEqual(body["added"]["title"], "新的 待办")
        self.assertIn("T23", [item["id"] for item in body["open"]])

    # ---------------------------------------------------------------- guards

    def test_unknown_action_is_rejected(self) -> None:
        resp = self.client.post(f"{BASE}/todos/T02/action", json={"action": "rm -rf"})
        self.assertEqual(resp.status_code, 400)

    def test_bad_task_id_is_rejected(self) -> None:
        for bad in ("T02;rm", "T", "../etc/passwd", "t02"):
            resp = self.client.post(f"{BASE}/todos/{bad}/action", json={"action": "done"})
            # A slash in the id does not match the route at all (404); everything
            # else reaches the guard (400). Neither may write.
            self.assertIn(resp.status_code, (400, 404), bad)

    def test_empty_title_is_rejected(self) -> None:
        resp = self.client.post(f"{BASE}/todos", json={"title": "   "})
        self.assertEqual(resp.status_code, 400)

    def test_snapshot_reports_available_and_writable_when_the_write_path_exists(self) -> None:
        body = self.client.get(f"{BASE}/todos").json()
        self.assertTrue(body["available"])
        self.assertTrue(body["writable"])

    def test_read_only_profile_cannot_write(self) -> None:
        # A profile with the markdown but no scripts/todo_ledger.py: the page may
        # show rows, but every mutation must be refused instead of 500-ing.
        shutil.rmtree(self.home / "scripts")
        body = self.client.get(f"{BASE}/todos").json()
        self.assertFalse(body["available"])
        self.assertFalse(body["writable"])
        self.assertEqual(body["summary"]["total"], 10)
        before = self.ledger.read_text(encoding="utf-8")
        for resp in (
            self.client.post(f"{BASE}/todos/T02/action", json={"action": "done"}),
            self.client.post(f"{BASE}/todos", json={"title": "x"}),
        ):
            self.assertEqual(resp.status_code, 409)
        self.assertEqual(before, self.ledger.read_text(encoding="utf-8"))

    # ---------------------------------------------------------------- decided

    def test_settled_rows_are_not_waiting_on_you(self) -> None:
        """主人 already ruled (不换 / 放着) → dormant record, not a pending ask.

        Bucketing purely by 「卡在谁」 used to file these under 等你拍板 with live
        完成/推迟 buttons, so the section counted them as open while every row
        read 「已拍板」. They belong in their own `decided` bucket.
        """
        extra = (
            "| T30 | 换 fallback2 模型 | 12-10 | 主人 | ✅已拍板：不换 | 12-14 | 等真限流再动 |\n"
            "| T31 | 电费容器恢复 | 12-10 | 条件 | ✅已拍板：放着 | 12-14 | cron 保持 paused |\n"
        )
        text = self.ledger.read_text(encoding="utf-8")
        self.ledger.write_text(text.replace("\n## 已结案", extra + "\n## 已结案"), encoding="utf-8")

        body = self.client.get(f"{BASE}/todos").json()
        summary = body["summary"]
        self.assertEqual(summary["decided"], 2)
        self.assertEqual(summary["you"], 3)  # unchanged: settled rows must not count
        self.assertEqual(summary["total"], 12)

        for tid in ("T30", "T31"):
            row = next(item for item in body["open"] if item["id"] == tid)
            self.assertEqual(row["bucket"], "decided")
        # The open ask is still a real ask.
        self.assertEqual(
            next(item for item in body["open"] if item["id"] == "T02")["bucket"], "you"
        )

    def test_unknown_id_reports_without_writing(self) -> None:
        before = self.ledger.read_text(encoding="utf-8")
        body = self.client.post(f"{BASE}/todos/T99/action", json={"action": "done"}).json()
        self.assertTrue(body["ok"])
        self.assertIn("找不到", body["message"])
        self.assertEqual(before, self.ledger.read_text(encoding="utf-8"))


class ProfileIsolationTests(unittest.TestCase):
    """Two profiles served by one dashboard process must never share ledger code.

    Regression for the 0.6.7 loader: it prepended each profile's ``scripts/``
    directory to ``sys.path`` and reused one ``todo_ledger`` module while
    resetting its paths, so profile B ran profile A's script, concurrent
    requests could write into each other's ledger, and ``sys.path`` stayed
    polluted.
    """

    LEDGER = """---
owner: {marker}
---

# 待办台账

| ID | 事项 | 提出 | 卡在谁 | 状态 | 最后核对 | 下一步 |
|---|---|---|---|---|---|---|
| T01 | {marker} item | 12-10 | 主人 | 等你拍板 | 12-15 | next |
"""

    SCRIPT = """from __future__ import annotations

import os
import sys
from dataclasses import dataclass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

BASE = os.path.expanduser("~/.hermes/memory")
LEDGER = os.path.join(BASE, "pending-tasks.md")
UNDO = os.path.join(BASE, ".todo-undo.json")
STATE = os.path.join(BASE, ".todo-card-state.json")
QUEUE = os.path.join(BASE, ".todo-notify-queue.json")
LOCK = os.path.join(BASE, ".todo-ledger.lock")
MARKER = __MARKER__


@dataclass
class _Marker:
    value: str


_CHECK = _Marker("ok")


def apply_action(tid, action):
    try:
        import test_gate
    except Exception:
        test_gate = None
    if test_gate is not None:
        __ENTER__
        test_gate.release.wait(5)
    try:
        import todo_card
        helper = todo_card.MARKER
    except Exception:
        helper = "none"
    with open(LEDGER, "a", encoding="utf-8") as fh:
        fh.write("\\n<!-- " + MARKER + " " + tid + " " + action + " -->\\n")
    return MARKER + ":" + helper + ":" + tid + ":" + action


def add(title, who="主人", state="新提出", next_="", raised="", notify=True):
    try:
        import todo_card
        helper = todo_card.MARKER
    except Exception:
        helper = "none"
    with open(LEDGER, "a", encoding="utf-8") as fh:
        fh.write("\\n<!-- " + MARKER + " add " + title + " " + helper + " -->\\n")
    return {"id": "T99", "title": title}
"""

    SIBLING = """import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
LEDGER = os.path.expanduser("~/.hermes/memory/pending-tasks.md")
UNDO = os.path.expanduser("~/.hermes/memory/.todo-undo.json")
MARKER = __MARKER__
"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.home_a = self._profile("a")
        self.home_b = self._profile("b")
        self._prev_home = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = str(self.home_a)
        plugin_api._cache.update(at=0.0, cfg=None)
        graphs = getattr(plugin_api, "_LEDGER_GRAPHS", None)
        if graphs is not None:
            for graph in list(graphs.values()):
                graph.dispose()
            graphs.clear()
        for name in ("test_gate", "todo_ledger", "todo_card"):
            sys.modules.pop(name, None)

    def tearDown(self) -> None:
        sys.modules.pop("test_gate", None)
        graphs = getattr(plugin_api, "_LEDGER_GRAPHS", None)
        if graphs is not None:
            for graph in list(graphs.values()):
                graph.dispose()
            graphs.clear()
        for name in list(sys.modules):
            if name.startswith("_hermes_status_rail_"):
                sys.modules.pop(name, None)
        if self._prev_home is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = self._prev_home
        self._tmp.cleanup()

    def _profile(self, marker: str) -> Path:
        home = self.root / marker
        (home / "memory").mkdir(parents=True)
        (home / "scripts").mkdir(parents=True)
        (home / "memory" / "pending-tasks.md").write_text(
            self.LEDGER.format(marker=marker), encoding="utf-8"
        )
        enter = f"test_gate.{marker}_entered.set()"
        (home / "scripts" / "todo_ledger.py").write_text(
            self.SCRIPT.replace("__MARKER__", repr(f"profile-{marker}")).replace(
                "__ENTER__", enter
            ),
            encoding="utf-8",
        )
        (home / "scripts" / "todo_card.py").write_text(
            self.SIBLING.replace("__MARKER__", repr(f"helper-{marker}")), encoding="utf-8"
        )
        return home

    def _run_action(self, home: Path, tid: str = "T01", action: str = "done") -> dict:
        token = hermes_constants.set_hermes_home_override(home)
        try:
            return asyncio.run(plugin_api.todo_action(tid, {"action": action}))
        finally:
            hermes_constants.reset_hermes_home_override(token)

    def _run_add(self, home: Path, title: str) -> dict:
        token = hermes_constants.set_hermes_home_override(home)
        try:
            return asyncio.run(plugin_api.todo_add({"title": title, "who": "主人"}))
        finally:
            hermes_constants.reset_hermes_home_override(token)

    def test_two_profiles_use_their_own_script_and_ledger(self) -> None:
        body_a = self._run_action(self.home_a)
        body_b = self._run_action(self.home_b)

        self.assertEqual(body_a["message"], "profile-a:helper-a:T01:done")
        self.assertEqual(body_b["message"], "profile-b:helper-b:T01:done")

        ledger_a = (self.home_a / "memory" / "pending-tasks.md").read_text(encoding="utf-8")
        ledger_b = (self.home_b / "memory" / "pending-tasks.md").read_text(encoding="utf-8")
        self.assertIn("<!-- profile-a T01 done -->", ledger_a)
        self.assertNotIn("profile-b", ledger_a)
        self.assertIn("<!-- profile-b T01 done -->", ledger_b)
        self.assertNotIn("profile-a", ledger_b)

    def test_concurrent_actions_do_not_cross_profiles(self) -> None:
        gate = types.ModuleType("test_gate")
        setattr(gate, "a_entered", threading.Event())
        setattr(gate, "b_entered", threading.Event())
        setattr(gate, "release", threading.Event())
        a_entered_event = gate.a_entered  # type: ignore[attr-defined]
        b_entered_event = gate.b_entered  # type: ignore[attr-defined]
        release_event = gate.release  # type: ignore[attr-defined]
        sys.modules["test_gate"] = gate

        results: dict[str, dict] = {}

        def worker(home: Path, key: str) -> None:
            token = hermes_constants.set_hermes_home_override(home)
            try:
                results[key] = asyncio.run(
                    plugin_api.todo_action("T01", {"action": "done"})
                )
            except Exception as exc:  # pragma: no cover - surfaced by the assert below
                results[key] = {"error": exc}
            finally:
                hermes_constants.reset_hermes_home_override(token)

        thread_a = threading.Thread(target=worker, args=(self.home_a, "a"))
        thread_a.start()
        a_entered = a_entered_event.wait(3)
        thread_b = threading.Thread(target=worker, args=(self.home_b, "b"))
        thread_b.start()
        b_entered = b_entered_event.wait(3)
        release_event.set()
        thread_a.join(10)
        thread_b.join(10)

        self.assertTrue(a_entered, "profile A never reached apply_action")
        self.assertTrue(b_entered, "profile B ran profile A's ledger module")
        self.assertNotIn("error", results.get("a", {}))
        self.assertNotIn("error", results.get("b", {}))
        self.assertEqual(results["a"]["message"], "profile-a:helper-a:T01:done")
        self.assertEqual(results["b"]["message"], "profile-b:helper-b:T01:done")

        ledger_a = (self.home_a / "memory" / "pending-tasks.md").read_text(encoding="utf-8")
        ledger_b = (self.home_b / "memory" / "pending-tasks.md").read_text(encoding="utf-8")
        self.assertIn("<!-- profile-a T01 done -->", ledger_a)
        self.assertNotIn("profile-b", ledger_a)
        self.assertIn("<!-- profile-b T01 done -->", ledger_b)
        self.assertNotIn("profile-a", ledger_b)

    def test_calls_leave_sys_path_and_sys_modules_untouched(self) -> None:
        before = list(sys.path)
        self._run_action(self.home_a)
        self._run_action(self.home_b)
        self.assertEqual(before, list(sys.path))
        self.assertNotIn("todo_ledger", sys.modules)
        self.assertNotIn("todo_card", sys.modules)
        self.assertTrue(
            any(
                name.startswith("_hermes_status_rail_") and "todo_ledger" in name
                for name in sys.modules
            )
        )

    def test_sibling_helpers_get_the_profile_memory_paths(self) -> None:
        self._run_action(self.home_a)
        token = hermes_constants.set_hermes_home_override(self.home_a)
        try:
            mod = plugin_api._ledger_module()
        finally:
            hermes_constants.reset_hermes_home_override(token)
        self.assertEqual(mod.LEDGER, str(self.home_a / "memory" / "pending-tasks.md"))
        graph = next(
            g for g in plugin_api._LEDGER_GRAPHS.values() if g.home == self.home_a.resolve()
        )
        card = graph.siblings["todo_card"]
        self.assertEqual(card.LEDGER, str(self.home_a / "memory" / "pending-tasks.md"))
        self.assertEqual(card.UNDO, str(self.home_a / "memory" / ".todo-undo.json"))

    def test_todo_add_is_isolated_per_profile(self) -> None:
        body_a = self._run_add(self.home_a, "alpha task")
        body_b = self._run_add(self.home_b, "beta task")
        body_a2 = self._run_add(self.home_a, "alpha2 task")
        self.assertIn("alpha task", body_a["message"])
        self.assertIn("beta task", body_b["message"])
        self.assertIn("alpha2 task", body_a2["message"])
        ledger_a = (self.home_a / "memory" / "pending-tasks.md").read_text(encoding="utf-8")
        ledger_b = (self.home_b / "memory" / "pending-tasks.md").read_text(encoding="utf-8")
        self.assertIn("<!-- profile-a add alpha task helper-a -->", ledger_a)
        self.assertIn("<!-- profile-a add alpha2 task helper-a -->", ledger_a)
        self.assertNotIn("beta task", ledger_a)
        self.assertNotIn("profile-b", ledger_a)
        self.assertIn("<!-- profile-b add beta task helper-b -->", ledger_b)
        self.assertNotIn("alpha", ledger_b)
        self.assertNotIn("profile-a", ledger_b)

    def test_script_and_sibling_edits_invalidate_the_graph(self) -> None:
        first = self._run_action(self.home_a)
        self.assertIn("profile-a:helper-a", first["message"])

        script = self.home_a / "scripts" / "todo_ledger.py"
        script.write_text(
            script.read_text(encoding="utf-8").replace("profile-a", "profile-a2") + "\n# v2\n",
            encoding="utf-8",
        )
        second = self._run_action(self.home_a)
        self.assertIn("profile-a2:helper-a", second["message"])

        helper = self.home_a / "scripts" / "todo_card.py"
        helper.write_text(
            helper.read_text(encoding="utf-8").replace("helper-a", "helper-a2") + "\n# v2\n",
            encoding="utf-8",
        )
        third = self._run_action(self.home_a)
        self.assertIn("profile-a2:helper-a2", third["message"])

    def test_package_relative_imports_and_importlib_helpers(self) -> None:
        home = self.root / "pkg-home"
        (home / "memory").mkdir(parents=True)
        scripts = home / "scripts"
        (scripts / "pkg").mkdir(parents=True)
        (home / "memory" / "pending-tasks.md").write_text(
            self.LEDGER.format(marker="pkg"), encoding="utf-8"
        )
        (scripts / "pkg" / "__init__.py").write_text(
            "import os\n"
            "from . import helper\n"
            "LEDGER = os.path.expanduser('~/.hermes/memory/pending-tasks.md')\n",
            encoding="utf-8",
        )
        (scripts / "pkg" / "util.py").write_text("NAME = 'u'\n", encoding="utf-8")
        (scripts / "pkg" / "helper.py").write_text(
            "import os\n"
            "from . import util\n"
            "LEDGER = os.path.expanduser('~/.hermes/memory/pending-tasks.md')\n"
            "MARK = 'helper-u'\n"
            "def mark():\n"
            "    return 'helper-' + util.NAME\n"
            "def rel():\n"
            "    import importlib\n"
            "    return importlib.import_module('.util', __package__).NAME\n",
            encoding="utf-8",
        )
        (scripts / "pkg" / "builder.py").write_text(
            "from .helper import mark\n"
            "def build():\n"
            "    return mark()\n",
            encoding="utf-8",
        )
        (scripts / "todo_ledger.py").write_text(
            "import os\n"
            "import sys\n"
            "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
            "import importlib\n"
            "import pkg\n"
            "from importlib import resources\n"
            "from importlib.util import spec_from_file_location\n"
            "from pkg.builder import build\n"
            "BASE = os.path.expanduser('~/.hermes/memory')\n"
            "LEDGER = os.path.join(BASE, 'pending-tasks.md')\n"
            "def apply_action(tid, action):\n"
            "    pkg.helper.MARK = 'dirty'\n"
            "    reloaded = importlib.reload(pkg.helper)\n"
            "    inplace = reloaded is pkg.helper and pkg.helper.MARK == 'helper-u'\n"
            "    card = importlib.import_module('pkg.helper')\n"
            "    return (build() + ':' + card.mark() + ':' + card.rel() + ':' +\n"
            "            str(inplace) + ':' + str('pkg.helper' in sys.modules))\n",
            encoding="utf-8",
        )

        before = list(sys.path)
        body = self._run_action(home)
        body2 = self._run_action(home)
        self.assertEqual(before, list(sys.path))
        self.assertEqual(body["message"], "helper-u:helper-u:u:True:False")
        self.assertEqual(body2["message"], "helper-u:helper-u:u:True:False")
        self.assertNotIn("pkg", sys.modules)
        self.assertNotIn("pkg.helper", sys.modules)

        token = hermes_constants.set_hermes_home_override(home)
        try:
            mod = plugin_api._ledger_module()
        finally:
            hermes_constants.reset_hermes_home_override(token)
        self.assertEqual(mod.LEDGER, str(home / "memory" / "pending-tasks.md"))
        graph = next(
            g for g in plugin_api._LEDGER_GRAPHS.values() if g.home == home.resolve()
        )
        self.assertEqual(
            graph.siblings["pkg.helper"].LEDGER,
            str(home / "memory" / "pending-tasks.md"),
        )

    def test_top_level_cycle_between_scripts_loads(self) -> None:
        home = self.root / "cycle-home"
        (home / "memory").mkdir(parents=True)
        scripts = home / "scripts"
        scripts.mkdir(parents=True)
        (home / "memory" / "pending-tasks.md").write_text(
            self.LEDGER.format(marker="cyc"), encoding="utf-8"
        )
        (scripts / "todo_ledger.py").write_text(
            "import cyc_b\n"
            "MARKER = 'cyc-a'\n"
            "def apply_action(tid, action):\n"
            "    return MARKER + '+' + cyc_b.MARKER\n",
            encoding="utf-8",
        )
        (scripts / "cyc_b.py").write_text(
            "import todo_ledger\n"
            "MARKER = 'cyc-b'\n",
            encoding="utf-8",
        )
        body = self._run_action(home)
        self.assertEqual(body["message"], "cyc-a+cyc-b")

    def test_namespace_package_imports_work(self) -> None:
        home = self.root / "ns-home"
        (home / "memory").mkdir(parents=True)
        scripts = home / "scripts"
        (scripts / "ns_pkg").mkdir(parents=True)
        (home / "memory" / "pending-tasks.md").write_text(
            self.LEDGER.format(marker="ns"), encoding="utf-8"
        )
        (scripts / "ns_pkg" / "sub.py").write_text(
            "import os\n"
            "LEDGER = os.path.expanduser('~/.hermes/memory/pending-tasks.md')\n"
            "MARKER = 'ns-sub'\n",
            encoding="utf-8",
        )
        (scripts / "todo_ledger.py").write_text(
            "import os\n"
            "import sys\n"
            "from ns_pkg import sub\n"
            "BASE = os.path.expanduser('~/.hermes/memory')\n"
            "LEDGER = os.path.join(BASE, 'pending-tasks.md')\n"
            "def apply_action(tid, action):\n"
            "    import importlib\n"
            "    mod = importlib.import_module('ns_pkg.sub')\n"
            "    return sub.MARKER + ':' + mod.MARKER\n",
            encoding="utf-8",
        )
        before = list(sys.path)
        body = self._run_action(home)
        body2 = self._run_action(home)
        self.assertEqual(before, list(sys.path))
        self.assertEqual(body["message"], "ns-sub:ns-sub")
        self.assertEqual(body2["message"], "ns-sub:ns-sub")
        self.assertNotIn("ns_pkg", sys.modules)
        self.assertNotIn("ns_pkg.sub", sys.modules)
        graph = next(
            g for g in plugin_api._LEDGER_GRAPHS.values() if g.home == home.resolve()
        )
        self.assertEqual(
            graph.siblings["ns_pkg.sub"].LEDGER,
            str(home / "memory" / "pending-tasks.md"),
        )


if __name__ == "__main__":
    unittest.main()
