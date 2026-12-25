"""Unit tests for hermes-status-rail avatar sets management API."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import plugin_api


class SetsApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._prev_hermes_home = os.environ.get("HERMES_HOME")
        os.environ["HERMES_HOME"] = self._tmp.name
        plugin_api._cache.update(at=0.0, cfg=None)

        app = FastAPI()
        app.include_router(plugin_api.router, prefix="/api/plugins/hermes-status-rail")
        self.client = TestClient(app)
        self.base = "/api/plugins/hermes-status-rail"
        self.media_root = Path(self._tmp.name) / "plugin-data" / "hermes-status-rail" / "media"

    def tearDown(self) -> None:
        if self._prev_hermes_home is None:
            os.environ.pop("HERMES_HOME", None)
        else:
            os.environ["HERMES_HOME"] = self._prev_hermes_home
        self._tmp.cleanup()

    def test_empty_dir_get_sets_returns_empty(self) -> None:
        resp = self.client.get(f"{self.base}/sets")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json(),
            {
                "active": None,
                "selected": None,
                "rotate": {"mode": "manual", "every_min": 360},
                "pool": 0,
                "sets": [],
                "sample": {
                    "set_id": plugin_api.SAMPLE_PACK_SET_ID,
                    "installed": False,
                    "url": plugin_api.SAMPLE_PACK_URL,
                },
            },
        )

    def test_corrupt_index_json_returns_empty_without_error(self) -> None:
        self.media_root.mkdir(parents=True, exist_ok=True)
        (self.media_root / "index.json").write_text("{not valid json", encoding="utf-8")
        resp = self.client.get(f"{self.base}/sets")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(
            resp.json(),
            {
                "active": None,
                "selected": None,
                "rotate": {"mode": "manual", "every_min": 360},
                "pool": 0,
                "sets": [],
                "sample": {
                    "set_id": plugin_api.SAMPLE_PACK_SET_ID,
                    "installed": False,
                    "url": plugin_api.SAMPLE_PACK_URL,
                },
            },
        )

    def test_create_list_rename_delete_lifecycle(self) -> None:
        create = self.client.post(f"{self.base}/sets", json={"name": "  首批  "})
        self.assertEqual(create.status_code, 201)
        created = create.json()
        set_id = created["id"]
        self.assertRegex(set_id, plugin_api.SET_ID_RE)
        self.assertEqual(created["name"], "首批")
        self.assertTrue((self.media_root / "sets" / set_id / "posters").is_dir())

        listed = self.client.get(f"{self.base}/sets").json()
        self.assertEqual(listed["active"], set_id)
        self.assertEqual(len(listed["sets"]), 1)
        item = listed["sets"][0]
        self.assertEqual(item["name"], "首批")
        self.assertFalse(item["complete"])
        self.assertEqual(set(item["states"].keys()), set(plugin_api.ALL_STATES))
        for st in plugin_api.ALL_STATES:
            self.assertEqual(item["states"][st], {"video": None, "poster": None})

        # Empty name falls back to "Set N"
        second = self.client.post(f"{self.base}/sets", json={"name": "   "})
        self.assertEqual(second.status_code, 201)
        self.assertEqual(second.json()["name"], "Set 2")

        renamed = self.client.patch(f"{self.base}/sets/{set_id}", json={"name": "新名"})
        self.assertEqual(renamed.status_code, 200)
        self.assertEqual(renamed.json(), {"id": set_id, "name": "新名"})

        deleted = self.client.delete(f"{self.base}/sets/{set_id}")
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(deleted.json(), {"ok": True, "active": second.json()["id"]})
        self.assertFalse((self.media_root / "sets" / set_id).exists())

        after = self.client.get(f"{self.base}/sets").json()
        self.assertEqual([s["id"] for s in after["sets"]], [second.json()["id"]])

    def test_active_fallback_on_delete_until_none(self) -> None:
        s1 = self.client.post(f"{self.base}/sets", json={"name": "One"}).json()["id"]
        s2 = self.client.post(f"{self.base}/sets", json={"name": "Two"}).json()["id"]
        s3 = self.client.post(f"{self.base}/sets", json={"name": "Three"}).json()["id"]

        put = self.client.put(f"{self.base}/sets/active", json={"id": s2})
        self.assertEqual(put.status_code, 200)
        self.assertEqual(put.json(), {"active": s2})

        d1 = self.client.delete(f"{self.base}/sets/{s2}")
        self.assertEqual(d1.status_code, 200)
        self.assertEqual(d1.json(), {"ok": True, "active": s1})

        d2 = self.client.delete(f"{self.base}/sets/{s1}")
        self.assertEqual(d2.status_code, 200)
        self.assertEqual(d2.json(), {"ok": True, "active": s3})

        d3 = self.client.delete(f"{self.base}/sets/{s3}")
        self.assertEqual(d3.status_code, 200)
        self.assertEqual(d3.json(), {"ok": True, "active": None})

    def test_upload_and_fetch_video_and_poster_exact_bytes(self) -> None:
        set_id = self.client.post(f"{self.base}/sets", json={"name": "MediaSet"}).json()["id"]
        video_bytes = b"\x00\x00\x00\x18ftypmp42fake-video-payload"
        poster_bytes = b"\x89PNG\r\n\x1a\nfake-poster-payload"

        up_v = self.client.post(
            f"{self.base}/sets/{set_id}/media/idle",
            files={"file": ("../../evil/user-name.MP4", video_bytes, "video/mp4")},
        )
        self.assertEqual(up_v.status_code, 200)
        self.assertEqual(
            up_v.json(),
            {"state": "idle", "kind": "video", "file": "idle.mp4", "bytes": len(video_bytes)},
        )

        up_p = self.client.post(
            f"{self.base}/sets/{set_id}/media/idle?kind=poster",
            files={"file": ("cover.png", poster_bytes, "image/png")},
        )
        self.assertEqual(up_p.status_code, 200)
        self.assertEqual(
            up_p.json(),
            {"state": "idle", "kind": "poster", "file": "posters/idle.png", "bytes": len(poster_bytes)},
        )

        get_v = self.client.get(f"{self.base}/media/{set_id}/idle")
        self.assertEqual(get_v.status_code, 200)
        self.assertEqual(get_v.content, video_bytes)
        self.assertEqual(get_v.headers["content-type"], "video/mp4")
        self.assertEqual(get_v.headers["cache-control"], "public, max-age=60")

        get_p = self.client.get(f"{self.base}/media/{set_id}/idle?kind=poster")
        self.assertEqual(get_p.status_code, 200)
        self.assertEqual(get_p.content, poster_bytes)
        self.assertEqual(get_p.headers["content-type"], "image/png")
        self.assertEqual(get_p.headers["cache-control"], "public, max-age=60")

        # Complete becomes True only when all 5 states have video
        for st in ("thinking", "working", "creating", "milestone"):
            r = self.client.post(
                f"{self.base}/sets/{set_id}/media/{st}",
                files={"file": (f"{st}.mp4", b"v", "video/mp4")},
            )
            self.assertEqual(r.status_code, 200)
        listed = self.client.get(f"{self.base}/sets").json()
        self.assertTrue(listed["sets"][0]["complete"])

        del_v = self.client.delete(f"{self.base}/sets/{set_id}/media/idle?kind=video")
        self.assertEqual(del_v.status_code, 200)
        self.assertEqual(del_v.json(), {"ok": True})
        self.assertEqual(self.client.get(f"{self.base}/media/{set_id}/idle").status_code, 404)

    def test_optional_done_error_slots_fall_back_to_idle(self) -> None:
        set_id = self.client.post(f"{self.base}/sets", json={"name": "Optional"}).json()["id"]
        for st in ("idle", "thinking", "working", "creating", "milestone"):
            r = self.client.post(
                f"{self.base}/sets/{set_id}/media/{st}",
                files={"file": (f"{st}.mp4", b"v", "video/mp4")},
            )
            self.assertEqual(r.status_code, 200)

        # No done clip yet → the rail borrows idle's URL for done / error.
        ui = self.client.get(f"{self.base}/state").json()["ui"]
        self.assertEqual(ui["media"]["done"], ui["media"]["idle"])
        self.assertEqual(ui["media"]["error"], ui["media"]["idle"])

        # A dedicated done clip gets its own URL; complete stays true.
        up = self.client.post(
            f"{self.base}/sets/{set_id}/media/done",
            files={"file": ("done.mp4", b"done-bytes", "video/mp4")},
        )
        self.assertEqual(up.status_code, 200)
        self.assertEqual(up.json()["file"], "done.mp4")
        listed = self.client.get(f"{self.base}/sets").json()
        self.assertTrue(listed["sets"][0]["complete"])
        self.assertEqual(listed["sets"][0]["states"]["done"]["video"], "done.mp4")
        ui = self.client.get(f"{self.base}/state").json()["ui"]
        self.assertEqual(
            ui["media"]["done"]["video"],
            f"/api/plugins/hermes-status-rail/media/{set_id}/done?kind=video",
        )
        self.assertEqual(ui["media"]["error"], ui["media"]["idle"])
        got = self.client.get(f"{self.base}/media/{set_id}/done")
        self.assertEqual(got.content, b"done-bytes")

        # Removing the done clip restores the idle fallback.
        d = self.client.delete(f"{self.base}/sets/{set_id}/media/done?kind=video")
        self.assertEqual(d.status_code, 200)
        ui = self.client.get(f"{self.base}/state").json()["ui"]
        self.assertEqual(ui["media"]["done"], ui["media"]["idle"])

    def test_optional_slots_do_not_count_toward_complete(self) -> None:
        set_id = self.client.post(f"{self.base}/sets", json={"name": "Partial"}).json()["id"]
        for st in ("idle", "done", "error"):
            r = self.client.post(
                f"{self.base}/sets/{set_id}/media/{st}",
                files={"file": (f"{st}.mp4", b"v", "video/mp4")},
            )
            self.assertEqual(r.status_code, 200)
        item = self.client.get(f"{self.base}/sets").json()["sets"][0]
        self.assertFalse(item["complete"])
        self.assertEqual(item["states"]["done"]["video"], "done.mp4")
        self.assertEqual(item["states"]["error"]["video"], "error.mp4")

    def test_upload_replaces_other_extension_same_state_kind(self) -> None:
        set_id = self.client.post(f"{self.base}/sets", json={"name": "ExtSwitch"}).json()["id"]
        r1 = self.client.post(
            f"{self.base}/sets/{set_id}/media/working",
            files={"file": ("clip.mp4", b"mp4data", "video/mp4")},
        )
        self.assertEqual(r1.status_code, 200)
        r2 = self.client.post(
            f"{self.base}/sets/{set_id}/media/working",
            files={"file": ("clip.webm", b"webmdata", "video/webm")},
        )
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["file"], "working.webm")

        set_dir = self.media_root / "sets" / set_id
        files = sorted(p.name for p in set_dir.iterdir() if p.is_file())
        self.assertEqual(files, ["working.webm"])

    def test_reject_disallowed_extension_and_oversize(self) -> None:
        set_id = self.client.post(f"{self.base}/sets", json={"name": "Sec"}).json()["id"]
        bad = self.client.post(
            f"{self.base}/sets/{set_id}/media/idle",
            files={"file": ("malware.exe", b"MZ", "application/octet-stream")},
        )
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.json(), {"detail": "bad file type"})

        with patch.object(plugin_api, "MAX_VIDEO_BYTES", 8):
            big = self.client.post(
                f"{self.base}/sets/{set_id}/media/idle",
                files={"file": ("big.mp4", b"0123456789", "video/mp4")},
            )
        self.assertEqual(big.status_code, 413)
        self.assertEqual(big.json(), {"detail": "file too large"})

    def test_reject_path_traversal_set_id_with_400(self) -> None:
        # Encoded slash traversal in path params and raw traversal in JSON body
        self.assertEqual(self.client.get(f"{self.base}/media/..%2F..%2Fetc/idle").status_code, 400)
        self.assertEqual(self.client.patch(f"{self.base}/sets/..%2F..%2Fetc", json={"name": "x"}).status_code, 400)
        self.assertEqual(self.client.delete(f"{self.base}/sets/..%2F..%2Fetc").status_code, 400)
        self.assertEqual(
            self.client.post(
                f"{self.base}/sets/..%2F..%2Fetc/media/idle",
                files={"file": ("a.mp4", b"1", "video/mp4")},
            ).status_code,
            400,
        )
        self.assertEqual(self.client.put(f"{self.base}/sets/active", json={"id": "../../etc/passwd"}).status_code, 400)
        self.assertEqual(self.client.get(f"{self.base}/media/set-a/badstate").status_code, 400)
        self.assertEqual(self.client.get(f"{self.base}/media/set-a/idle?kind=audio").status_code, 400)

    def test_rotate_validation_clamping_and_partial_update(self) -> None:
        bad = self.client.put(f"{self.base}/sets/rotate", json={"mode": "random"})
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.json(), {"detail": "bad mode"})

        ok1 = self.client.put(f"{self.base}/sets/rotate", json={"mode": "interval", "every_min": 99999})
        self.assertEqual(ok1.status_code, 200)
        self.assertEqual(ok1.json(), {"mode": "interval", "every_min": 10080})

        ok2 = self.client.put(f"{self.base}/sets/rotate", json={"every_min": 0})
        self.assertEqual(ok2.status_code, 200)
        self.assertEqual(ok2.json(), {"mode": "interval", "every_min": 1})

        ok3 = self.client.put(f"{self.base}/sets/rotate", json={"mode": "manual"})
        self.assertEqual(ok3.status_code, 200)
        self.assertEqual(ok3.json(), {"mode": "manual", "every_min": 1})

    def test_rotate_exclusion_pool(self) -> None:
        ids = [self.client.post(f"{self.base}/sets", json={"name": f"L{i}"}).json()["id"] for i in range(3)]
        self.client.put(f"{self.base}/sets/rotate", json={"mode": "interval", "every_min": 1})

        listed = self.client.get(f"{self.base}/sets").json()
        self.assertEqual(listed["pool"], 3)
        self.assertTrue(all(s["rotate"] for s in listed["sets"]))

        off = self.client.put(f"{self.base}/sets/{ids[0]}/rotate", json={"enabled": False})
        self.assertEqual(off.status_code, 200)
        self.assertEqual(off.json(), {"id": ids[0], "rotate": False, "pool": 2})

        # Fixed clock: bucket 600//60 = 10, pool = [ids[1], ids[2]] -> pool[0].
        with patch.object(plugin_api.time, "time", return_value=600.0):
            listed = self.client.get(f"{self.base}/sets").json()
            self.assertEqual(listed["active"], ids[1])
            self.assertEqual(listed["pool"], 2)
            excluded = next(s for s in listed["sets"] if s["id"] == ids[0])
            self.assertFalse(excluded["rotate"])

        # Excluding every look leaves the clock with nothing: fall back to the pick.
        for sid in ids[1:]:
            self.client.put(f"{self.base}/sets/{sid}/rotate", json={"enabled": False})
        self.client.put(f"{self.base}/sets/active", json={"id": ids[2]})
        listed = self.client.get(f"{self.base}/sets").json()
        self.assertEqual(listed["pool"], 0)
        self.assertEqual(listed["active"], ids[2])

        # Re-including puts it back in the pool.
        back = self.client.put(f"{self.base}/sets/{ids[1]}/rotate", json={"enabled": True})
        self.assertEqual(back.json()["pool"], 1)

        # Deleting a look drops it from the exclusion list.
        self.client.delete(f"{self.base}/sets/{ids[0]}")
        raw = json.loads((self.media_root / "index.json").read_text(encoding="utf-8"))
        self.assertNotIn(ids[0], raw["rotate_exclude"])

        self.assertEqual(
            self.client.put(f"{self.base}/sets/{ids[1]}/rotate", json={"enabled": "no"}).status_code, 400
        )
        self.assertEqual(
            self.client.put(f"{self.base}/sets/set-missing/rotate", json={"enabled": True}).status_code, 404
        )

    def test_unknown_set_returns_404_and_existing_routes_intact(self) -> None:
        self.assertEqual(self.client.patch(f"{self.base}/sets/set-missing", json={"name": "x"}).status_code, 404)
        self.assertEqual(self.client.delete(f"{self.base}/sets/set-missing").status_code, 404)
        self.assertEqual(self.client.put(f"{self.base}/sets/active", json={"id": "set-missing"}).status_code, 404)

        self.assertEqual(self.client.get(f"{self.base}/health").status_code, 200)
        self.assertEqual(self.client.get(f"{self.base}/config").status_code, 200)
        self.assertEqual(self.client.get(f"{self.base}/state").status_code, 200)


if __name__ == "__main__":
    unittest.main()
