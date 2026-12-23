"""Unit tests for the hermes-status-rail /session-stats route.

Runs against a throwaway HERMES_HOME holding a minimal SQLite session store,
so the real profile's state.db is never touched.

Run: cd dashboard && python3 -m unittest test_session_stats
"""
from __future__ import annotations

import gzip
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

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
    api_call_count INTEGER DEFAULT 0,
    parent_session_id TEXT,
    end_reason TEXT,
    model_config TEXT,
    source TEXT
);
CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    _compressed_summary INTEGER DEFAULT 0
);
"""


class SessionStatsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self._prev_home = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = str(self.home)
        plugin_api._cache.update(at=0.0, cfg=None)
        getattr(plugin_api, "_COMPRESSION_LOG_CACHE", {}).clear()

        self.db = self.home / "state.db"
        con = sqlite3.connect(self.db)
        con.executescript(SCHEMA)
        con.execute(
            "INSERT INTO sessions (id, started_at, last_activity_at, ended_at, message_count, tool_call_count, api_call_count)"
            " VALUES ('local-active', 1000.0, 1500.0, NULL, 10, 7, 3)"
        )
        con.execute(
            "INSERT INTO sessions (id, started_at, last_activity_at, ended_at, message_count, tool_call_count, api_call_count)"
            " VALUES ('local-ended', 2000.0, 2240.0, 2240.0, 4, 0, 1)"
        )
        con.executemany(
            "INSERT INTO messages (session_id, role) VALUES (?, ?)",
            [("local-active", "user"), ("local-active", "assistant"), ("local-active", "tool"),
             ("local-active", "user"), ("local-active", "assistant"), ("local-active", "tool"),
             ("local-ended", "user")],
        )
        con.commit()
        con.close()

        app = FastAPI()
        app.include_router(plugin_api.router, prefix=BASE)
        self.client = TestClient(app)

    def tearDown(self) -> None:
        if self._prev_home is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = self._prev_home
        getattr(plugin_api, "_COMPRESSION_LOG_CACHE", {}).clear()
        self._tmp.cleanup()

    def _get(self, sid: str):
        return self.client.get(f"{BASE}/session-stats", params={"session_id": sid})

    def test_active_session_counts(self) -> None:
        r = self._get("local-active")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body["available"])
        self.assertEqual(body["turns"], 2)
        self.assertEqual(body["steps"], 7)
        self.assertEqual(body["messages"], 10)
        self.assertEqual(body["api_calls"], 3)
        self.assertEqual(body["started_at"], 1000.0)
        self.assertEqual(body["last_activity_at"], 1500.0)
        self.assertIsNone(body["ended_at"])

    def test_ended_session_keeps_ended_at(self) -> None:
        body = self._get("local-ended").json()
        self.assertTrue(body["available"])
        self.assertEqual(body["turns"], 1)
        self.assertEqual(body["steps"], 0)
        self.assertEqual(body["ended_at"], 2240.0)

    def test_unknown_session_is_not_an_error(self) -> None:
        r = self._get("local-nope")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["available"])

    def test_missing_or_bad_session_id(self) -> None:
        self.assertFalse(self.client.get(f"{BASE}/session-stats").json()["available"])
        for bad in ("", "   ", "../state.db", "a b", "x" * 200, "sid;drop"):
            r = self._get(bad)
            self.assertEqual(r.status_code, 200, bad)
            self.assertFalse(r.json()["available"], bad)

    def test_missing_store_degrades(self) -> None:
        self.db.unlink()
        body = self._get("local-active").json()
        self.assertFalse(body["available"])
        self.assertIn("no session store", body["reason"])

    def test_corrupt_store_never_500s(self) -> None:
        self.db.write_bytes(b"not a sqlite database")
        r = self._get("local-active")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["available"])

    # ---------------------------------------------------- compaction counting
    def _line(self, sid: str, msgs=(211, 96), ts="2026-12-22 23:00:00") -> str:
        return (
            f"{ts},981 INFO [{sid}] agent.conversation_compression: "
            f"context compression done: session={sid} messages={msgs[0]}->{msgs[1]}"
            " rough_tokens=~102,603 awaiting_real_usage=true\n"
        )

    def _add_chain(self) -> None:
        # Conversation started after the default log timestamp, so the logs
        # cover it fully (not partial).
        started = datetime(2026, 12, 23, 9, 0, 0).timestamp()
        con = sqlite3.connect(self.db)
        con.executemany(
            "INSERT INTO sessions (id, started_at, parent_session_id, end_reason)"
            " VALUES (?, ?, ?, ?)",
            [
                ("s-old", started, None, "compression"),
                ("s-mid", started + 100, "s-old", "compression"),
                ("s-now", started + 200, "s-mid", None),
            ],
        )
        con.commit()
        con.close()

    def _write_logs(self, files: dict) -> Path:
        logs = self.home / "logs"
        logs.mkdir(exist_ok=True)
        for name, text in files.items():
            path = logs / name
            if name.endswith(".gz"):
                with gzip.open(path, "wt", encoding="utf-8") as fh:
                    fh.write(text)
            else:
                path.write_text(text, encoding="utf-8")
        return logs

    def test_compressions_count_logs_across_lineage_and_rotations(self) -> None:
        self._add_chain()
        con = sqlite3.connect(self.db)
        con.execute(
            "INSERT INTO sessions (id, started_at, parent_session_id, end_reason)"
            " VALUES ('s-unrelated', 40.0, NULL, NULL)"
        )
        con.commit()
        con.close()
        self._write_logs(
            {
                "agent.log": self._line("s-now", (211, 96)) + self._line("s-unrelated", (9, 4)),
                "agent.log.1": self._line("s-mid", (200, 90)) + self._line("s-mid", (210, 95)),
                "agent.log.2.gz": self._line("s-old", (190, 80)) + "2026-12-22 23:00:00 INFO unrelated\n",
                # Not a rotation name: must be ignored.
                "agent.log.bak": self._line("s-now", (999, 1)),
            }
        )
        body = self._get("s-now").json()
        self.assertTrue(body["available"])
        self.assertEqual(body["compressions"], 4)
        self.assertEqual(body["compressions_source"], "log")
        self.assertEqual(body["compressions_partial"], False)
        self.assertEqual(body["compressions_log"], 4)
        self.assertEqual(body["compressions_summary"], 0)
        self.assertEqual(body["lineage_size"], 3)
        # Any id in the chain counts the whole conversation (downward walk too).
        for sid in ("s-mid", "s-old"):
            self.assertEqual(self._get(sid).json()["compressions"], 4, sid)
        # An unrelated session only sees its own line.
        self.assertEqual(self._get("s-unrelated").json()["compressions"], 1)

    def test_compression_log_cache_refreshes_on_append_and_rotation(self) -> None:
        self._add_chain()
        logs = self._write_logs({"agent.log": self._line("s-now", (211, 96))})
        self.assertEqual(self._get("s-now").json()["compressions"], 1)

        # Appending must invalidate the cached parse (size/mtime change).
        with open(logs / "agent.log", "a", encoding="utf-8") as fh:
            fh.write(self._line("s-now", (220, 100)))
        self.assertEqual(self._get("s-now").json()["compressions"], 2)

        # Rotation: old content moves to .1, a fresh agent.log starts over.
        (logs / "agent.log").rename(logs / "agent.log.1")
        (logs / "agent.log").write_text(self._line("s-now", (230, 105)), encoding="utf-8")
        body = self._get("s-now").json()
        self.assertEqual(body["compressions"], 3)
        self.assertEqual(body["compressions_log"], 3)

    def test_compressions_fall_back_to_summary_rows_and_flag_it(self) -> None:
        self._add_chain()
        con = sqlite3.connect(self.db)
        con.executemany(
            "INSERT INTO messages (session_id, role, _compressed_summary) VALUES (?, ?, ?)",
            [
                ("s-mid", "user", 0),
                ("s-mid", "system", 1),
                ("s-mid", "system", 1),
                ("s-now", "system", 1),
            ],
        )
        con.commit()
        con.close()
        body = self._get("s-now").json()
        self.assertTrue(body["available"])
        self.assertEqual(body["compressions"], 3)
        self.assertEqual(body["compressions_source"], "summary")
        self.assertEqual(body["compressions_partial"], False)
        self.assertEqual(body["compressions_log"], 0)
        self.assertEqual(body["compressions_summary"], 3)

    def test_compression_log_wins_over_summary_rows(self) -> None:
        self._add_chain()
        self._write_logs(
            {
                "agent.log": self._line("s-now", (211, 96)),
                "agent.log.1": self._line("s-mid", (200, 90)) + self._line("s-mid", (210, 95)),
            }
        )
        con = sqlite3.connect(self.db)
        con.executemany(
            "INSERT INTO messages (session_id, role, _compressed_summary) VALUES (?, ?, ?)",
            [("s-mid", "system", 1), ("s-now", "system", 1)],
        )
        con.commit()
        con.close()
        body = self._get("s-now").json()
        self.assertEqual(body["compressions"], 3)
        self.assertEqual(body["compressions_source"], "log")
        self.assertEqual(body["compressions_summary"], 2)

    def test_summary_rows_used_when_logs_exist_without_matches(self) -> None:
        self._add_chain()
        self._write_logs({"agent.log": self._line("s-unrelated", (9, 4))})
        con = sqlite3.connect(self.db)
        con.execute(
            "INSERT INTO messages (session_id, role, _compressed_summary) VALUES ('s-now', 'system', 1)"
        )
        con.commit()
        con.close()
        body = self._get("s-now").json()
        self.assertEqual(body["compressions"], 1)
        self.assertEqual(body["compressions_source"], "summary")

    def test_session_reset_stops_the_lineage(self) -> None:
        con = sqlite3.connect(self.db)
        con.executemany(
            "INSERT INTO sessions (id, started_at, parent_session_id, end_reason)"
            " VALUES (?, ?, ?, ?)",
            [
                ("s-prev", 10.0, None, "session_reset"),
                ("s-new", 20.0, "s-prev", None),
            ],
        )
        con.commit()
        con.close()
        self._write_logs(
            {"agent.log": self._line("s-prev", (200, 90)) + self._line("s-prev", (210, 95))}
        )
        body = self._get("s-new").json()
        self.assertEqual(body["compressions"], 0)
        self.assertEqual(body["lineage_size"], 1)
        self.assertEqual(self._get("s-prev").json()["compressions"], 2)

    def test_delegate_branch_and_tool_forks_are_their_own_conversation(self) -> None:
        con = sqlite3.connect(self.db)
        con.executemany(
            "INSERT INTO sessions (id, started_at, parent_session_id, end_reason, model_config, source)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("p", 100.0, None, "compression", None, None),
                ("real", 110.0, "p", None, None, None),
                ("deleg", 105.0, "p", None, json.dumps({"_delegate_from": "p"}), None),
                ("branch", 106.0, "p", None, json.dumps({"_branched_from": "p"}), None),
                ("tool", 107.0, "p", None, None, "tool"),
            ],
        )
        con.commit()
        con.close()
        self._write_logs(
            {
                "agent.log": "".join(
                    self._line(sid, (200 + i, 90 + i))
                    for i, sid in enumerate(("p", "real", "deleg", "branch", "tool"))
                )
            }
        )
        body = self._get("real").json()
        self.assertEqual(body["lineage_size"], 2)
        self.assertEqual(body["compressions"], 2)  # p + real only
        # A delegate/branch/tool child never pulls its parent conversation in.
        for sid in ("deleg", "branch", "tool"):
            child = self._get(sid).json()
            self.assertEqual(child["lineage_size"], 1, sid)
            self.assertEqual(child["compressions"], 1, sid)

    def test_rollback_noop_lines_are_not_counted(self) -> None:
        self._add_chain()
        self._write_logs(
            {
                "agent.log": self._line("s-now", (120, 120))
                + self._line("s-now", (211, 96))
                + self._line("s-now", (211, 96), ts="2026-12-22 23:05:00")
            }
        )
        # The N->N rollback line is skipped; the two real lines (distinct
        # timestamps) both count.
        self.assertEqual(self._get("s-now").json()["compressions"], 2)

    def test_duplicate_line_across_rotations_counts_once(self) -> None:
        self._add_chain()
        line = self._line("s-now", (211, 96))
        self._write_logs({"agent.log": line, "agent.log.1": line, "agent.log.1.gz": line})
        body = self._get("s-now").json()
        self.assertEqual(body["compressions"], 1)

    def test_prefix_session_ids_are_not_confused(self) -> None:
        con = sqlite3.connect(self.db)
        con.executemany(
            "INSERT INTO sessions (id, started_at) VALUES (?, ?)",
            [("s-1", 100.0), ("s-10", 100.0), ("s-100", 100.0)],
        )
        con.commit()
        con.close()
        self._write_logs(
            {
                "agent.log": self._line("s-1", (1, 0))
                + self._line("s-10", (2, 1))
                + self._line("s-10", (3, 2))
                + self._line("s-100", (4, 3))
            }
        )
        self.assertEqual(self._get("s-1").json()["compressions"], 1)
        self.assertEqual(self._get("s-10").json()["compressions"], 2)
        self.assertEqual(self._get("s-100").json()["compressions"], 1)

    def test_persisted_high_water_mark_survives_log_rotation_out(self) -> None:
        self._add_chain()
        logs = self._write_logs(
            {
                "agent.log": self._line("s-now", (211, 96))
                + self._line("s-now", (220, 100), ts="2026-12-22 23:05:00")
            }
        )
        self.assertEqual(self._get("s-now").json()["compressions"], 2)
        cache_file = self.home / "plugin-data" / "hermes-status-rail" / "compressions.json"
        self.assertTrue(cache_file.is_file())
        # Logs rotate out completely: the count must not shrink.
        for p in logs.iterdir():
            p.unlink()
        body = self._get("s-now").json()
        self.assertEqual(body["compressions"], 2)
        self.assertEqual(body["compressions_log"], 2)
        self.assertEqual(body["compressions_source"], "log")
        # A fresh log that only shows one line must not lower the high-water mark.
        (logs / "agent.log").write_text(self._line("s-now", (230, 105)), encoding="utf-8")
        self.assertEqual(self._get("s-now").json()["compressions"], 2)

    def test_log_cache_keeps_other_profile_entries(self) -> None:
        self._add_chain()
        self._write_logs({"agent.log": self._line("s-now", (211, 96))})
        self.assertEqual(self._get("s-now").json()["compressions"], 1)
        first_key = str(self.home / "logs" / "agent.log")
        self.assertIn(first_key, plugin_api._COMPRESSION_LOG_CACHE)

        other = self.home / "other"
        (other / "logs").mkdir(parents=True)
        (other / "logs" / "agent.log").write_text("2026-12-22 23:00:00 INFO hello\n", encoding="utf-8")
        os.environ["HERMES_HOME"] = str(other)
        plugin_api._cache.update(at=0.0, cfg=None)
        try:
            plugin_api._compression_log_counts()
        finally:
            os.environ["HERMES_HOME"] = str(self.home)
            plugin_api._cache.update(at=0.0, cfg=None)
        # Scanning another profile's logs must not evict this profile's cached parse.
        self.assertIn(first_key, plugin_api._COMPRESSION_LOG_CACHE)

    def test_compressions_partial_when_logs_start_after_conversation(self) -> None:
        self._add_chain()
        # Oldest retained log starts hours after the conversation did.
        self._write_logs(
            {
                "agent.log": self._line(
                    "s-now", (211, 96), ts="2026-12-23 12:00:00"
                )
            }
        )
        body = self._get("s-now").json()
        self.assertEqual(body["compressions"], 1)
        self.assertEqual(body["compressions_source"], "log")
        self.assertEqual(body["compressions_partial"], True)

    def test_corrupt_gz_log_is_skipped_not_fatal(self) -> None:
        self._add_chain()
        logs = self.home / "logs"
        logs.mkdir()
        (logs / "agent.log").write_text(self._line("s-now", (211, 96)), encoding="utf-8")
        (logs / "agent.log.2.gz").write_bytes(b"not gzip at all")
        body = self._get("s-now").json()
        self.assertTrue(body["available"])
        self.assertEqual(body["compressions"], 1)
        self.assertEqual(body["compressions_source"], "log")

    def test_missing_logs_dir_degrades_to_none(self) -> None:
        body = self._get("local-active").json()
        self.assertTrue(body["available"])
        self.assertEqual(body["compressions"], 0)
        self.assertEqual(body["compressions_source"], "none")

    def test_legacy_schema_without_lineage_columns_still_answers(self) -> None:
        legacy_home = self.home / "legacy"
        legacy_home.mkdir()
        db = legacy_home / "state.db"
        con = sqlite3.connect(db)
        con.executescript(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, started_at REAL NOT NULL,"
            " last_activity_at REAL, ended_at REAL, message_count INTEGER, tool_call_count INTEGER,"
            " api_call_count INTEGER);"
            "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT);"
            "INSERT INTO sessions VALUES ('local-legacy', 1.0, 2.0, NULL, 1, 2, 3);"
        )
        con.commit()
        con.close()
        os.environ["HERMES_HOME"] = str(legacy_home)
        plugin_api._cache.update(at=0.0, cfg=None)
        try:
            body = self._get("local-legacy").json()
        finally:
            os.environ["HERMES_HOME"] = str(self.home)
            plugin_api._cache.update(at=0.0, cfg=None)
        self.assertTrue(body["available"])
        self.assertEqual(body["steps"], 2)
        self.assertEqual(body["compressions"], 0)
        self.assertEqual(body["lineage_size"], 1)


if __name__ == "__main__":
    unittest.main()
