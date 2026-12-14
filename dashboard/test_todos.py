"""Unit tests for the hermes-status-rail pending-task ledger API.

Everything runs against a throwaway HERMES_HOME: the ledger and the shared
`todo_ledger.py` write path are copied in, so a test can never touch the real
`memory/pending-tasks.md`.

Run: cd dashboard && python3 -m pytest test_todos.py -q
"""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import unittest
from pathlib import Path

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

        # The shared write path must be present in this home, exactly like the
        # real one is in ~/.hermes/scripts.
        scripts = self.home / "scripts"
        scripts.mkdir(parents=True, exist_ok=True)
        real_scripts = Path.home() / ".hermes" / "scripts"
        for name in ("todo_ledger.py", "todo_card.py"):
            src = real_scripts / name
            if src.exists():
                shutil.copy2(src, scripts / name)

        app = FastAPI()
        app.include_router(plugin_api.router, prefix=BASE)
        self.client = TestClient(app)

    def tearDown(self) -> None:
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


if __name__ == "__main__":
    unittest.main()
