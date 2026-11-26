import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from workflow.core.job_queue import JobQueue, LANE_PIPELINE  # noqa: E402
from workflow.core.publisher import PublishQueue  # noqa: E402
from workflow.core.storage_cleaner import (  # noqa: E402
    delete_clips,
    inspect_clip_footprint,
    is_safe_deletable_path,
    purge_orphan_temp,
)
from workflow.studio_server import create_app  # noqa: E402


class TestStep4CStorageCleaner(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        for sub in (
            "output/shorts",
            "output/tmp/tokens",
            "output/candidates",
            "remotion/public/job",
            "remotion/public/sfx",
        ):
            (self.root / sub).mkdir(parents=True, exist_ok=True)

        # Protected files that must NEVER be touched
        self.db_path = self.root / "output" / "tmp" / "jobs.sqlite3"
        self.yt_tok = self.root / "output" / "tmp" / "tokens" / "youtube.json"
        self.yt_tok.write_text('{"refresh_token":"keep-me"}', encoding="utf-8")
        self.radar_cache = self.root / "output" / "tmp" / "live_radar_cache.json"
        self.radar_cache.write_text('{"streams":[]}', encoding="utf-8")
        self.sfx_file = self.root / "remotion" / "public" / "sfx" / "whoosh.wav"
        self.sfx_file.write_bytes(b"RIFF" + b"0" * 64)

        # Shared raw VOD in output/tmp/<video_id>/
        self.shared_vod_dir = self.root / "output" / "tmp" / "vid12345678"
        self.shared_vod_dir.mkdir(parents=True, exist_ok=True)
        self.shared_vod_file = self.shared_vod_dir / "raw_vod.mp4"
        self.shared_vod_file.write_bytes(b"RAWVOD" * 1024)

    def tearDown(self):
        self._tmp.cleanup()

    def _create_clip_bundle(self, clip_id: str, include_mp4: bool = True, raw_path: Path | None = None):
        shorts = self.root / "output" / "shorts"
        if include_mp4:
            (shorts / f"{clip_id}.mp4").write_bytes(b"MP4" * 512)
        (shorts / f"{clip_id}_metadata.json").write_text('{"ok":true}', encoding="utf-8")
        (shorts / f"{clip_id}_sheet.jpg").write_bytes(b"JPG" * 128)

        clip_tmp = self.root / "output" / "tmp" / clip_id
        clip_tmp.mkdir(parents=True, exist_ok=True)
        (clip_tmp / "editor_frame.jpg").write_bytes(b"FRM" * 64)
        (clip_tmp / "source_clip.mp4").write_bytes(b"SLICE" * 256)

        rem_job = self.root / "remotion" / "public" / "job" / f"{clip_id}_source.mp4"
        rem_job.write_bytes(b"REM" * 128)

        manifest = {
            "status": "exported" if include_mp4 else "draft",
            "durationSec": 25.0,
            "videoSrc": f"job/{clip_id}_source.mp4",
            "sourceClipPath": str(clip_tmp / "source_clip.mp4"),
            "sourceFramePath": str(clip_tmp / "editor_frame.jpg"),
            "words": [{"text": "BHAI", "start": 0.1, "end": 0.4}],
        }
        if raw_path is not None:
            manifest["rawVideoPath"] = str(raw_path)
        (shorts / f"{clip_id}.manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    def test_a_complete_deletion_and_b_reference_counted_raw_vod(self):
        self._create_clip_bundle("clip_sib_1", include_mp4=True, raw_path=self.shared_vod_dir)
        self._create_clip_bundle("clip_sib_2", include_mp4=False, raw_path=self.shared_vod_dir)

        fp1 = inspect_clip_footprint("clip_sib_1", repo_root=str(self.root))
        self.assertTrue(fp1["shared_with_other_clips"])
        self.assertGreater(fp1["own_bytes"], 0)

        # Delete first sibling -> per-clip artifacts deleted, shared VOD MUST remain!
        res1 = delete_clips(["clip_sib_1"], delete_unreferenced_raw=True, repo_root=str(self.root))
        self.assertEqual(res1["deleted_clips"], ["clip_sib_1"])
        self.assertFalse((self.root / "output" / "shorts" / "clip_sib_1.mp4").exists())
        self.assertFalse((self.root / "output" / "shorts" / "clip_sib_1.manifest.json").exists())
        self.assertFalse((self.root / "output" / "shorts" / "clip_sib_1_metadata.json").exists())
        self.assertFalse((self.root / "output" / "shorts" / "clip_sib_1_sheet.jpg").exists())
        self.assertFalse((self.root / "output" / "tmp" / "clip_sib_1").exists())
        self.assertFalse((self.root / "remotion" / "public" / "job" / "clip_sib_1_source.mp4").exists())
        self.assertTrue(self.shared_vod_dir.exists())
        self.assertTrue(self.shared_vod_file.exists())

        # Now clip_sib_2 is last reference -> shared should now be False
        fp2 = inspect_clip_footprint("clip_sib_2", repo_root=str(self.root))
        self.assertFalse(fp2["shared_with_other_clips"])

        # Delete second sibling -> now raw VOD dir has 0 references and MUST be deleted!
        res2 = delete_clips(["clip_sib_2"], delete_unreferenced_raw=True, repo_root=str(self.root))
        self.assertEqual(res2["deleted_clips"], ["clip_sib_2"])
        self.assertFalse((self.root / "output" / "tmp" / "clip_sib_2").exists())
        self.assertFalse(self.shared_vod_dir.exists())

        # Protected files remain untouched
        self.assertTrue(self.yt_tok.exists())
        self.assertTrue(self.radar_cache.exists())
        self.assertTrue(self.sfx_file.exists())

    def test_c_active_job_protection(self):
        self._create_clip_bundle("clip_active_render", include_mp4=True)
        res = delete_clips(
            ["clip_active_render"],
            delete_unreferenced_raw=True,
            active_clip_ids={"clip_active_render"},
            repo_root=str(self.root),
        )
        self.assertEqual(res["deleted_clips"], [])
        self.assertEqual(res["skipped_active"], ["clip_active_render"])
        self.assertTrue((self.root / "output" / "shorts" / "clip_active_render.mp4").exists())
        self.assertTrue((self.root / "output" / "tmp" / "clip_active_render").exists())

    def test_d_path_traversal_and_protected_db_tokens_guard(self):
        outside_file = self.root / "secret_outside.txt"
        outside_file.write_text("do not delete", encoding="utf-8")

        self.assertFalse(is_safe_deletable_path(str(outside_file), repo_root=str(self.root)))
        self.assertFalse(
            is_safe_deletable_path(str(self.root / "output" / "shorts" / ".." / ".." / "secret_outside.txt"), repo_root=str(self.root))
        )
        self.assertFalse(is_safe_deletable_path(str(self.db_path), repo_root=str(self.root)))
        self.assertFalse(is_safe_deletable_path(str(self.yt_tok), repo_root=str(self.root)))
        self.assertFalse(is_safe_deletable_path(str(self.radar_cache), repo_root=str(self.root)))
        self.assertFalse(is_safe_deletable_path(str(self.sfx_file), repo_root=str(self.root)))

        # Real clip temp path IS safe
        safe_tmp = self.root / "output" / "tmp" / "abandoned_slice"
        safe_tmp.mkdir(parents=True, exist_ok=True)
        self.assertTrue(is_safe_deletable_path(str(safe_tmp), repo_root=str(self.root)))

    def test_e_api_bulk_delete_purge_orphans_and_cleanup_cli(self):
        self._create_clip_bundle("clip_api_1", include_mp4=True, raw_path=self.shared_vod_dir)

        # Create orphan temp + orphan remotion job file
        orphan_dir = self.root / "output" / "tmp" / "orphan_job_xyz"
        orphan_dir.mkdir(parents=True, exist_ok=True)
        (orphan_dir / "abandoned.mp4").write_bytes(b"ORPHAN" * 400)
        orphan_rem = self.root / "remotion" / "public" / "job" / "stale_orphan_source.mp4"
        orphan_rem.write_bytes(b"STALE" * 200)

        # Seed sqlite queues
        jq = JobQueue(db_path=str(self.db_path), start_worker=False, recover_stale=False, repo_root=str(self.root))
        jq.shutdown(wait=False)
        pq = PublishQueue(db_path=str(self.db_path), repo_root=str(self.root), start_scheduler=False)
        pq.enqueue(
            clip_id="clip_api_1",
            video_path=str(self.root / "output" / "shorts" / "clip_api_1.mp4"),
            platform="webhook",
            title="Should Cleanup",
            status="draft",
        )

        # Test CLI --list --dry-run
        proc_list = subprocess.run(
            [
                sys.executable,
                os.path.join(REPO_ROOT, "workflow", "cleanup.py"),
                "--repo-root",
                str(self.root),
                "--list",
                "--dry-run",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc_list.returncode, 0, msg=proc_list.stderr)
        self.assertIn("clip_api_1", proc_list.stdout)

        # Test CLI --all --orphans --dry-run
        proc = subprocess.run(
            [
                sys.executable,
                os.path.join(REPO_ROOT, "workflow", "cleanup.py"),
                "--repo-root",
                str(self.root),
                "--all",
                "--orphans",
                "--dry-run",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("clip_api_1", proc.stdout)
        self.assertIn("[DRY-RUN]", proc.stdout)
        # Dry-run must leave files intact
        self.assertTrue((self.root / "output" / "shorts" / "clip_api_1.mp4").exists())

        app = create_app(db_path=str(self.db_path), start_workers=False, repo_root=str(self.root))
        with TestClient(app) as client:
            r_clips = client.get("/api/clips")
            self.assertEqual(r_clips.status_code, 200)
            self.assertGreater(r_clips.json()["clips"][0]["disk_bytes"], 0)

            r_sum = client.get("/api/storage/summary")
            self.assertEqual(r_sum.status_code, 200)
            self.assertGreater(r_sum.json()["orphan_bytes"], 0)

            r_purge = client.post("/api/storage/purge-orphans")
            self.assertEqual(r_purge.status_code, 200)
            self.assertGreater(r_purge.json()["freed_bytes"], 0)
            self.assertFalse(orphan_dir.exists())
            self.assertFalse(orphan_rem.exists())
            # Linked clip_api_1 & protected DB/tokens must STILL exist
            self.assertTrue((self.root / "output" / "shorts" / "clip_api_1.mp4").exists())
            self.assertTrue(self.db_path.exists())
            self.assertTrue(self.yt_tok.exists())

            r_del = client.post(
                "/api/clips/bulk-delete",
                json={"clip_ids": ["clip_api_1"], "delete_unreferenced_raw": True},
            )
            self.assertEqual(r_del.status_code, 200)
            self.assertEqual(r_del.json()["deleted_clips"], ["clip_api_1"])
            self.assertFalse((self.root / "output" / "shorts" / "clip_api_1.mp4").exists())
            self.assertFalse(self.shared_vod_dir.exists())
            self.assertEqual(len(pq.list_jobs()), 0)
            self.assertTrue(self.db_path.exists())
            self.assertTrue(self.yt_tok.exists())


if __name__ == "__main__":
    unittest.main()
