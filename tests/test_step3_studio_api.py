"""
tests/test_step3_studio_api.py

Clean-room verification suite for Step 3 (Unstick & Rebuild Studio):
  1. GET /api/health returns 200 OK with ffmpeg, h264_nvenc, remotion_node, qwen3_tts, llm, and disk keys.
  2. SQLite JobQueue atomic BEGIN IMMEDIATE claim (max 1 heavy pipeline worker),
     independent reexport lane during active/stalled download, instant queued cancel
     + live subprocess tree cancel, and startup `running` -> `interrupted` recovery + Retry.
  3. POST /api/glossary/add & GET /api/glossary persistence without polluting repo files.
  4. POST /api/creators/{name}/layout persistence (facecam_crop, gameplay_crop, faceSizePercent).
  5. POST /api/clips/{id}/reexport & GET /api/settings (masked .env keys) & SSE /api/jobs/{id}/events.
"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from workflow.core.job_queue import (
    LANE_PIPELINE,
    LANE_REEXPORT,
    JobQueue,
    detect_stage_from_line,
)
from workflow.studio_server import create_app


def _make_isolated_repo(tmp_dir: str) -> str:
    """Create a lightweight isolated repo directory so tests never mutate real repo state."""
    for sub in ("profiles", "presets", "assets/voices", "output/shorts", "output/tmp", "output/candidates", "remotion/public/job", "studio/dist"):
        os.makedirs(os.path.join(tmp_dir, sub), exist_ok=True)

    src_creators = os.path.join(REPO_ROOT, "profiles", "creators.json")
    if os.path.isfile(src_creators):
        shutil.copy2(src_creators, os.path.join(tmp_dir, "profiles", "creators.json"))

    src_presets = os.path.join(REPO_ROOT, "presets")
    if os.path.isdir(src_presets):
        for fn in os.listdir(src_presets):
            if fn.endswith(".json"):
                shutil.copy2(os.path.join(src_presets, fn), os.path.join(tmp_dir, "presets", fn))

    with open(os.path.join(tmp_dir, ".env"), "w", encoding="utf-8") as f:
        f.write("GEMINI_API_KEY=AIzaSyTestSecretKey123456\n")

    with open(os.path.join(tmp_dir, "studio", "dist", "index.html"), "w", encoding="utf-8") as f:
        f.write("<!doctype html><html><body>ClipHavoc Studio Test</body></html>")

    return tmp_dir


class TestStep3JobQueueAndAPI(unittest.TestCase):
    def test_1_atomic_claim_max_one_heavy_worker_and_independent_lane(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = os.path.join(td, "jobs.sqlite3")
            q = JobQueue(db_path=db_path, start_worker=False, recover_stale=False, repo_root=td)
            try:
                j1 = q.enqueue("create", {"mode": "stream_clip", "input_source": "vidA.mp4"})
                j2 = q.enqueue("create", {"mode": "stream_clip", "input_source": "vidB.mp4"})
                j_re = q.enqueue("reexport", {"clip_id": "clip1"}, lane=LANE_REEXPORT)

                claimed1 = q.claim_next_job(LANE_PIPELINE)
                self.assertIsNotNone(claimed1)
                self.assertEqual(claimed1["id"], j1["id"])
                self.assertEqual(claimed1["status"], "running")

                # Strictly 1 heavy pipeline worker at a time -> second claim must return None!
                self.assertIsNone(q.claim_next_job(LANE_PIPELINE))

                # Independent reexport lane is NEVER blocked by an active/stalled pipeline job!
                claimed_re = q.claim_next_job(LANE_REEXPORT)
                self.assertIsNotNone(claimed_re)
                self.assertEqual(claimed_re["id"], j_re["id"])
                self.assertEqual(claimed_re["status"], "running")

                # Complete j1 -> j2 becomes claimable atomically
                q.complete_job(j1["id"], result={"clip_id": "clipA"})
                claimed2 = q.claim_next_job(LANE_PIPELINE)
                self.assertIsNotNone(claimed2)
                self.assertEqual(claimed2["id"], j2["id"])
            finally:
                q.shutdown(wait=False)

    def test_2_interrupted_startup_recovery_and_cancel_and_stage_parser(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = os.path.join(td, "jobs.sqlite3")
            q1 = JobQueue(db_path=db_path, start_worker=False, recover_stale=False, repo_root=td)
            stale = q1.enqueue("create", {"mode": "stream_clip", "input_source": "stale.mp4"})
            queued_to_cancel = q1.enqueue("create", {"mode": "stream_clip", "input_source": "q.mp4"})
            q1.claim_next_job(LANE_PIPELINE)  # stale is now 'running'
            q1.shutdown(wait=False)

            # Simulate server restart with recover_stale=True -> stale running job becomes interrupted
            q2 = JobQueue(db_path=db_path, start_worker=False, recover_stale=True, repo_root=td)
            try:
                rec = q2.get_job(stale["id"])
                self.assertIsNotNone(rec)
                self.assertEqual(rec["status"], "interrupted")

                # Retry moves interrupted job cleanly back to queued
                retried = q2.retry_job(stale["id"])
                self.assertEqual(retried["status"], "queued")

                # Cancelling a queued job transitions it immediately
                cancelled = q2.cancel_job(queued_to_cancel["id"])
                self.assertEqual(cancelled["status"], "cancelled")

                # Verify active subprocess cancel terminates without hanging
                j_live = q2.enqueue("create", {"mode": "stream_clip", "input_source": "sleep.mp4"})
                q2.claim_next_job(LANE_PIPELINE)
                proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
                q2.update_job_progress(j_live["id"], stage="Ingesting", progress=0.1, pid=proc.pid)
                with q2._proc_lock:
                    q2._active_procs[j_live["id"]] = proc
                t0 = time.monotonic()
                c_res = q2.cancel_job(j_live["id"])
                elapsed = time.monotonic() - t0
                self.assertEqual(c_res["status"], "cancelled")
                self.assertLess(elapsed, 2.0)
                proc.wait(timeout=5.0)
            finally:
                q2.shutdown(wait=False)

            # Verify canonical stage parsing
            st, pr, fr, tf, _ = detect_stage_from_line("Rendered 450/900, time remaining: 10s", "Ingesting", 0.1)
            self.assertEqual(st, "Remotion")
            self.assertEqual(fr, 450)
            self.assertEqual(tf, 900)
            self.assertGreater(pr, 0.72)
            self.assertEqual(detect_stage_from_line("[hinglish_captions] Running whisper", "DSP", 0.2)[0], "Hinglish")
            self.assertEqual(detect_stage_from_line("[qwen_worker] Synthesizing beat", "Hinglish", 0.4)[0], "TTS")

    def test_3_studio_endpoints_health_creators_glossary_reexport_settings(self):
        with tempfile.TemporaryDirectory() as td:
            iso_repo = _make_isolated_repo(td)
            glossary_tmp = os.path.join(iso_repo, "profiles", "glossary.json")

            # Seed one sample manifest in isolated output/shorts
            clip_id = "test_clip_1"
            manifest_path = os.path.join(iso_repo, "output", "shorts", f"{clip_id}.manifest.json")
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "videoSrc": f"job/{clip_id}_source.mp4",
                        "durationSec": 25.0,
                        "fps": 60,
                        "layoutPreset": "split_50_50",
                        "faceSizePercent": 50,
                        "words": [
                            {"text": "ENAPISI", "start": 0.2, "end": 0.6, "style": "normal"},
                            {"text": "BHAI", "start": 0.6, "end": 1.0, "style": "scream"},
                        ],
                    },
                    f,
                )

            def fake_reexport(job, progress_cb, _is_cancelled_cb):
                progress_cb(stage="Remotion", progress=0.5, log_line="[reexport] mocked render")
                return {"clip_id": job["payload"]["clip_id"], "mocked": True}

            with patch("workflow.core.hinglish_captions.DEFAULT_GLOSSARY_PATH", glossary_tmp), patch(
                "workflow.studio_server.DEFAULT_GLOSSARY_PATH", glossary_tmp
            ):
                app = create_app(
                    db_path=os.path.join(iso_repo, "output", "tmp", "jobs.sqlite3"),
                    start_workers=True,
                    repo_root=iso_repo,
                    reexport_handler=fake_reexport,
                )
                with TestClient(app) as client:
                    # 1. /api/health
                    r_health = client.get("/api/health")
                    self.assertEqual(r_health.status_code, 200)
                    h = r_health.json()
                    for k in ("ffmpeg", "h264_nvenc", "remotion_node", "qwen3_tts", "llm", "disk", "workspace_drive", "workspace_free_gb", "cache_drive"):
                        self.assertIn(k, h)
                    self.assertIn(h["workspace_drive"], h["disk"])

                    # 2. /api/glossary/add
                    r_gl = client.post("/api/glossary/add", json={"wrong": "enapisi", "right": "NPC"})
                    self.assertEqual(r_gl.status_code, 200)
                    self.assertEqual(r_gl.json()["glossary"]["enapisi"], "NPC")
                    r_gl_get = client.get("/api/glossary")
                    self.assertEqual(r_gl_get.json()["glossary"]["enapisi"], "NPC")

                    # 3. /api/creators/{name}/layout
                    r_lay = client.post(
                        "/api/creators/Mythpat/layout",
                        json={
                            "facecam_crop": {"xPct": 0.75, "yPct": 0.01, "wPct": 0.24, "hPct": 0.29},
                            "gameplay_crop": {"xPct": 0.1, "yPct": 0.0, "wPct": 0.58, "hPct": 1.0},
                            "faceSizePercent": 42,
                        },
                    )
                    self.assertEqual(r_lay.status_code, 200)
                    prof = r_lay.json()["profile"]
                    self.assertEqual(prof["faceSizePercent"], 42)
                    self.assertAlmostEqual(prof["facecam_crop"]["xPct"], 0.75)

                    with open(os.path.join(iso_repo, "profiles", "creators.json"), "r", encoding="utf-8") as cf:
                        saved_creators = json.load(cf)["creators"]
                    self.assertEqual(saved_creators["Mythpat"]["faceSizePercent"], 42)

                    # 4. /api/clips & /api/clips/{id}/reexport
                    r_clips = client.get("/api/clips")
                    self.assertEqual(r_clips.status_code, 200)
                    self.assertEqual(len(r_clips.json()["clips"]), 1)

                    r_reex = client.post(
                        f"/api/clips/{clip_id}/reexport",
                        json={
                            "faceSizePercent": 35,
                            "layoutPreset": "split_30_70",
                            "captionStyle": "gaming_hype",
                            "words": [
                                {"text": "enapisi", "start": 0.2, "end": 0.6, "style": "normal"},
                                {"text": "BHAI", "start": 0.6, "end": 1.0, "style": "scream"},
                            ],
                            "applyGlossary": True,
                        },
                    )
                    self.assertEqual(r_reex.status_code, 200)
                    reex_data = r_reex.json()
                    self.assertEqual(reex_data["manifest"]["faceSizePercent"], 35)
                    # Glossary applied cleanly without changing timestamps
                    self.assertEqual(reex_data["manifest"]["words"][0]["text"], "NPC")
                    self.assertEqual(reex_data["manifest"]["words"][0]["start"], 0.2)

                    # Wait briefly for fake reexport worker completion & verify SSE /events endpoint
                    time.sleep(0.4)
                    with client.stream("GET", f"/api/jobs/{reex_data['job_id']}/events") as sse:
                        self.assertEqual(sse.status_code, 200)
                        first_chunk = next(sse.iter_lines())
                        self.assertIn("data:", first_chunk)

                    # 5. /api/settings (masks GEMINI_API_KEY and preserves it when masked value sent)
                    r_set = client.get("/api/settings")
                    self.assertEqual(r_set.status_code, 200)
                    masked = r_set.json()["env"]["GEMINI_API_KEY"]["masked"]
                    self.assertTrue(masked.startswith("AIza"))
                    self.assertNotIn("123456", masked)

                    r_set_post = client.post(
                        "/api/settings",
                        json={
                            "default_cookie_browser": "chrome",
                            "GEMINI_API_KEY": masked,
                        },
                    )
                    self.assertEqual(r_set_post.status_code, 200)
                    self.assertEqual(r_set_post.json()["settings"]["default_cookie_browser"], "chrome")

                    # Built SPA serving
                    r_spa = client.get("/")
                    self.assertEqual(r_spa.status_code, 200)
                    self.assertIn("ClipHavoc Studio Test", r_spa.text)


if __name__ == "__main__":
    unittest.main()
