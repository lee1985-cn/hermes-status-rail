"""Unit tests for the hermes-status-rail /diag, /state and log-dedupe paths.

Run: cd dashboard && python3 -m unittest test_plugin_api
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import plugin_api

BASE = "/api/plugins/hermes-status-rail"

SCHEMA = """
CREATE TABLE sessions (
    id TEXT PRIMARY KEY,
    started_at REAL NOT NULL,
    last_activity_at REAL,
    ended_at REAL,
    message_count INTEGER DEFAULT 0,
    tool_call_count INTEGER DEFAULT 0,
    api_call_count INTEGER DEFAULT 0
);
CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL
);
"""


class PluginApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self._prev_home = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = str(self.home)
        plugin_api._cache.update(at=0.0, cfg=None)
        plugin_api._STATS_MISS_SEEN.clear()

        app = FastAPI()
        app.include_router(plugin_api.router, prefix=BASE)
        self.client = TestClient(app)

    def tearDown(self) -> None:
        if self._prev_home is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = self._prev_home
        plugin_api._STATS_MISS_SEEN.clear()
        self._tmp.cleanup()

    # ------------------------------------------------------------------ /diag
    def _diag(self, body):
        return self.client.post(f"{BASE}/diag", json=body)

    def test_diag_sanitizes_arbitrary_show_and_bounds_log(self) -> None:
        payload = {
            "version": "0.8.6",
            "has_stored": "yes",
            "has_usage": 0,
            "stored_prefix": "local-abc",
            "show": {
                "context": "1",
                "stats": 0,
                "todos": True,
                "preview": False,
                "plan": 1,
                "history": None,
                "evil": "x" * 10000,
            },
            "junk": "y" * 100000,
        }
        with patch.object(plugin_api.logger, "info") as log:
            r = self._diag(payload)
        self.assertEqual(r.status_code, 200)
        log.assert_called_once()
        shape = log.call_args[0][1]
        self.assertEqual(set(shape["show"]), set(plugin_api._DIAG_SHOW_KEYS))
        self.assertTrue(all(isinstance(v, bool) for v in shape["show"].values()))
        self.assertTrue(shape["show"]["context"])
        self.assertFalse(shape["show"]["stats"])
        self.assertLess(len(repr(shape)), 300)
        self.assertLessEqual(len(shape["stored_prefix"]), 12)

    def test_diag_truncates_long_stored_prefix(self) -> None:
        with patch.object(plugin_api.logger, "info") as log:
            self._diag({"version": "x", "stored_prefix": "local-1234567890-abcdef"})
        shape = log.call_args[0][1]
        self.assertEqual(shape["stored_prefix"], "local-123456")

    def test_diag_tolerates_non_dict_show(self) -> None:
        for bad in ("nope", [1, 2], None, 42):
            plugin_api._STATS_MISS_SEEN.clear()
            with patch.object(plugin_api.logger, "info") as log:
                r = self._diag({"version": "x", "show": bad})
            self.assertEqual(r.status_code, 200)
            shape = log.call_args[0][1]
            self.assertEqual(set(shape["show"]), set(plugin_api._DIAG_SHOW_KEYS))
            self.assertFalse(any(shape["show"].values()))

    def test_diag_dedupes_by_shape_and_ignores_unknown_fields(self) -> None:
        base = {"version": "0.8.6", "show": {"context": True, "stats": True}}
        with patch.object(plugin_api.logger, "info") as log:
            self._diag(base)
            self._diag({**base, "junk": "different"})
            self._diag({**base, "show": {**base["show"], "evil": "x" * 500}})
            self.assertEqual(log.call_count, 1)
            self._diag({**base, "version": "0.8.7"})
            self.assertEqual(log.call_count, 2)

    def test_diag_dedupe_table_is_bounded_and_expires(self) -> None:
        now = 1000.0
        for i in range(plugin_api._DEDUPE_CAP + 50):
            self.assertTrue(plugin_api._dedupe_fresh(("diag", f"shape-{i}"), now=now))
        self.assertLessEqual(len(plugin_api._STATS_MISS_SEEN), plugin_api._DEDUPE_CAP)
        newest = f"shape-{plugin_api._DEDUPE_CAP + 49}"
        # Same key inside the TTL is deduped, after the TTL it is fresh again.
        self.assertFalse(plugin_api._dedupe_fresh(("diag", newest), now=now + 1))
        self.assertTrue(
            plugin_api._dedupe_fresh(("diag", newest), now=now + plugin_api._DEDUPE_TTL + 1)
        )
        # Expired rows are dropped on the next call: only the fresh entry remains.
        plugin_api._dedupe_fresh(("diag", "fresh"), now=now + 10 * plugin_api._DEDUPE_TTL)
        self.assertEqual(len(plugin_api._STATS_MISS_SEEN), 1)
        self.assertIn(("diag", "fresh"), plugin_api._STATS_MISS_SEEN)

    def test_dedupe_cap_is_per_category(self) -> None:
        now = 1000.0
        # Add hit entries first, then overflow the diag category: eviction must
        # only drop the oldest diag entries, never the hit entries.
        for i in range(3):
            plugin_api._dedupe_fresh(("hit", f"local-{i}"), now=now)
        for i in range(plugin_api._DEDUPE_CAP + 5):
            plugin_api._dedupe_fresh(("diag", f"shape-{i}"), now=now)
        diag_keys = [k for k in plugin_api._STATS_MISS_SEEN if k[0] == "diag"]
        hit_keys = [k for k in plugin_api._STATS_MISS_SEEN if k[0] == "hit"]
        self.assertEqual(len(diag_keys), plugin_api._DEDUPE_CAP)
        self.assertEqual(len(hit_keys), 3)
        self.assertNotIn(("diag", "shape-0"), plugin_api._STATS_MISS_SEEN)
        for i in range(3):
            self.assertFalse(plugin_api._dedupe_fresh(("hit", f"local-{i}"), now=now + 1))

    def test_stats_hit_log_truncates_and_dedupes(self) -> None:
        sid = "local-very-long-session-id-1234567890"
        with patch.object(plugin_api.logger, "info") as log:
            plugin_api._note_stats_hit({"session_id": sid, "turns": 3, "steps": 5})
            plugin_api._note_stats_hit({"session_id": sid, "turns": 3, "steps": 5})
        log.assert_called_once()
        self.assertEqual(log.call_args[0][1], "local-very-l...")
        self.assertNotIn(sid, repr(log.call_args))

    def test_stats_logs_truncate_session_id(self) -> None:
        sid = "local-very-long-session-id-1234567890"
        with patch.object(plugin_api.logger, "info") as log:
            plugin_api._note_stats_miss(sid, "unknown session")
            plugin_api._note_stats_miss(sid, "unknown session")
        log.assert_called_once()
        logged_sid = log.call_args[0][1]
        self.assertEqual(logged_sid, "local-very-l...")
        self.assertNotIn(sid, repr(log.call_args))

    # ------------------------------------------------------- /session-stats
    def _make_db(self, home: Path) -> Path:
        db = home / "state.db"
        con = sqlite3.connect(db)
        con.executescript(SCHEMA)
        con.commit()
        con.close()
        return db

    def test_dirty_column_types_never_500(self) -> None:
        db = self._make_db(self.home)
        con = sqlite3.connect(db)
        con.execute(
            "INSERT INTO sessions (id, started_at, last_activity_at, ended_at, message_count, tool_call_count, api_call_count)"
            " VALUES ('local-dirty', 'oops', 'bad', 'nope', 'abc', 'xyz', 'q')"
        )
        con.execute("INSERT INTO messages (session_id, role) VALUES ('local-dirty', 'user')")
        con.commit()
        con.close()
        r = self.client.get(f"{BASE}/session-stats", params={"session_id": "local-dirty"})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body["available"])
        self.assertEqual(body["turns"], 1)
        self.assertEqual(body["steps"], 0)
        self.assertEqual(body["messages"], 0)
        self.assertEqual(body["api_calls"], 0)
        self.assertEqual(body["started_at"], 0.0)
        self.assertEqual(body["last_activity_at"], 0.0)
        self.assertIsNone(body["ended_at"])

    def test_non_finite_numbers_never_500(self) -> None:
        db = self._make_db(self.home)
        con = sqlite3.connect(db)
        con.execute(
            "INSERT INTO sessions (id, started_at, last_activity_at, ended_at, message_count, tool_call_count, api_call_count)"
            " VALUES ('local-nan', 'nan', 'inf', '-inf', 'inf', 9e999, 'nan')"
        )
        con.execute(
            "INSERT INTO sessions (id, started_at, last_activity_at, ended_at, message_count, tool_call_count, api_call_count)"
            " VALUES ('local-inf', 9e999, 9e999, 9e999, 9e999, 9e999, 9e999)"
        )
        con.commit()
        con.close()
        for sid in ("local-nan", "local-inf"):
            r = self.client.get(f"{BASE}/session-stats", params={"session_id": sid})
            self.assertEqual(r.status_code, 200, sid)
            body = r.json()
            self.assertTrue(body["available"], sid)
            self.assertEqual(body["turns"], 0)
            self.assertEqual(body["steps"], 0)
            self.assertEqual(body["messages"], 0)
            self.assertEqual(body["api_calls"], 0)
            self.assertEqual(body["started_at"], 0.0)
            self.assertEqual(body["last_activity_at"], 0.0)
            self.assertIsNone(body["ended_at"])

    def test_home_with_uri_special_chars_still_reads(self) -> None:
        weird = self.home / "we?i#rd%home"
        weird.mkdir()
        db = self._make_db(weird)
        con = sqlite3.connect(db)
        con.execute(
            "INSERT INTO sessions (id, started_at, last_activity_at, ended_at, message_count, tool_call_count, api_call_count)"
            " VALUES ('local-weird', 1.0, 2.0, NULL, 3, 4, 5)"
        )
        con.commit()
        con.close()
        os.environ["HERMES_HOME"] = str(weird)
        plugin_api._cache.update(at=0.0, cfg=None)
        try:
            r = self.client.get(f"{BASE}/session-stats", params={"session_id": "local-weird"})
        finally:
            os.environ["HERMES_HOME"] = str(self.home)
            plugin_api._cache.update(at=0.0, cfg=None)
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body["available"])
        self.assertEqual(body["steps"], 4)

    def test_reason_does_not_leak_local_path_or_exception_text(self) -> None:
        db = self._make_db(self.home)
        db.write_bytes(b"not a sqlite database")
        r = self.client.get(f"{BASE}/session-stats", params={"session_id": "local-active"})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertFalse(body["available"])
        self.assertEqual(body["reason"], "session store query failed")
        self.assertNotIn(str(self.home), json.dumps(body))

    def test_connect_failure_reason_is_generic(self) -> None:
        self._make_db(self.home)
        boom = OSError(f"unable to open database file {self.home}/state.db")
        with patch("sqlite3.connect", side_effect=boom):
            r = self.client.get(f"{BASE}/session-stats", params={"session_id": "local-active"})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertFalse(body["available"])
        self.assertEqual(body["reason"], "session store unreadable")
        self.assertNotIn(str(self.home), json.dumps(body))

    # ------------------------------------------------------------------ /state
    def test_state_ui_is_complete_without_snapshot(self) -> None:
        r = self.client.get(f"{BASE}/state")
        self.assertEqual(r.status_code, 200)
        ui = r.json()["ui"]
        for key in ("name", "tagline", "language", "avatar", "assets_dir", "media", "set", "show"):
            self.assertIn(key, ui)
        self.assertTrue(ui["assets_dir"])
        self.assertIn("idle", ui["media"])

    def test_state_ui_uses_fresh_values_and_keeps_snapshot_only_keys(self) -> None:
        state_file = self.home / "plugin-data" / "hermes-status-rail" / "state.json"
        state_file.parent.mkdir(parents=True)
        state_file.write_text(
            json.dumps(
                {
                    "state": "idle",
                    "task": "",
                    "tasks": [],
                    "history": [],
                    "updated": "",
                    "ui": {
                        "name": "Old Name",
                        "media": {"idle": {"video": "old.mp4", "poster": "old.jpg"}},
                        "set": {"id": "old-set"},
                        "show": {"context": False},
                        "snapshot_only": "keep",
                    },
                }
            ),
            encoding="utf-8",
        )
        r = self.client.get(f"{BASE}/state")
        self.assertEqual(r.status_code, 200)
        ui = r.json()["ui"]
        self.assertEqual(ui["name"], "Hermes")
        self.assertNotEqual(ui["media"]["idle"]["video"], "old.mp4")
        self.assertIsNone(ui["set"])
        self.assertTrue(ui["show"]["context"])
        self.assertEqual(ui["snapshot_only"], "keep")

    def test_state_ui_legacy_optional_slot_uses_file_without_override(self) -> None:
        media = self.home / "media"
        (media / "videos").mkdir(parents=True)
        (media / "posters").mkdir(parents=True)
        (media / "videos" / "idle.mp4").write_bytes(b"\x00")
        (media / "videos" / "done.mp4").write_bytes(b"\x00")
        (media / "posters" / "done.jpg").write_bytes(b"\x00")
        cfg = plugin_api._defaults()
        cfg["media_dir"] = str(media)
        ui = plugin_api._ui(cfg)
        self.assertEqual(ui["media"]["done"]["video"], "videos/done.mp4")
        self.assertEqual(ui["media"]["done"]["poster"], "posters/done.jpg")
        self.assertEqual(ui["media"]["error"], ui["media"]["idle"])

    def test_state_ui_legacy_optional_slot_falls_back_when_file_absent(self) -> None:
        media = self.home / "media"
        (media / "videos").mkdir(parents=True)
        (media / "posters").mkdir(parents=True)
        (media / "videos" / "idle.mp4").write_bytes(b"\x00")
        (media / "posters" / "idle.jpg").write_bytes(b"\x00")
        cfg = plugin_api._defaults()
        cfg["media_dir"] = str(media)
        ui = plugin_api._ui(cfg)
        self.assertEqual(ui["media"]["done"], ui["media"]["idle"])
        self.assertEqual(ui["media"]["error"], ui["media"]["idle"])


if __name__ == "__main__":
    unittest.main()
