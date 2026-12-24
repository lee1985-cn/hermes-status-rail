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
        getattr(plugin_api, "_COMPRESSION_LAST_SEEN", {}).clear()
        getattr(plugin_api, "_STATS_MISS_SEEN", {}).clear()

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
        getattr(plugin_api, "_COMPRESSION_LAST_SEEN", {}).clear()
        getattr(plugin_api, "_STATS_MISS_SEEN", {}).clear()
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

    def test_rollback_warning_skips_done_but_same_length_real_counts(self) -> None:
        self._add_chain()
        warning = (
            "2026-12-22 23:00:00,980 WARNING [s-now] agent.conversation_compression: "
            "Compression rotation aborted and rolled back to the parent session (s-now): boom\n"
        )
        split_failed = (
            "2026-12-22 23:00:03,980 WARNING [s-now] agent.conversation_compression: "
            "Session DB compression split failed — new session will NOT be indexed: boom\n"
        )
        self._write_logs(
            {
                "agent.log": warning
                + self._line("s-now", (120, 120), ts="2026-12-22 23:00:01")
                + self._line("s-now", (211, 96), ts="2026-12-22 23:00:02")
                # A manual /compress can legitimately keep the same count.
                + self._line("s-now", (4, 4), ts="2026-12-22 23:00:04")
                + split_failed
                + self._line("s-now", (5, 5), ts="2026-12-22 23:00:05")
            }
        )
        # Skipped: the N->N line right after the rollback WARNING, and the one
        # right after the split-failure WARNING. Counted: the two real lines.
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
        self.assertEqual(body["compressions_partial"], True)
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

    def test_old_never_compressed_conversation_is_not_flagged_approximate(self) -> None:
        con = sqlite3.connect(self.db)
        con.execute(
            "INSERT INTO sessions (id, started_at, ended_at, end_reason)"
            " VALUES ('s-oldchat', 100.0, 200.0, 'session_reset')"
        )
        con.commit()
        con.close()
        self._write_logs({"agent.log": self._line("s-other", (9, 4))})
        body = self._get("s-oldchat").json()
        self.assertEqual(body["compressions"], 0)
        self.assertEqual(body["compressions_source"], "log")
        # Summary column exists, no summary rows, single segment → provably no
        # compaction ever, so not "~0 (may undercount)".
        self.assertEqual(body["compressions_partial"], False)

    def test_legacy_store_without_summary_column_hides_unknown_count(self) -> None:
        legacy_home = self.home / "legacy2"
        legacy_home.mkdir()
        (legacy_home / "logs").mkdir()
        (legacy_home / "logs" / "agent.log").write_text(
            self._line("s-other", (9, 4)), encoding="utf-8"
        )
        db = legacy_home / "state.db"
        con = sqlite3.connect(db)
        con.executescript(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, started_at REAL NOT NULL,"
            " last_activity_at REAL, ended_at REAL, message_count INTEGER, tool_call_count INTEGER,"
            " api_call_count INTEGER);"
            "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT);"
            "INSERT INTO sessions VALUES ('local-old', 1.0, 2.0, NULL, 1, 2, 3);"
        )
        con.commit()
        con.close()
        os.environ["HERMES_HOME"] = str(legacy_home)
        plugin_api._cache.update(at=0.0, cfg=None)
        plugin_api._COMPRESSION_LOG_CACHE.clear()
        try:
            body = self._get("local-old").json()
        finally:
            os.environ["HERMES_HOME"] = str(self.home)
            plugin_api._cache.update(at=0.0, cfg=None)
        self.assertTrue(body["available"])
        self.assertEqual(body["compressions"], 0)
        self.assertEqual(body["compressions_source"], "none")

    def test_contiguous_log_window_ignores_legacy_gz_gap(self) -> None:
        self._add_chain()
        self._write_logs(
            {
                "agent.log": self._line("s-now", (211, 96), ts="2026-12-23 10:00:00"),
                "agent.log.1": self._line("s-mid", (200, 90), ts="2026-12-23 08:00:00"),
                # Legacy leftover from weeks ago, no .2/.3 bridging it.
                "agent.log.2.gz": self._line("s-old", (190, 80), ts="2026-11-03 21:00:00"),
            }
        )
        _, _, oldest = plugin_api._compression_log_counts()
        self.assertEqual(
            datetime.fromtimestamp(oldest), datetime(2026, 12, 23, 8, 0, 0)
        )
        body = self._get("s-now").json()
        # The lineage started at 09:00, after the contiguous window starts at
        # 08:00 → fully covered, not partial (the Nov .gz must not fool it).
        self.assertEqual(body["compressions_partial"], False)

    def test_cache_trim_keeps_active_lineage_and_stores_all_seen_sessions(self) -> None:
        con = sqlite3.connect(self.db)
        con.executemany(
            "INSERT INTO sessions (id, started_at, parent_session_id, end_reason)"
            " VALUES (?, ?, ?, ?)",
            [("s-root", 10.0, None, "compression"), ("s-tip", 20.0, "s-root", None)],
        )
        con.commit()
        con.close()
        cache = self.home / "plugin-data" / "hermes-status-rail" / "compressions.json"
        cache.parent.mkdir(parents=True)
        stored = {"s-root": {"count": 2, "at": 1.0}, "s-tip": {"count": 2, "at": 1.0}}
        for i in range(600):
            stored[f"other-{i}"] = {"count": 1, "at": 1_700_000_000.0}
        cache.write_text(json.dumps({"sessions": stored}), encoding="utf-8")
        self._write_logs(
            {
                "agent.log": self._line("s-tip", (300, 100))
                + self._line("s-tip", (310, 105), ts="2026-12-22 23:01:00")
                + self._line("s-tip", (320, 110), ts="2026-12-22 23:02:00")
                + self._line("s-bg", (50, 20))
                + self._line("s-bg", (60, 25), ts="2026-12-22 23:05:00")
            }
        )
        body = self._get("s-tip").json()
        self.assertEqual(body["compressions"], 5)  # root 2 + tip (2 → 3)
        saved = json.loads(cache.read_text(encoding="utf-8"))["sessions"]
        self.assertEqual(saved["s-root"]["count"], 2, "old lineage segment must survive the trim")
        self.assertEqual(saved["s-tip"]["count"], 3)
        self.assertEqual(saved["s-bg"]["count"], 2, "background session high-water mark persisted")

    def test_reset_root_keeps_its_compression_chain(self) -> None:
        con = sqlite3.connect(self.db)
        con.executemany(
            "INSERT INTO sessions (id, started_at, parent_session_id, end_reason, model_config)"
            " VALUES (?, ?, ?, ?, ?)",
            [
                ("old", 10.0, None, "session_reset", None),
                ("r", 20.0, "old", "compression", json.dumps({"_reset_from": "old"})),
                ("c", 30.0, "r", None, None),
            ],
        )
        con.commit()
        con.close()
        self._write_logs(
            {
                "agent.log": self._line("r", (100, 50))
                + self._line("c", (120, 60), ts="2026-12-22 23:05:00")
            }
        )
        root = self._get("r").json()
        self.assertEqual(root["lineage_size"], 2)
        self.assertEqual(root["compressions"], 2)
        self.assertEqual(self._get("c").json()["lineage_size"], 2)

    def test_inherited_fork_marker_points_at_grandparent_not_parent(self) -> None:
        con = sqlite3.connect(self.db)
        con.executemany(
            "INSERT INTO sessions (id, started_at, parent_session_id, end_reason, model_config)"
            " VALUES (?, ?, ?, ?, ?)",
            [
                ("p", 10.0, None, None, None),
                ("d", 20.0, "p", "compression", json.dumps({"_delegate_from": "p"})),
                # Compression continuation copies model_config, so the marker
                # still names the grandparent p, not its own parent d.
                ("c", 30.0, "d", None, json.dumps({"_delegate_from": "p"})),
            ],
        )
        con.commit()
        con.close()
        self._write_logs(
            {
                "agent.log": self._line("d", (100, 50))
                + self._line("c", (120, 60), ts="2026-12-22 23:05:00")
            }
        )
        tip = self._get("c").json()
        self.assertEqual(tip["lineage_size"], 2)
        self.assertEqual(tip["compressions"], 2)
        # The delegate root itself is its own conversation start (Hermes
        # get_compression_lineage returns [d] for a fork root).
        self.assertEqual(self._get("d").json()["lineage_size"], 1)

    def test_corrupt_gz_log_is_skipped_not_fatal(self) -> None:
        self._add_chain()
        logs = self.home / "logs"
        logs.mkdir()
        (logs / "agent.log").write_text(self._line("s-now", (211, 96)), encoding="utf-8")
        (logs / "agent.log.2.gz").write_bytes(b"not gzip at all")
        with self.assertLogs(plugin_api.logger, level="INFO") as captured:
            body = self._get("s-now").json()
        self.assertTrue(
            any("compression log skipped: agent.log.2.gz" in line for line in captured.output),
            captured.output,
        )
        self.assertTrue(body["available"])
        self.assertEqual(body["compressions"], 1)
        self.assertEqual(body["compressions_source"], "log")

    def test_missing_logs_dir_degrades_to_none(self) -> None:
        body = self._get("local-active").json()
        self.assertTrue(body["available"])
        self.assertEqual(body["compressions"], 0)
        self.assertEqual(body["compressions_source"], "none")

    def test_sibling_compression_children_keep_focused_ancestor_lineage(self) -> None:
        # A parent can end up with two compression children (rollback then a new
        # compression, or resuming an older segment). Focusing the later branch
        # must keep the ancestor counts, not fall back to [sid].
        started = datetime(2026, 12, 23, 9, 0, 0).timestamp()
        con = sqlite3.connect(self.db)
        con.executemany(
            "INSERT INTO sessions (id, started_at, parent_session_id, end_reason)"
            " VALUES (?, ?, ?, ?)",
            [
                ("s-root", started, None, "compression"),
                ("s-early", started + 600, "s-root", "compression"),
                ("s-early2", started + 660, "s-early", None),
                ("s-late", started + 3600, "s-root", "compression"),
                ("s-late2", started + 3660, "s-late", None),
            ],
        )
        con.commit()
        con.close()
        self._write_logs(
            {
                "agent.log": self._line("s-root", (150, 70))
                + self._line("s-early", (160, 75))
                + self._line("s-early", (170, 80))
                + self._line("s-late", (180, 85))
                + self._line("s-late2", (190, 90)),
            }
        )
        # Focus the tip of the later branch: root → late → late2.
        late = self._get("s-late2").json()
        self.assertEqual(late["lineage_size"], 3)
        self.assertEqual(late["compressions"], 3)
        self.assertEqual(late["compressions_partial"], False)
        # Focusing a middle node still includes its ancestors and its own tip.
        mid = self._get("s-late").json()
        self.assertEqual(mid["lineage_size"], 3)
        self.assertEqual(mid["compressions"], 3)
        # The earlier sibling branch sees its own chain only.
        early = self._get("s-early2").json()
        self.assertEqual(early["lineage_size"], 3)
        self.assertEqual(early["compressions"], 3)

    def test_split_warning_is_scoped_to_its_session(self) -> None:
        con = sqlite3.connect(self.db)
        con.executemany(
            "INSERT INTO sessions (id, started_at) VALUES (?, ?)",
            [("s-a", 100.0), ("s-b", 100.0)],
        )
        con.commit()
        con.close()
        split_a = (
            "2026-12-23 10:00:00,000 WARNING [s-a] agent.conversation_compression: "
            "Session DB compression split failed — new session will NOT be indexed: boom\n"
        )
        self._write_logs(
            {
                "agent.log": split_a
                + self._line("s-b", (100, 50), ts="2026-12-23 10:00:01")
                # A's failed attempt right after its warning must be skipped.
                + self._line("s-a", (110, 55), ts="2026-12-23 10:00:02")
                # A later real compaction still counts.
                + self._line("s-a", (120, 60), ts="2026-12-23 10:00:10")
            }
        )
        self.assertEqual(self._get("s-b").json()["compressions"], 1)
        self.assertEqual(self._get("s-a").json()["compressions"], 1)

    def test_pending_warning_expires(self) -> None:
        con = sqlite3.connect(self.db)
        con.executemany(
            "INSERT INTO sessions (id, started_at) VALUES (?, ?)",
            [("s-a", 100.0), ("s-b", 100.0)],
        )
        con.commit()
        con.close()
        rollback_a = (
            "2026-12-23 10:00:00,000 WARNING [s-a] agent.conversation_compression: "
            "Compression rotation aborted and rolled back to the parent session (s-a): boom\n"
        )
        rollback_b = (
            "2026-12-23 10:00:00,000 WARNING [s-b] agent.conversation_compression: "
            "Compression rotation aborted and rolled back to the parent session (s-b): boom\n"
        )
        self._write_logs(
            {
                "agent.log": rollback_a
                + rollback_b
                + self._line("s-b", (100, 50), ts="2026-12-23 10:00:05")
                # Ten minutes later this is a fresh attempt, not the rolled-back one.
                + self._line("s-a", (120, 60), ts="2026-12-23 10:10:00")
            }
        )
        self.assertEqual(self._get("s-b").json()["compressions"], 0)
        self.assertEqual(self._get("s-a").json()["compressions"], 1)

    def test_pending_warning_crosses_rotation_boundary(self) -> None:
        self._add_chain()
        warning = (
            "2026-12-23 09:30:00,000 WARNING [s-now] agent.conversation_compression: "
            "Session DB compression split failed — new session will NOT be indexed: boom\n"
        )
        self._write_logs(
            {
                "agent.log.1": self._line("s-mid", (200, 90), ts="2026-12-23 09:20:00")
                + warning,
                "agent.log": self._line("s-now", (211, 96), ts="2026-12-23 09:30:01"),
            }
        )
        body = self._get("s-now").json()
        # s-mid's real line counts; s-now's done line right after the warning
        # that sat at the tail of the previous rotation does not.
        self.assertEqual(body["compressions"], 1)

    def test_cache_not_rewritten_when_log_window_exceeds_max_sessions(self) -> None:
        lines = "".join(
            self._line(f"s-bg-{i}", (200 + i, 90 + i)) for i in range(600)
        )
        self._write_logs({"agent.log": lines})
        self.assertEqual(self._get("local-active").json()["compressions"], 0)
        cache_file = self.home / "plugin-data" / "hermes-status-rail" / "compressions.json"
        self.assertTrue(cache_file.is_file())
        first = cache_file.stat()
        saved = json.loads(cache_file.read_text(encoding="utf-8"))["sessions"]
        self.assertEqual(len(saved), plugin_api._COMPRESSION_CACHE_MAX)
        # Second poll sees the same counts: no rewrite (same inode) and the
        # 500-entry trim stays stable.
        self._get("local-active")
        second = cache_file.stat()
        self.assertEqual(second.st_ino, first.st_ino)

    def test_focused_lineage_survives_trim_when_log_exceeds_max_sessions(self) -> None:
        self._add_chain()
        # Background sessions are scanned first, so every entry gets the same
        # `at` and the focused lineage (added last) is the first thing the
        # 500-entry trim drops.
        lines = "".join(
            self._line(f"s-bg-{i}", (200 + i, 90 + i)) for i in range(600)
        )
        lines += (
            self._line("s-old", (190, 80))
            + self._line("s-mid", (200, 90))
            + self._line("s-now", (211, 96))
        )
        self._write_logs({"agent.log": lines})
        cache_file = self.home / "plugin-data" / "hermes-status-rail" / "compressions.json"

        first = self._get("s-now").json()
        self.assertEqual(first["compressions"], 3)
        self.assertEqual(first["lineage_size"], 3)
        self.assertEqual(first["compressions_partial"], False)

        # Round 2 re-writes the trimmed lineage back into the cache and must
        # still report the same total.
        second = self._get("s-now").json()
        self.assertEqual(second["compressions"], 3)
        self.assertEqual(second["lineage_size"], 3)
        saved = json.loads(cache_file.read_text(encoding="utf-8"))["sessions"]
        for sid in ("s-old", "s-mid", "s-now"):
            self.assertIn(sid, saved)
        stable = cache_file.stat()

        # Round 3: lineage is now persisted and unchanged → no rewrite.
        third = self._get("s-now").json()
        self.assertEqual(third["compressions"], 3)
        self.assertEqual(cache_file.stat().st_ino, stable.st_ino)

    def test_two_same_second_split_failures_each_suppress_own_done(self) -> None:
        con = sqlite3.connect(self.db)
        con.execute("INSERT INTO sessions (id, started_at) VALUES ('s-a', 100.0)")
        con.commit()
        con.close()
        split = (
            "2026-12-23 10:00:00,000 WARNING [s-a] agent.conversation_compression: "
            "Session DB compression split failed — new session will NOT be indexed: boom\n"
        )
        # Two independent failed attempts in the same second, each followed by
        # its own done line: both done lines must be skipped.
        self._write_logs(
            {
                "agent.log": split
                + self._line("s-a", (100, 50), ts="2026-12-23 10:00:00")
                + split
                + self._line("s-a", (110, 55), ts="2026-12-23 10:00:00")
            }
        )
        self.assertEqual(self._get("s-a").json()["compressions"], 0)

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

    def test_split_warning_without_prefix_does_not_swallow_other_sessions(self) -> None:
        con = sqlite3.connect(self.db)
        con.executemany(
            "INSERT INTO sessions (id, started_at) VALUES (?, ?)",
            [("s-a", 100.0), ("s-b", 100.0)],
        )
        con.commit()
        con.close()
        # No [<session_id>] prefix on the warning: it cannot be attributed to a
        # session, so it must not swallow s-b's next "done" line.
        unattributed = (
            "2026-12-23 10:00:00,000 WARNING agent.conversation_compression: "
            "Session DB compression split failed — new session will NOT be indexed: boom\n"
        )
        self._write_logs(
            {
                "agent.log": unattributed
                + self._line("s-b", (100, 50), ts="2026-12-23 10:00:01")
                + self._line("s-a", (110, 55), ts="2026-12-23 10:00:02")
            }
        )
        self.assertEqual(self._get("s-b").json()["compressions"], 1)
        self.assertEqual(self._get("s-a").json()["compressions"], 1)

    def test_split_warning_duplicated_in_plain_and_gz_rotation_counts_once(self) -> None:
        con = sqlite3.connect(self.db)
        con.execute("INSERT INTO sessions (id, started_at) VALUES ('s-a', 100.0)")
        con.commit()
        con.close()
        split = (
            "2026-12-23 10:00:00,000 WARNING [s-a] agent.conversation_compression: "
            "Session DB compression split failed — new session will NOT be indexed: boom\n"
        )
        # agent.log.1 and agent.log.1.gz are two copies of the same rotation:
        # the warning must yield one pending entry, so only the first "done"
        # is suppressed and the later real compaction still counts.
        self._write_logs(
            {
                "agent.log.1": split,
                "agent.log.1.gz": split,
                "agent.log": self._line("s-a", (100, 50), ts="2026-12-23 10:00:01")
                + self._line("s-a", (110, 55), ts="2026-12-23 10:00:05"),
            }
        )
        self.assertEqual(self._get("s-a").json()["compressions"], 1)

    def test_focused_parent_walks_the_latest_compression_child(self) -> None:
        started = datetime(2026, 12, 23, 9, 0, 0).timestamp()
        con = sqlite3.connect(self.db)
        con.executemany(
            "INSERT INTO sessions (id, started_at, parent_session_id, end_reason)"
            " VALUES (?, ?, ?, ?)",
            [
                ("s-root", started, None, "compression"),
                ("s-early", started + 600, "s-root", "compression"),
                ("s-early2", started + 660, "s-early", None),
                ("s-late", started + 3600, "s-root", "compression"),
                ("s-late2", started + 3660, "s-late", None),
            ],
        )
        con.commit()
        con.close()
        self._write_logs(
            {
                "agent.log": self._line("s-root", (150, 70))
                + self._line("s-early", (160, 75))
                + self._line("s-late", (180, 85))
                + self._line("s-late2", (190, 90)),
            }
        )
        # Focusing the parent itself must follow the newest continuation, not
        # the abandoned earliest compression child.
        root = self._get("s-root").json()
        self.assertEqual(root["lineage_size"], 3)
        self.assertEqual(root["compressions"], 3)

    def test_log_chain_gap_uses_adjacent_rotation_boundary(self) -> None:
        self._write_logs(
            {
                # Newest rotation starts 18:00.
                "agent.log": self._line("s-now", (211, 96), ts="2026-12-23 18:00:00"),
                # Middle rotation starts 09:00 and ends 17:50 (connected to
                # agent.log), but its first timestamp is what the next file
                # must connect to.
                "agent.log.1": self._line("s-mid", (200, 90), ts="2026-12-23 09:00:00")
                + self._line("s-mid", (201, 91), ts="2026-12-23 17:50:00"),
                # Older rotation ends 09:05 — only 5 min before .1 starts, so
                # it belongs to the contiguous window.
                "agent.log.2": self._line("s-old", (190, 80), ts="2026-12-23 08:00:00")
                + self._line("s-old", (191, 81), ts="2026-12-23 09:05:00"),
                # Far older leftover: its end is 12 h before .2 starts.
                "agent.log.3": self._line("s-ancient", (100, 40), ts="2026-12-22 12:00:00"),
            }
        )
        _, _, oldest = plugin_api._compression_log_counts()
        self.assertEqual(
            datetime.fromtimestamp(oldest), datetime(2026, 12, 23, 8, 0, 0)
        )

    def test_log_timestamp_helper_matches_local_epoch(self) -> None:
        expected = datetime(2026, 12, 23, 10, 0, 0).timestamp()
        self.assertEqual(plugin_api._parse_log_ts("2026-12-23 10:00:00"), expected)
        self.assertIsNone(plugin_api._parse_log_ts("not a timestamp"))


if __name__ == "__main__":
    unittest.main()
