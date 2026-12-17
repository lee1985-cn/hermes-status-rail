"""Unit tests for the hermes-status-rail /session-stats route.

Runs against a throwaway HERMES_HOME holding a minimal SQLite session store,
so the real profile's state.db is never touched.

Run: cd dashboard && python3 -m unittest test_session_stats
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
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
    api_call_count INTEGER DEFAULT 0
);
CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL
);
"""


class SessionStatsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self._prev_home = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = str(self.home)
        plugin_api._cache.update(at=0.0, cfg=None)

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


if __name__ == "__main__":
    unittest.main()
