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
import tracemalloc
import types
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


def tamper_entry_size(blob: bytes, name: str, size: int) -> bytes:
    """Rewrite one entry's uncompressed size in both zip headers.

    An attacker controls these fields: the header can claim 1 byte while the
    compressed stream inflates to megabytes.
    """
    data = bytearray(blob)
    raw_name = name.encode()
    for sig, size_at, name_len_at, name_at in (
        (b"PK\x03\x04", 22, 26, 30),  # local file header
        (b"PK\x01\x02", 24, 28, 46),  # central directory header
    ):
        start = 0
        while True:
            idx = data.find(sig, start)
            if idx < 0:
                break
            name_len = int.from_bytes(data[idx + name_len_at : idx + name_len_at + 2], "little")
            if bytes(data[idx + name_at : idx + name_at + name_len]) == raw_name:
                data[idx + size_at : idx + size_at + 4] = size.to_bytes(4, "little")
            start = idx + 4
    return bytes(data)


def flip_first_entry_data(blob: bytes) -> bytes:
    """Corrupt the compressed stream of the first entry (CRC / inflate error)."""
    data = bytearray(blob)
    idx = data.find(b"PK\x03\x04")
    name_len = int.from_bytes(data[idx + 26 : idx + 28], "little")
    extra_len = int.from_bytes(data[idx + 28 : idx + 30], "little")
    data[idx + 30 + name_len + extra_len] ^= 0xFF
    return bytes(data)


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

    # --- the pinned constants and the download itself -----------------------

    def test_pinned_constants_are_well_formed_and_shared_with_frontend(self) -> None:
        self.assertRegex(plugin_api.SAMPLE_PACK_SHA256, r"^[0-9a-f]{64}$")
        self.assertGreater(plugin_api.SAMPLE_PACK_BYTES, 0)
        self.assertLessEqual(plugin_api.SAMPLE_PACK_BYTES, plugin_api.SAMPLE_PACK_MAX_UNZIPPED)
        self.assertRegex(
            plugin_api.SAMPLE_PACK_URL,
            r"^https://github\.com/[^/]+/[^/]+/releases/download/v\d+\.\d+\.\d+/"
            r"hermes-status-rail-sample-look\.zip$",
        )
        self.assertGreater(plugin_api.SAMPLE_PACK_TIMEOUT, 0)
        self.assertLessEqual(plugin_api.SAMPLE_PACK_TIMEOUT, 60)
        self.assertRegex(plugin_api.SAMPLE_PACK_SET_ID, plugin_api.SET_ID_RE)
        js = (Path(plugin_api.__file__).resolve().parent.parent / "desktop" / "plugin.js").read_text(
            encoding="utf-8"
        )
        self.assertIn(plugin_api.SAMPLE_PACK_URL, js, "frontend fallback link uses the same pinned URL")

    def test_fetch_uses_pinned_url_timeout_and_bounded_read(self) -> None:
        seen: dict = {}
        payload = b"x" * (plugin_api.SAMPLE_PACK_BYTES + 5000)

        class _Resp:
            def __init__(self, data: bytes) -> None:
                self._data = data
                self._pos = 0

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, n: int = -1) -> bytes:
                if n == -1:
                    raise AssertionError("read() must be bounded")
                chunk = self._data[self._pos : self._pos + n]
                self._pos += len(chunk)
                return chunk

        class _Opener:
            def open(self, req, timeout=None):
                seen["url"] = req.full_url
                seen["timeout"] = timeout
                seen["ua"] = req.get_header("User-agent")
                return _Resp(payload)

        with patch.object(plugin_api, "_SAMPLE_OPENER", _Opener()):
            blob = plugin_api._sample_pack_fetch()
        self.assertEqual(seen["url"], plugin_api.SAMPLE_PACK_URL)
        self.assertEqual(seen["timeout"], plugin_api.SAMPLE_PACK_TIMEOUT)
        self.assertIn("hermes-status-rail/", seen["ua"])
        self.assertEqual(len(blob), plugin_api.SAMPLE_PACK_BYTES + 1)

    def test_fetch_gives_up_when_the_total_deadline_passes(self) -> None:
        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self, n: int = -1) -> bytes:
                return b"x" * 8

        class _Opener:
            def open(self, req, timeout=None):
                return _Resp()

        # First monotonic() call sets the deadline, the next one is already past it.
        ticks = iter([0.0, 10_000.0])
        with patch.object(plugin_api, "_SAMPLE_OPENER", _Opener()), patch.object(
            plugin_api.time, "monotonic", lambda: next(ticks)
        ):
            with self.assertRaises(TimeoutError):
                plugin_api._sample_pack_fetch()

    def test_network_failure_turns_into_the_fixed_502(self) -> None:
        class _Opener:
            def open(self, req, timeout=None):
                raise TimeoutError("trickled past the deadline")

        with patch.object(plugin_api, "_SAMPLE_OPENER", _Opener()):
            resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack download failed")
        self.assertNotIn("trickled", resp.text)
        self.assertFalse(self.set_dir.exists())

    def test_production_opener_installs_the_https_only_redirect_handler(self) -> None:
        handlers = plugin_api._SAMPLE_OPENER.handlers
        self.assertTrue(
            any(isinstance(h, plugin_api._HttpsOnlyRedirectHandler) for h in handlers),
            "the opener that fetches the pack must refuse non-https redirects",
        )

    def test_fetch_reads_once_per_recv_and_tightens_the_socket_timeout(self) -> None:
        seen = {"read1": [], "timeouts": []}

        class _Sock:
            def settimeout(self, value):
                seen["timeouts"].append(value)

        class _Resp:
            def __init__(self):
                self.fp = types.SimpleNamespace(raw=types.SimpleNamespace(_sock=_Sock()))
                self.chunks = [b"a" * 4]

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read1(self, n=-1):
                seen["read1"].append(n)
                return self.chunks.pop(0) if self.chunks else b""

        class _Opener:
            def open(self, req, timeout=None):
                return _Resp()

        # deadline = 100 + SAMPLE_PACK_TIMEOUT; the first loop tick sees the
        # full window, the second leaves SAMPLE_PACK_TIMEOUT - 10 seconds.
        ticks = iter([100.0, 100.0, 110.0])
        with patch.object(plugin_api, "_SAMPLE_OPENER", _Opener()), patch.object(
            plugin_api.time, "monotonic", lambda: next(ticks)
        ):
            blob = plugin_api._sample_pack_fetch()
        self.assertEqual(blob, b"a" * 4)
        self.assertEqual(seen["read1"], [65536, 65536], "read1 (one recv) is preferred over read()")
        self.assertEqual(seen["timeouts"], [plugin_api.SAMPLE_PACK_TIMEOUT, plugin_api.SAMPLE_PACK_TIMEOUT - 10.0])

    def test_redirect_hop_shares_the_deadline_and_never_drains_the_body(self) -> None:
        handler = plugin_api._HttpsOnlyRedirectHandler()
        seen = {"reads": [], "closed": 0, "opens": []}

        class _Body:
            def read(self, n=-1):
                seen["reads"].append(n)
                return b""

            def close(self):
                seen["closed"] += 1

        class _Parent:
            def open(self, req, timeout=None):
                req.timeout = timeout
                seen["opens"].append(req)
                return "opened"

        handler.parent = _Parent()
        req = plugin_api.urllib.request.Request(plugin_api.SAMPLE_PACK_URL)
        req.timeout = plugin_api.SAMPLE_PACK_TIMEOUT
        setattr(req, plugin_api._SAMPLE_DEADLINE_ATTR, 100.0)
        with patch.object(plugin_api.time, "monotonic", lambda: 88.0):
            out = handler.http_error_302(
                req, _Body(), 302, "Found", {"location": "https://objects.githubusercontent.com/x.zip"}
            )
        self.assertEqual(out, "opened")
        self.assertEqual(len(seen["opens"]), 1)
        hop2 = seen["opens"][0]
        self.assertEqual(hop2.full_url, "https://objects.githubusercontent.com/x.zip")
        self.assertEqual(hop2.timeout, 12.0)
        self.assertEqual(getattr(hop2, plugin_api._SAMPLE_DEADLINE_ATTR), 100.0)
        self.assertEqual(seen["reads"], [], "the discarded body is closed, not drained")
        self.assertEqual(seen["closed"], 1)

    def test_second_hop_tightens_its_timeout_to_the_same_deadline(self) -> None:
        handler = plugin_api._HttpsOnlyRedirectHandler()
        opened = []

        class _Parent:
            def open(self, req, timeout=None):
                req.timeout = timeout
                opened.append(req)
                return "opened"

        handler.parent = _Parent()
        req = plugin_api.urllib.request.Request(plugin_api.SAMPLE_PACK_URL)
        req.timeout = plugin_api.SAMPLE_PACK_TIMEOUT
        setattr(req, plugin_api._SAMPLE_DEADLINE_ATTR, 100.0)
        body = types.SimpleNamespace(read=lambda n=-1: b"", close=lambda: None)
        with patch.object(plugin_api.time, "monotonic", lambda: 88.0):
            handler.http_error_302(req, body, 302, "Found", {"location": "https://a.example/1.zip"})
        hop2 = opened[0]
        self.assertEqual(hop2.timeout, 12.0)
        with patch.object(plugin_api.time, "monotonic", lambda: 95.0):
            handler.http_error_302(hop2, body, 302, "Found", {"location": "https://b.example/2.zip"})
        self.assertEqual(len(opened), 2)
        self.assertEqual(opened[1].timeout, 5.0, "the third hop sees only 5 s left of the same deadline")
        with patch.object(plugin_api.time, "monotonic", lambda: 100.5):
            with self.assertRaises(TimeoutError):
                handler.http_error_302(opened[1], body, 302, "Found", {"location": "https://c.example/3.zip"})

    def test_redirect_hop_gives_up_when_the_deadline_passed(self) -> None:
        handler = plugin_api._HttpsOnlyRedirectHandler()
        closed = []

        class _Body:
            def read(self, n=-1):
                raise AssertionError("no body read after the deadline")

            def close(self):
                closed.append(True)

        handler.parent = types.SimpleNamespace(open=lambda *a, **kw: "opened")
        req = plugin_api.urllib.request.Request(plugin_api.SAMPLE_PACK_URL)
        req.timeout = plugin_api.SAMPLE_PACK_TIMEOUT
        setattr(req, plugin_api._SAMPLE_DEADLINE_ATTR, 100.0)
        with patch.object(plugin_api.time, "monotonic", lambda: 101.0):
            with self.assertRaises(TimeoutError):
                handler.http_error_302(
                    req, _Body(), 302, "Found", {"location": "https://objects.githubusercontent.com/x.zip"}
                )
        self.assertEqual(closed, [True])

    def test_redirect_handler_refuses_non_https(self) -> None:
        handler = plugin_api._HttpsOnlyRedirectHandler()
        req = plugin_api.urllib.request.Request("https://github.com/lee1985-cn/hermes-status-rail")
        closed = []
        fp = types.SimpleNamespace(close=lambda: closed.append(True))
        with self.assertRaises(plugin_api.urllib.error.HTTPError) as ctx:
            handler.redirect_request(req, fp, 302, "Found", {}, "http://example.test/x.zip")
        ctx.exception.close()
        self.assertEqual(closed, [True], "the rejected response body is closed right away")
        self.assertIsNot(ctx.exception.fp, fp)
        ok = handler.redirect_request(
            req, None, 302, "Found", {}, "https://objects.githubusercontent.com/x.zip"
        )
        self.assertEqual(ok.full_url, "https://objects.githubusercontent.com/x.zip")

    # --- the install -------------------------------------------------------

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


    def test_whole_pack_budget_is_enforced(self) -> None:
        blob = build_pack({f"{PREFIX}/videos/{st}.mp4": b"v" * 100 for st in plugin_api.STATES})
        with self.serve(blob):
            with patch.object(plugin_api, "SAMPLE_PACK_MAX_UNZIPPED", 300):
                resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack too large")
        self.assertFalse(self.set_dir.exists())

    def test_poster_limit_is_enforced_separately_from_video_limit(self) -> None:
        blob = build_pack()  # posters are "poster-<state>" (12 bytes), videos 10
        with self.serve(blob):
            with patch.object(plugin_api, "MAX_POSTER_BYTES", 4):
                resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack entry too large")
        self.assertFalse(self.set_dir.exists())

    def test_zip_bomb_entry_is_cut_off_by_the_bounded_read(self) -> None:
        entries = {f"{PREFIX}/videos/{st}.mp4": b"v" for st in plugin_api.STATES}
        # 2 MB of zeros compresses to a few hundred bytes; the header honestly
        # says 2 MB, and the read must stop at the limit instead of inflating it.
        entries[f"{PREFIX}/videos/idle.mp4"] = b"\0" * (2 * 1024 * 1024)
        blob = build_pack(entries)
        with self.serve(blob):
            with patch.object(plugin_api, "MAX_VIDEO_BYTES", 1024):
                resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack entry too large")
        self.assertFalse(self.set_dir.exists())

    def test_zip_entry_read_stays_within_the_remaining_budget(self) -> None:
        entries = {f"{PREFIX}/videos/{st}.mp4": b"v" for st in plugin_api.STATES}
        entries[f"{PREFIX}/videos/idle.mp4"] = b"\0" * (8 * 1024 * 1024)  # compresses to a few KB
        blob = build_pack(entries)
        with self.serve(blob):
            with patch.object(plugin_api, "SAMPLE_PACK_MAX_UNZIPPED", 1024):
                tracemalloc.start()
                try:
                    resp = self.client.post(f"{self.base}/sample-pack")
                    peak = tracemalloc.get_traced_memory()[1]
                finally:
                    tracemalloc.stop()
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack too large")
        self.assertLess(peak, 2 * 1024 * 1024, "must not inflate the entry to find out it is too big")

    def test_first_install_name_follows_backend_language(self) -> None:
        blob = build_pack()
        with self.serve(blob):
            with patch.object(plugin_api, "_language", lambda: "en"):
                resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()["name"], "Sample Look")

        self.assertEqual(self.client.delete(f"{self.base}/sets/sample-look").status_code, 200)
        with self.serve(blob):
            with patch.object(plugin_api, "_language", lambda: "zh"):
                resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertEqual(resp.json()["name"], "示例形象套")

    def test_swap_failure_restores_the_previous_look(self) -> None:
        good = build_pack()
        with self.serve(good):
            self.assertEqual(self.client.post(f"{self.base}/sample-pack").status_code, 200)
        before = (self.set_dir / "idle.mp4").read_bytes()

        real_replace = plugin_api.os.replace
        calls = {"n": 0}

        def flaky(src, dst):
            calls["n"] += 1
            if calls["n"] == 2:  # 1: set_dir → old_dir, 2: tmp → set_dir
                raise OSError("disk full")
            return real_replace(src, dst)

        second = build_pack({f"{PREFIX}/videos/{st}.mp4": b"v2" for st in plugin_api.STATES})
        with self.serve(second):
            with patch.object(plugin_api.os, "replace", side_effect=flaky):
                resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(calls["n"], 3, "old dir must be moved back after the failed swap")
        self.assertEqual(resp.status_code, 500)
        self.assertEqual(resp.json()["detail"], "sample pack install failed")
        self.assertEqual((self.set_dir / "idle.mp4").read_bytes(), before)
        listed = self.client.get(f"{self.base}/sets").json()
        self.assertEqual([s["id"] for s in listed["sets"]], [plugin_api.SAMPLE_PACK_SET_ID])
        self.assertTrue(listed["sets"][0]["complete"])
        self.assertEqual(self.leftovers(), [])

    def test_index_write_failure_removes_the_unregistered_look(self) -> None:
        blob = build_pack()
        with self.serve(blob):
            with patch.object(plugin_api, "_save_index", side_effect=OSError("no space")):
                resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 500)
        self.assertEqual(resp.json()["detail"], "sample pack install failed")
        self.assertFalse(self.set_dir.exists(), "no look on disk without an index entry")
        self.assertEqual(self.client.get(f"{self.base}/sets").json()["sample"]["installed"], False)

    def test_failed_registration_puts_back_the_look_it_replaced(self) -> None:
        # A look directory that exists without an index entry (e.g. a crash
        # between swap and index write): a failed first registration must not
        # destroy it — the old directory goes back where it was.
        self.set_dir.mkdir(parents=True, exist_ok=True)
        (self.set_dir / "idle.mp4").write_bytes(b"old-clip")
        blob = build_pack()
        with self.serve(blob):
            with patch.object(plugin_api, "_save_index", side_effect=OSError("no space")):
                resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 500)
        self.assertEqual((self.set_dir / "idle.mp4").read_bytes(), b"old-clip")
        self.assertEqual(
            [p.name for p in self.set_dir.iterdir() if p.name != "idle.mp4"], [],
            "the new clips do not stay next to the restored look",
        )

    def test_delete_of_the_sample_look_is_refused_while_installing(self) -> None:
        blob = build_pack()
        with self.serve(blob):
            self.assertEqual(self.client.post(f"{self.base}/sample-pack").status_code, 200)
        self.assertTrue(plugin_api._SAMPLE_LOCK.acquire(blocking=False))
        try:
            resp = self.client.delete(f"{self.base}/sets/sample-look")
        finally:
            plugin_api._SAMPLE_LOCK.release()
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["detail"], "sample pack install in progress")
        self.assertTrue(self.set_dir.is_dir())
        # Once the install is over the delete goes through again.
        self.assertEqual(self.client.delete(f"{self.base}/sets/sample-look").status_code, 200)
        self.assertFalse(self.set_dir.exists())

    def test_corrupt_entry_is_a_502_not_a_local_error(self) -> None:
        blob = flip_first_entry_data(build_pack())
        with self.serve(blob):
            resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack is corrupt")
        self.assertFalse(self.set_dir.exists())

    def test_unsupported_zip_central_directory_is_a_502(self) -> None:
        blob = build_pack()
        with self.serve(blob):
            with patch.object(plugin_api.zipfile, "ZipFile", side_effect=NotImplementedError("bad version")):
                resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack is not a zip")
        self.assertFalse(self.set_dir.exists())

    def test_entry_read_does_not_trust_the_zip_header_size(self) -> None:
        entries = {f"{PREFIX}/videos/{st}.mp4": b"v" for st in plugin_api.STATES}
        entries[f"{PREFIX}/videos/idle.mp4"] = b"\0" * (8 * 1024 * 1024)
        # The header lies: it claims the 8 MB clip is 1 byte. Trusting it and
        # calling an unbounded read() would inflate the whole stream first.
        blob = tamper_entry_size(build_pack(entries), f"{PREFIX}/videos/idle.mp4", 1)
        with self.serve(blob):
            with patch.object(plugin_api, "MAX_VIDEO_BYTES", 1024):
                tracemalloc.start()
                try:
                    resp = self.client.post(f"{self.base}/sample-pack")
                    peak = tracemalloc.get_traced_memory()[1]
                finally:
                    tracemalloc.stop()
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack is corrupt")
        self.assertLess(peak, 2 * 1024 * 1024, "must not inflate the entry past the header's lie")
        self.assertFalse(self.set_dir.exists())

    def test_unsafe_directory_entry_rejected(self) -> None:
        entries = {f"{PREFIX}/videos/{st}.mp4": f"video-{st}".encode() for st in plugin_api.STATES}
        entries[f"{PREFIX}/../evil/"] = b""
        blob = build_pack(entries)
        with self.serve(blob):
            resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack has an unsafe path")
        self.assertFalse(self.set_dir.exists())

    def test_symlink_directory_entry_rejected(self) -> None:
        blob = build_pack(symlink=f"{PREFIX}/evil/")
        with self.serve(blob):
            resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(resp.json()["detail"], "sample pack has a symlink entry")
        self.assertFalse(self.set_dir.exists())

    def test_download_http_error_closes_the_response(self) -> None:
        closed = []

        class _Fp:
            def close(self):
                closed.append(True)

        err = plugin_api.urllib.error.HTTPError(
            plugin_api.SAMPLE_PACK_URL, 404, "Not Found", {}, _Fp()
        )
        with patch.object(plugin_api, "_sample_pack_fetch", side_effect=err):
            resp = self.client.post(f"{self.base}/sample-pack")
        self.assertEqual(resp.status_code, 502)
        self.assertEqual(closed, [True], "the failed response is closed instead of left to GC")

    def test_sets_lock_is_not_reentrant(self) -> None:
        # An RLock would let a second request on the same event loop thread
        # slip into a locked /sets handler instead of waiting for it.
        self.assertTrue(plugin_api._SETS_LOCK.acquire(blocking=False))
        try:
            self.assertFalse(plugin_api._SETS_LOCK.acquire(blocking=False))
        finally:
            plugin_api._SETS_LOCK.release()

    def _upload_racing_a_reinstall(self, filename: str, content: bytes):
        """Upload while a real sample pack reinstall swaps the set directory.

        The upload streams its temp file into the old directory and takes the
        lock only at the end; the lock's __enter__ runs a genuine
        `_install_sample_pack` first, exactly as a concurrent POST /sample-pack
        would, so the upload then meets a brand-new directory under the same id.
        """
        blob = build_pack()
        with self.serve(blob):
            self.assertEqual(self.client.post(f"{self.base}/sample-pack").status_code, 200)
        fresh = build_pack({f"{PREFIX}/videos/{st}.mp4": f"new-{st}".encode() for st in plugin_api.STATES})
        real_lock = plugin_api._SETS_LOCK

        class _ReinstallingLock:
            def __enter__(self):
                with patch.object(plugin_api, "_SETS_LOCK", real_lock), patch.object(
                    plugin_api, "SAMPLE_PACK_BYTES", len(fresh)
                ), patch.object(plugin_api, "SAMPLE_PACK_SHA256", hashlib.sha256(fresh).hexdigest()):
                    plugin_api._install_sample_pack(plugin_api._sample_pack_media(fresh))
                real_lock.acquire()
                return self

            def __exit__(self, *exc):
                real_lock.release()
                return False

        with patch.object(plugin_api, "_SETS_LOCK", _ReinstallingLock()):
            return self.client.post(
                f"{self.base}/sets/sample-look/media/idle?kind=video",
                files={"file": (filename, content, "video/mp4")},
            )

    def test_upload_racing_a_reinstall_answers_409_same_extension(self) -> None:
        resp = self._upload_racing_a_reinstall("clip.mp4", b"clip-bytes")
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["detail"], "set changed during upload")
        self.assertEqual((self.set_dir / "idle.mp4").read_bytes(), b"new-idle")

    def test_upload_racing_a_reinstall_answers_409_and_keeps_the_new_clip(self) -> None:
        resp = self._upload_racing_a_reinstall("clip.webm", b"clip-bytes")
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["detail"], "set changed during upload")
        self.assertEqual((self.set_dir / "idle.mp4").read_bytes(), b"new-idle")
        self.assertFalse((self.set_dir / "idle.webm").exists())


if __name__ == "__main__":
    unittest.main()
