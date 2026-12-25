"""Unit tests for the one-click sample look pack install (POST /sample-pack).

The real pack is a GitHub Release asset; these tests never touch the network —
they build a zip in the same shape and pin its size/sha256 so the verification
path (size, sha256, zip-slip, symlink, entry caps, required states) is what is
actually exercised.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import plugin_api

PREFIX = "hermes-status-rail-sample-look"


def build_pack(entries: dict[str, bytes] | None = None, *, symlink: str | None = None) -> bytes:
    """Build a zip shaped like the real sample pack, plus any overrides."""
    files: dict[str, bytes] = {}
    if entries is None:
        for st in plugin_api.STATES:
            files[f"{PREFIX}/videos/{st}.mp4"] = f"video-{st}".encode()
            files[f"{PREFIX}/posters/{st}.jpg"] = f"poster-{st}".encode()
    else:
        files = dict(entries)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = 0o120777 << 16  # S_IFLNK
            zf.writestr(info, "/etc/passwd")
    return buf.getvalue()


class SamplePackTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._prev_hermes_home = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = self._tmp.name
        plugin_api._cache.update(at=0.0, cfg=None)

        app = FastAPI()
        app.include_router(plugin_api.router, prefix="/api/plugins/hermes-status-rail")
        self.client = TestClient(app)
        self.base = "/api/plugins/hermes-status-rail"
        self.home = Path(self._tmp.name)
        self.media_root = self.home / "plugin-data" / "hermes-status-rail" / "media"
        self.set_dir = self.media_root / "sets" / plugin_api.SAMPLE_PACK_SET_ID

    def tearDown(self) -> None:
        if self._prev_hermes_home is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = self._prev_hermes_home
        self._tmp.cleanup()

    @contextlib.contextmanager
    def serve(self, blob: bytes):
        """Make `blob` the expected pack: fetch returns it, size+sha match it."""
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(plugin_api, "_sample_pack_fetch", lambda: blob))
            stack.enter_context(patch.object(plugin_api, "SAMPLE_PACK_BYTES", len(blob)))
            stack.enter_context(
                patch.object(plugin_api, "SAMPLE_PACK_SHA256", hashlib.sha256(blob).hexdigest())
            )
            yield

    def leftovers(self) -> list[str]:
        if not self.media_root.is_dir():
            return []
        return sorted(p.name for p in self.media_root.iterdir() if p.name.startswith(".sample"))

    def test_install_creates_look_registers_it_and_marks_installed(self) -> None:
        blob = build_pack()
        with self.serve(blob):
            resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["set_id"], plugin_api.SAMPLE_PACK_SET_ID)
        self.assertEqual(body["files"], 10)
        self.assertEqual(body["bytes"], sum(
            len(f"video-{st}".encode()) + len(f"poster-{st}".encode()) for st in plugin_api.STATES
        ))

        for st in plugin_api.STATES:
            self.assertTrue((self.set_dir / f"{st}.mp4").is_file())
            self.assertTrue((self.set_dir / "posters" / f"{st}.jpg").is_file())
        self.assertEqual(self.leftovers(), [])

        listed = self.client.get(f"{self.base}/sets").json()
        self.assertTrue(listed["sample"]["installed"])
        self.assertEqual(listed["sample"]["set_id"], plugin_api.SAMPLE_PACK_SET_ID)
        self.assertEqual(listed["active"], plugin_api.SAMPLE_PACK_SET_ID)
        # First look becomes the stored pick too (manual mode's fallback).
        self.assertEqual(listed["selected"], plugin_api.SAMPLE_PACK_SET_ID)
        item = next(s for s in listed["sets"] if s["id"] == plugin_api.SAMPLE_PACK_SET_ID)
        self.assertTrue(item["complete"])
        self.assertEqual(item["states"]["idle"]["video"], "idle.mp4")
        self.assertEqual(item["states"]["idle"]["poster"], "posters/idle.jpg")
        # The media route serves what was installed.
        media = self.client.get(f"{self.base}/media/sample-look/idle?kind=video")
        self.assertEqual(media.status_code, 200)
        self.assertEqual(media.content, b"video-idle")

    def test_second_install_replaces_files_and_keeps_rename(self) -> None:
        first = build_pack()
        with self.serve(first):
            self.assertEqual(self.client.post(f"{self.base}/sample-pack").status_code, 200)
        renamed = self.client.patch(f"{self.base}/sets/sample-look", json={"name": "我的示例"})
        self.assertEqual(renamed.status_code, 200)

        second_entries = {
            f"{PREFIX}/videos/{st}.mp4": f"v2-{st}".encode() for st in plugin_api.STATES
        }
        second = build_pack(second_entries)
        with self.serve(second):
            resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["name"], "我的示例")
        self.assertEqual((self.set_dir / "idle.mp4").read_bytes(), b"v2-idle")
        # Old posters from the first install are gone with the replaced directory.
        self.assertFalse((self.set_dir / "posters" / "idle.jpg").exists())
        listed = self.client.get(f"{self.base}/sets").json()
        self.assertEqual([s["id"] for s in listed["sets"]], [plugin_api.SAMPLE_PACK_SET_ID])
        self.assertEqual(self.leftovers(), [])

    def test_install_does_not_steal_active_from_existing_look(self) -> None:
        created = self.client.post(f"{self.base}/sets", json={"name": "我的形象"}).json()
        blob = build_pack()
        with self.serve(blob):
            self.assertEqual(self.client.post(f"{self.base}/sample-pack").status_code, 200)
        listed = self.client.get(f"{self.base}/sets").json()
        self.assertEqual(listed["selected"], created["id"])
        self.assertEqual(listed["active"], created["id"])
        self.assertTrue(listed["sample"]["installed"])
        self.assertEqual(len(listed["sets"]), 2)

    def test_checksum_mismatch_rejected_and_nothing_written(self) -> None:
        blob = build_pack()
        with self.serve(blob):
            with patch.object(plugin_api, "SAMPLE_PACK_SHA256", "0" * 64):
                resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack checksum mismatch")
        self.assertFalse(self.set_dir.exists())
        self.assertFalse(self.media_root.is_dir())
        self.assertFalse(self.client.get(f"{self.base}/sets").json()["sample"]["installed"])

    def test_size_mismatch_rejected(self) -> None:
        blob = build_pack()
        with self.serve(blob):
            with patch.object(plugin_api, "SAMPLE_PACK_BYTES", len(blob) + 1):
                resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack size mismatch")
        self.assertFalse(self.set_dir.exists())

    def test_not_a_zip_rejected(self) -> None:
        blob = b"definitely not a zip"
        with self.serve(blob):
            resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack is not a zip")
        self.assertFalse(self.set_dir.exists())

    def test_zip_slip_entry_rejected(self) -> None:
        entries = {f"{PREFIX}/videos/{st}.mp4": b"v" for st in plugin_api.STATES}
        entries[f"{PREFIX}/../evil.mp4"] = b"evil"
        blob = build_pack(entries)
        with self.serve(blob):
            resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack has an unsafe path")
        self.assertFalse(self.set_dir.exists())
        self.assertEqual(list(self.home.rglob("evil.mp4")), [])

    def test_absolute_path_entry_rejected(self) -> None:
        entries = {f"{PREFIX}/videos/{st}.mp4": b"v" for st in plugin_api.STATES}
        entries["/tmp/evil.mp4"] = b"evil"
        blob = build_pack(entries)
        with self.serve(blob):
            resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack has an unsafe path")
        self.assertFalse(self.set_dir.exists())

    def test_backslash_path_entry_rejected(self) -> None:
        entries = {f"{PREFIX}/videos/{st}.mp4": b"v" for st in plugin_api.STATES}
        entries[f"{PREFIX}\\videos\\evil.mp4"] = b"evil"
        blob = build_pack(entries)
        with self.serve(blob):
            resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack has an unsafe path")
        self.assertFalse(self.set_dir.exists())

    def test_symlink_entry_rejected(self) -> None:
        entries = {
            f"{PREFIX}/videos/{st}.mp4": b"v" for st in plugin_api.STATES if st != "idle"
        }
        blob = build_pack(entries, symlink=f"{PREFIX}/videos/idle.mp4")
        with self.serve(blob):
            resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack has a symlink entry")
        self.assertFalse(self.set_dir.exists())

    def test_too_many_entries_rejected(self) -> None:
        blob = build_pack()
        with self.serve(blob):
            with patch.object(plugin_api, "SAMPLE_PACK_MAX_ENTRIES", 3):
                resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack has too many entries")

    def test_oversized_entry_rejected(self) -> None:
        blob = build_pack()
        with self.serve(blob):
            with patch.object(plugin_api, "MAX_VIDEO_BYTES", 4):
                resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack entry too large")
        self.assertFalse(self.set_dir.exists())

    def test_missing_required_state_rejected(self) -> None:
        entries = {
            f"{PREFIX}/videos/{st}.mp4": b"v" for st in plugin_api.STATES if st != "milestone"
        }
        blob = build_pack(entries)
        with self.serve(blob):
            resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack is missing required states")
        self.assertFalse(self.set_dir.exists())

    def test_empty_pack_rejected(self) -> None:
        blob = build_pack({f"{PREFIX}/LICENSE": b"CC0", f"{PREFIX}/README.md": b"hi"})
        with self.serve(blob):
            resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack has no media")

    def test_docs_and_unknown_entries_are_ignored(self) -> None:
        entries = {
            f"{PREFIX}/LICENSE": b"CC0",
            f"{PREFIX}/README.md": b"hi",
            f"{PREFIX}/videos/notes.txt": b"nope",
            f"{PREFIX}/posters/idle.gif": b"nope",
        }
        for st in plugin_api.STATES:
            entries[f"{PREFIX}/videos/{st}.mp4"] = f"video-{st}".encode()
        blob = build_pack(entries)
        with self.serve(blob):
            resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()["files"], 5)
        self.assertEqual(
            sorted(p.name for p in self.set_dir.iterdir()),
            ["creating.mp4", "idle.mp4", "milestone.mp4", "posters", "thinking.mp4", "working.mp4"],
        )
        self.assertFalse((self.set_dir / "LICENSE").exists())
        self.assertFalse((self.set_dir / "README.md").exists())
        self.assertFalse((self.set_dir / "posters" / "idle.gif").exists())

    def test_optional_states_installed_when_present(self) -> None:
        entries = {}
        for st in plugin_api.ALL_STATES:
            entries[f"{PREFIX}/videos/{st}.mp4"] = f"video-{st}".encode()
            entries[f"{PREFIX}/posters/{st}.webp"] = f"poster-{st}".encode()
        blob = build_pack(entries)
        with self.serve(blob):
            resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()["files"], 14)
        self.assertTrue((self.set_dir / "done.mp4").is_file())
        self.assertTrue((self.set_dir / "posters" / "error.webp").is_file())
        item = next(
            s
            for s in self.client.get(f"{self.base}/sets").json()["sets"]
            if s["id"] == plugin_api.SAMPLE_PACK_SET_ID
        )
        self.assertTrue(item["complete"])
        self.assertEqual(item["states"]["done"]["video"], "done.mp4")

    def test_download_failure_returns_fixed_reason(self) -> None:
        with patch.object(
            plugin_api, "_sample_pack_fetch", side_effect=OSError("boom /root/secret/path")
        ):
            resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        body = resp.text
        self.assertIn("sample pack download failed", body)
        self.assertNotIn("secret", body)
        self.assertFalse(self.set_dir.exists())

    def test_concurrent_install_answers_409(self) -> None:
        blob = build_pack()
        acquired = plugin_api._SAMPLE_LOCK.acquire(blocking=False)
        self.assertTrue(acquired)
        try:
            with self.serve(blob):
                resp = self.client.post(f"{self.base}/sample-pack")
        finally:
            plugin_api._SAMPLE_LOCK.release()
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["detail"], "sample pack install already running")
        self.assertFalse(self.set_dir.exists())
        # The lock is released again after a normal call.
        with self.serve(blob):
            self.assertEqual(self.client.post(f"{self.base}/sample-pack").status_code, 200)

    def test_failed_install_keeps_previous_look_intact(self) -> None:
        good = build_pack()
        with self.serve(good):
            self.assertEqual(self.client.post(f"{self.base}/sample-pack").status_code, 200)
        # A later pack that fails verification must not remove or alter the look.
        bad = build_pack({f"{PREFIX}/videos/idle.mp4": b"only-idle"})
        with self.serve(bad):
            self.assertEqual(self.client.post(f"{self.base}/sample-pack").status_code, 502)
        self.assertEqual((self.set_dir / "idle.mp4").read_bytes(), b"video-idle")
        listed = self.client.get(f"{self.base}/sets").json()
        self.assertEqual([s["id"] for s in listed["sets"]], [plugin_api.SAMPLE_PACK_SET_ID])
        self.assertTrue(listed["sets"][0]["complete"])
        self.assertEqual(self.leftovers(), [])


if __name__ == "__main__":
    unittest.main()
