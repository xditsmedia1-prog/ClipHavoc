"""
tests/test_step4a_draft_and_live.py

Clean-room verification suite for Step 4A + Zero-404 Hardening:
  1. --prepare-only draft manifest creation, --count propagation, and pacing/trim defaults.
  2. Zero-404 Clip Editor endpoints (/favicon.ico 204, missing clip 200 available:false,
     missing frame 200 placeholder PNG), plus existence flags (has_mp4, has_sheet,
     has_source_frame, has_transcript).
  3. PATCH /api/clips/{id}/draft atomic save without triggering Remotion,
     LANE_REEXPORT coalescing of rapid reexport requests into 1 queued job, and
     draft -> exported status transition.
  4. live_radar multi-game filtering, 15-minute TTL cache quota protection, and
     persistent profiles/watchlist.json updates.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from workflow.core.job_queue import LANE_REEXPORT, JobQueue, build_run_mode_command
from workflow.core.live_radar import fetch_live_streams, load_watchlist, update_watchlist
from workflow.media_utils import FFMPEG_BIN
from workflow.modes.stream_clip import run_stream_clip
from workflow.studio_server import _execute_reexport_job, create_app


def _make_iso_repo(td: str) -> str:
    for sub in (
        "profiles",
        "presets",
        "assets/voices",
        "output/shorts",
        "output/tmp",
        "output/candidates",
        "remotion/public/job",
        "studio/dist",
    ):
        os.makedirs(os.path.join(td, sub), exist_ok=True)
    src_creators = os.path.join(REPO_ROOT, "profiles", "creators.json")
    if os.path.isfile(src_creators):
        shutil.copy2(src_creators, os.path.join(td, "profiles", "creators.json"))
    src_presets = os.path.join(REPO_ROOT, "presets")
    for fn in os.listdir(src_presets):
        if fn.endswith(".json"):
            shutil.copy2(os.path.join(src_presets, fn), os.path.join(td, "presets", fn))
    return td


class TestStep4ADraftAndLive(unittest.TestCase):
    def test_1_prepare_only_draft_and_clip_count_command(self):
        cmd_draft, _, _ = build_run_mode_command(
            {
                "mode": "stream_clip",
                "input_source": "sample.mp4",
                "prepare_only": True,
                "clip_count": 5,
            },
            repo_root=REPO_ROOT,
            default_job_id="abc123",
        )
        self.assertIn("--prepare-only", cmd_draft)
        self.assertIn("--count", cmd_draft)
        self.assertEqual(cmd_draft[cmd_draft.index("--count") + 1], "5")
        self.assertNotIn("--render", cmd_draft)

        # Synthetic short video -> run_stream_clip(..., prepare_only=True) produces draft manifest with zero MP4
        with tempfile.TemporaryDirectory() as td:
            in_mp4 = os.path.join(td, "test_vod.mp4")
            out_dir = os.path.join(td, "shorts")
            subprocess.run(
                [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc=duration=6:size=640x360:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac",
                    in_mp4,
                ],
                check=True,
                capture_output=True,
            )

            mock_words = [
                {"word": "bhai", "start": 0.3, "end": 0.7, "style": "normal"},
                {"word": "police", "start": 0.7, "end": 1.2, "style": "scream"},
                {"word": "aa", "start": 1.2, "end": 1.5, "style": "normal"},
                {"word": "gayi!", "start": 1.5, "end": 2.0, "style": "scream"},
            ]
            with patch("workflow.modes.stream_clip.transcribe_with_cache", return_value=mock_words):
                res = run_stream_clip(
                    url_or_path=in_mp4,
                    output_dir=out_dir,
                    preset="split_50_50",
                    prepare_only=True,
                    render=True,  # prepare_only must override render and skip Remotion
                    count=1,
                    output_name="draft_test_clip",
                    no_ai=True,
                    window_sec=6.0,
                    repo_root=td,
                )

            self.assertEqual(res["status"], "draft")
            self.assertIsNone(res["rendered_mp4"])
            self.assertTrue(os.path.isfile(res["manifest_path"]))
            self.assertFalse(os.path.isfile(os.path.join(out_dir, "draft_test_clip.mp4")))
            with open(res["manifest_path"], "r", encoding="utf-8") as mf:
                m_data = json.load(mf)
            self.assertEqual(m_data["status"], "draft")
            self.assertEqual(m_data["pacingMode"], "normal")
            self.assertEqual(m_data["playbackSpeed"], 1.0)
            self.assertGreater(m_data["trimEndSec"], m_data["trimStartSec"])

    def test_2_zero_404_draft_patch_and_reexport_coalescing(self):
        with tempfile.TemporaryDirectory() as td:
            iso = _make_iso_repo(td)
            draft_id = "my_draft_clip"
            manifest_path = os.path.join(iso, "output", "shorts", f"{draft_id}.manifest.json")
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "status": "draft",
                        "videoSrc": f"job/{draft_id}_source.mp4",
                        "durationSec": 24.0,
                        "fps": 60,
                        "layoutPreset": "split_50_50",
                        "faceSizePercent": 50,
                        "trimStartSec": 0.0,
                        "trimEndSec": 24.0,
                        "pacingMode": "normal",
                        "playbackSpeed": 1.0,
                        "words": [{"text": "BHAI", "start": 0.4, "end": 0.9, "style": "scream"}],
                    },
                    f,
                )

            # Worker disabled so queued jobs remain inspectable for coalescing check
            app = create_app(
                db_path=os.path.join(iso, "output", "tmp", "jobs.sqlite3"),
                start_workers=False,
                repo_root=iso,
            )
            with TestClient(app) as client:
                # 1. /favicon.ico returns 204
                self.assertEqual(client.get("/favicon.ico").status_code, 204)

                # 2. Missing clip ID returns 200 OK available=False (zero 404 logs)
                r_missing = client.get("/api/clips/does_not_exist_clip")
                self.assertEqual(r_missing.status_code, 200)
                self.assertFalse(r_missing.json()["available"])

                # 3. Missing source frame NEVER returns 404 -> returns 200 placeholder PNG
                r_frame = client.get(f"/api/clips/{draft_id}/frame")
                self.assertEqual(r_frame.status_code, 200)
                self.assertEqual(r_frame.headers.get("content-type"), "image/png")
                self.assertEqual(r_frame.headers.get("x-cliphavoc-placeholder"), "true")

                # 4. GET /api/clips exposes explicit flags cleanly
                r_clips = client.get("/api/clips")
                c_item = r_clips.json()["clips"][0]
                self.assertEqual(c_item["status"], "draft")
                self.assertFalse(c_item["has_mp4"])
                self.assertFalse(c_item["has_sheet"])
                self.assertTrue(c_item["has_transcript"])

                # 5. PATCH /api/clips/{id}/draft persists layout/pacing/trim/speed cleanly without queuing Remotion
                r_patch = client.patch(
                    f"/api/clips/{draft_id}/draft",
                    json={
                        "faceSizePercent": 36,
                        "trimStartSec": 1.5,
                        "trimEndSec": 19.5,
                        "pacingMode": "tight",
                        "playbackSpeed": 1.15,
                    },
                )
                self.assertEqual(r_patch.status_code, 200)
                patched = r_patch.json()["manifest"]
                self.assertEqual(patched["faceSizePercent"], 36)
                self.assertEqual(patched["trimStartSec"], 1.5)
                self.assertEqual(patched["trimEndSec"], 19.5)
                self.assertEqual(patched["pacingMode"], "tight")
                self.assertEqual(patched["playbackSpeed"], 1.15)
                self.assertEqual(len(client.get("/api/jobs").json()["jobs"]), 0)

                # 6. Rapid re-export requests coalesce into ONE queued job with latest settings
                r_ex1 = client.post(
                    f"/api/clips/{draft_id}/reexport",
                    json={"faceSizePercent": 40, "playbackSpeed": 1.1},
                )
                self.assertEqual(r_ex1.status_code, 200)
                self.assertFalse(r_ex1.json()["coalesced"])

                r_ex2 = client.post(
                    f"/api/clips/{draft_id}/reexport",
                    json={"faceSizePercent": 48, "playbackSpeed": 1.25},
                )
                self.assertEqual(r_ex2.status_code, 200)
                self.assertTrue(r_ex2.json()["coalesced"])
                self.assertEqual(r_ex1.json()["job_id"], r_ex2.json()["job_id"])

                jobs = client.get("/api/jobs").json()["jobs"]
                reexport_jobs = [j for j in jobs if j["lane"] == LANE_REEXPORT]
                self.assertEqual(len(reexport_jobs), 1)
                self.assertEqual(reexport_jobs[0]["payload"]["faceSizePercent"], 48)
                self.assertEqual(reexport_jobs[0]["payload"]["playbackSpeed"], 1.25)

    def test_3_draft_to_export_status_transition(self):
        with tempfile.TemporaryDirectory() as td:
            iso = _make_iso_repo(td)
            cid = "draft_to_export"
            raw_clip = os.path.join(iso, "output", "tmp", cid, "source_clip.mp4")
            os.makedirs(os.path.dirname(raw_clip), exist_ok=True)
            subprocess.run(
                [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc=duration=3:size=640x360:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac",
                    raw_clip,
                ],
                check=True,
                capture_output=True,
            )
            manifest_path = os.path.join(iso, "output", "shorts", f"{cid}.manifest.json")
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "status": "draft",
                        "sourceClipPath": raw_clip,
                        "videoSrc": f"job/{cid}_source.mp4",
                        "durationSec": 3.0,
                        "fps": 60,
                        "layoutPreset": "full_game",
                        "trimStartSec": 0.0,
                        "trimEndSec": 3.0,
                        "pacingMode": "raw",
                        "playbackSpeed": 1.0,
                        "words": [{"text": "GO", "start": 0.2, "end": 0.8, "style": "normal"}],
                    },
                    f,
                )

            def fake_remotion(_props, out_mp4, **_kw):
                shutil.copy2(raw_clip, out_mp4)
                return out_mp4

            def fake_master(_in, out_mp4, target_lufs=-14.0):
                shutil.copy2(raw_clip, out_mp4)
                return out_mp4

            with patch("workflow.studio_server.render_with_remotion", side_effect=fake_remotion), patch(
                "workflow.studio_server.master_and_remux", side_effect=fake_master
            ), patch(
                "workflow.studio_server.measure_audio_qa",
                return_value={"status": "PASS", "integrated_lufs": -14.0, "true_peak_dbtp": -1.5, "qa_line": "OK"},
            ), patch("workflow.studio_server.sync_assets_to_remotion"):
                res = _execute_reexport_job(
                    {"id": "job_re1", "payload": {"clip_id": cid, "pacingMode": "raw"}},
                    progress_cb=lambda **_kw: None,
                    is_cancelled_cb=lambda: False,
                    repo_root=iso,
                )

            self.assertEqual(res["status"], "exported")
            with open(manifest_path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            self.assertEqual(saved["status"], "exported")
            self.assertTrue(os.path.isfile(os.path.join(iso, "output", "shorts", f"{cid}.mp4")))

    def test_4_live_radar_multigame_and_15min_ttl_cache(self):
        with tempfile.TemporaryDirectory() as td:
            wl_path = os.path.join(td, "watchlist.json")
            cache_path = os.path.join(td, "live_cache.json")
            creators_path = os.path.join(REPO_ROOT, "profiles", "creators.json")

            wl = load_watchlist(path=wl_path, creators_path=creators_path)
            self.assertIn("Valorant", wl["games"])
            self.assertIn("BGMI", wl["games"])

            wl2 = update_watchlist("add_game", value="Fortnite", path=wl_path)
            self.assertIn("Fortnite", wl2["games"])
            wl3 = update_watchlist("add_channel", handle="@TestGamer", game="BGMI", path=wl_path)
            self.assertTrue(any(c["handle"] == "@TestGamer" for c in wl3["channels"]))

            call_count = [0]

            def fake_ytdlp_search(query, tag):
                call_count[0] += 1
                return [
                    {
                        "video_id": "val_001",
                        "title": "Radiant Valorant Clutch Live",
                        "channel": "ProVal",
                        "game_tag": "Valorant",
                        "viewers": 4200,
                        "thumbnail": "https://i.ytimg.com/vi/val_001/hqdefault.jpg",
                        "url": "https://www.youtube.com/watch?v=val_001",
                        "started_at": "",
                        "is_live": True,
                    },
                    {
                        "video_id": "bgmi_001",
                        "title": "BGMI Custom Room Live",
                        "channel": "BGMIGamer",
                        "game_tag": "BGMI",
                        "viewers": 1800,
                        "thumbnail": "https://i.ytimg.com/vi/bgmi_001/hqdefault.jpg",
                        "url": "https://www.youtube.com/watch?v=bgmi_001",
                        "started_at": "",
                        "is_live": True,
                    },
                ]

            with patch.dict(os.environ, {"YOUTUBE_API_KEY": ""}):
                first = fetch_live_streams(
                    game="Valorant",
                    force=False,
                    ttl_sec=900.0,
                    cache_path=cache_path,
                    watchlist_path=wl_path,
                    ytdlp_search_fn=fake_ytdlp_search,
                    channel_probe_fn=lambda _ch: None,
                )
                self.assertFalse(first["cache_hit"])
                self.assertEqual(call_count[0], 1)
                self.assertEqual(len(first["streams"]), 1)
                self.assertEqual(first["streams"][0]["game_tag"], "Valorant")

                # Second auto-poll within 15 min MUST serve from cache (quota protection)
                second = fetch_live_streams(
                    game="Valorant",
                    force=False,
                    ttl_sec=900.0,
                    cache_path=cache_path,
                    watchlist_path=wl_path,
                    ytdlp_search_fn=fake_ytdlp_search,
                    channel_probe_fn=lambda _ch: None,
                )
                self.assertTrue(second["cache_hit"])
                self.assertEqual(call_count[0], 1)

                # Explicit force=True bypasses cache
                third = fetch_live_streams(
                    game="Valorant",
                    force=True,
                    ttl_sec=900.0,
                    cache_path=cache_path,
                    watchlist_path=wl_path,
                    ytdlp_search_fn=fake_ytdlp_search,
                    channel_probe_fn=lambda _ch: None,
                )
                self.assertFalse(third["cache_hit"])
                self.assertEqual(call_count[0], 2)


if __name__ == "__main__":
    unittest.main()
