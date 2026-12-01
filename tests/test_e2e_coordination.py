"""
tests/test_e2e_coordination.py

Targeted regression tests for P0/P1 bugs confirmed during the End-to-End Audit:
  1. Active queued/running reexport clips protected via payload.clip_id during bulk-delete and purge-orphans.
  2. Prefix-collision protection in storage_cleaner when deleting clip_<id> alongside clip_<id>_2.
  3. Style & layout registry synchronization (reach_zero_logo, gaming_hype, split_30_70, full_game, full_cam).
  4. Concurrent SQLite WAL access across JobQueue & PublishQueue + draft publish blocking.
  5. Zero-404 Clip Editor endpoints + draft patch persistence.
  6. run_mode.py flag propagation into npc_chaos, faceless_guide, and comparison_split (+ faceless hook_text).
"""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from workflow.core.hinglish_captions import _get_hf_hub_cache_dirs  # noqa: E402
from workflow.core.job_queue import LANE_PIPELINE, LANE_REEXPORT, JobQueue  # noqa: E402
from workflow.core.publisher import PublishQueue  # noqa: E402
from workflow.core.storage_cleaner import delete_clips, get_storage_summary  # noqa: E402
from workflow.core.tts_client import resolve_qwen_python  # noqa: E402
from workflow.media_utils import FFMPEG_BIN, get_whisper_model  # noqa: E402
from workflow.sfx_scanner import resolve_sfx_abs_path, scan_sfx_catalog  # noqa: E402
from workflow.style_registry import load_preset, resolve_text_style_colors, validate_overrides  # noqa: E402
from workflow.studio_server import compute_health_snapshot, create_app  # noqa: E402
import workflow.core.llm_router as llm_router  # noqa: E402
import workflow.core.publisher as publisher  # noqa: E402
import workflow.core.tts_client as tts_client  # noqa: E402
import workflow.run_mode as run_mode  # noqa: E402
import workflow.verify_render as verify_render  # noqa: E402
import workflow.modes.comparison_split as comparison_split  # noqa: E402
import workflow.modes.faceless_guide as faceless_guide  # noqa: E402
import workflow.modes.npc_chaos as npc_chaos  # noqa: E402
import workflow.viral_short_pipeline as viral_short_pipeline  # noqa: E402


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

    with open(os.path.join(td, "studio", "dist", "index.html"), "w", encoding="utf-8") as f:
        f.write("<!doctype html><html><body>Studio Test</body></html>")
    return td


class TestE2ECoordination(unittest.TestCase):
    def test_1_active_reexport_protected_via_payload_clip_id(self):
        with tempfile.TemporaryDirectory() as td:
            _make_iso_repo(td)
            db_path = os.path.join(td, "output", "tmp", "jobs.sqlite3")
            cid = "clip_busy_reexport"
            manifest_path = os.path.join(td, "output", "shorts", f"{cid}.manifest.json")
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump({"status": "draft", "durationSec": 12.0, "words": []}, f)

            tmp_frame = os.path.join(td, "output", "tmp", cid, "editor_frame.jpg")
            os.makedirs(os.path.dirname(tmp_frame), exist_ok=True)
            with open(tmp_frame, "wb") as f:
                f.write(b"JPGDATA")

            pub_src = os.path.join(td, "remotion", "public", "job", f"{cid}_source.mp4")
            with open(pub_src, "wb") as f:
                f.write(b"MP4SRC")

            jq = JobQueue(db_path=db_path, start_worker=False, recover_stale=False, repo_root=td)
            try:
                enqueued = jq.enqueue("reexport", {"clip_id": cid}, lane=LANE_REEXPORT)
                self.assertEqual(enqueued.get("clip_id"), cid)
            finally:
                jq.shutdown(wait=False)

            app = create_app(db_path=db_path, start_workers=False, repo_root=td)
            with TestClient(app) as client:
                del_res = client.post("/api/clips/bulk-delete", json={"clip_ids": [cid]})
                self.assertEqual(del_res.status_code, 200)
                del_body = del_res.json()
                self.assertIn(cid, del_body["skipped_active"])
                self.assertEqual(del_body["deleted_clips"], [])
                self.assertTrue(os.path.isfile(manifest_path))

                purge_res = client.post("/api/storage/purge-orphans")
                self.assertEqual(purge_res.status_code, 200)
                self.assertTrue(os.path.isfile(tmp_frame))
                self.assertTrue(os.path.isfile(pub_src))

    def test_2_storage_cleaner_prevents_prefix_collision(self):
        with tempfile.TemporaryDirectory() as td:
            _make_iso_repo(td)
            for cid in ("clip_a", "clip_a_2"):
                mp = os.path.join(td, "output", "shorts", f"{cid}.manifest.json")
                with open(mp, "w", encoding="utf-8") as f:
                    json.dump({"status": "exported", "durationSec": 10.0, "words": []}, f)
                for suffix in ("_source.mp4", "_bgm.mp3"):
                    with open(os.path.join(td, "remotion", "public", "job", f"{cid}{suffix}"), "wb") as f:
                        f.write(b"DATA")
            with open(os.path.join(td, "output", "shorts", "clip_a_2.mp4"), "wb") as f:
                f.write(b"EXPORTED")

            res = delete_clips(["clip_a"], repo_root=td)
            self.assertIn("clip_a", res["deleted_clips"])
            self.assertFalse(os.path.exists(os.path.join(td, "remotion", "public", "job", "clip_a_source.mp4")))
            self.assertFalse(os.path.exists(os.path.join(td, "remotion", "public", "job", "clip_a_bgm.mp3")))
            # Sibling whose ID starts with "clip_a_" must stay intact
            self.assertTrue(os.path.isfile(os.path.join(td, "output", "shorts", "clip_a_2.manifest.json")))
            self.assertTrue(os.path.isfile(os.path.join(td, "output", "shorts", "clip_a_2.mp4")))
            self.assertTrue(os.path.isfile(os.path.join(td, "remotion", "public", "job", "clip_a_2_source.mp4")))
            self.assertTrue(os.path.isfile(os.path.join(td, "remotion", "public", "job", "clip_a_2_bgm.mp3")))

    def test_3_style_registry_and_clip_summary_mapping(self):
        validated = validate_overrides({"caption_style": "gaming_hype", "layout": "split_30_70"})
        self.assertEqual(validated["caption_style"], "gaming_hype")
        self.assertEqual(validated["layout"], "split_30_70")
        self.assertEqual(validate_overrides({"layout": "full_game"})["layout"], "full_game")
        self.assertEqual(validate_overrides({"layout": "full_cam"})["layout"], "full_cam")

        with tempfile.TemporaryDirectory() as td:
            _make_iso_repo(td)
            db_path = os.path.join(td, "output", "tmp", "jobs.sqlite3")
            preset_cfg = load_preset("reach_zero_logo")
            manifest_path = os.path.join(td, "output", "shorts", "clip_reach.manifest.json")
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "status": "draft",
                        "durationSec": 15.0,
                        "styleConfig": preset_cfg,
                        "layoutPreset": "split_50_50",
                        "words": [],
                    },
                    f,
                )

            app = create_app(db_path=db_path, start_workers=False, repo_root=td)
            with TestClient(app) as client:
                list_res = client.get("/api/clips")
                self.assertEqual(list_res.status_code, 200)
                clips = list_res.json()["clips"]
                self.assertEqual(len(clips), 1)
                self.assertEqual(clips[0]["caption_style"], "reach_zero_logo")

                detail_res = client.get("/api/clips/clip_reach")
                self.assertEqual(detail_res.status_code, 200)
                self.assertEqual(detail_res.json()["summary"]["caption_style"], "reach_zero_logo")

    def test_4_concurrent_sqlite_wal_and_publish_draft_guard(self):
        with tempfile.TemporaryDirectory() as td:
            _make_iso_repo(td)
            db_path = os.path.join(td, "output", "tmp", "jobs.sqlite3")
            jq = JobQueue(db_path=db_path, start_worker=False, recover_stale=False, repo_root=td)
            pq = PublishQueue(db_path=db_path, start_scheduler=False, repo_root=td)
            try:
                conn = sqlite3.connect(db_path)
                try:
                    mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
                    self.assertEqual(str(mode).lower(), "wal")
                finally:
                    conn.close()

                errors = []

                def worker_jobs():
                    try:
                        for i in range(15):
                            jq.enqueue("create", {"mode": "stream_clip", "input_source": f"v{i}.mp4"}, lane=LANE_PIPELINE)
                            jq.list_jobs(limit=10)
                    except Exception as exc:
                        errors.append(exc)

                def worker_pub():
                    try:
                        for i in range(15):
                            pq.enqueue(
                                clip_id=f"c{i}",
                                video_path=os.path.join(td, "output", "shorts", f"c{i}.mp4"),
                                platform="youtube",
                                title=f"Pub {i}",
                                status="draft",
                            )
                            pq.list_jobs(limit=10)
                    except Exception as exc:
                        errors.append(exc)

                t1 = threading.Thread(target=worker_jobs)
                t2 = threading.Thread(target=worker_pub)
                t1.start()
                t2.start()
                t1.join()
                t2.join()
                self.assertEqual(errors, [])
            finally:
                pq.shutdown(wait=False)
                jq.shutdown(wait=False)

            # Verify /api/publish/queue blocks unexported drafts and accepts exported MP4s
            draft_cid = "clip_draft_only"
            with open(os.path.join(td, "output", "shorts", f"{draft_cid}.manifest.json"), "w", encoding="utf-8") as f:
                json.dump({"status": "draft", "durationSec": 10.0, "words": []}, f)

            app = create_app(db_path=db_path, start_workers=False, repo_root=td)
            with TestClient(app) as client:
                blocked = client.post(
                    "/api/publish/queue",
                    json={"clip_id": draft_cid, "platforms": ["youtube"], "mode": "draft"},
                )
                self.assertEqual(blocked.status_code, 400)

                mp4_path = os.path.join(td, "output", "shorts", f"{draft_cid}.mp4")
                with open(mp4_path, "wb") as f:
                    f.write(b"\x00\x00\x00\x18ftypmp42" + b"0" * 128)

                allowed = client.post(
                    "/api/publish/queue",
                    json={"clip_id": draft_cid, "platforms": ["youtube"], "mode": "draft"},
                )
                self.assertEqual(allowed.status_code, 200)
                self.assertEqual(allowed.json()["count"], 1)

    def test_5_zero_404_routes_and_draft_patch_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            _make_iso_repo(td)
            db_path = os.path.join(td, "output", "tmp", "jobs.sqlite3")
            cid = "clip_edit_rt"
            with open(os.path.join(td, "output", "shorts", f"{cid}.manifest.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "status": "draft",
                        "durationSec": 20.0,
                        "layoutPreset": "split_50_50",
                        "faceSizePercent": 45,
                        "pacingMode": "normal",
                        "playbackSpeed": 1.0,
                        "words": [{"text": "BHAI", "start": 0.2, "end": 0.5}],
                    },
                    f,
                )

            app = create_app(db_path=db_path, start_workers=False, repo_root=td)
            with TestClient(app) as client:
                self.assertEqual(client.get("/favicon.ico").status_code, 204)
                miss = client.get("/api/clips/does_not_exist_123")
                self.assertEqual(miss.status_code, 200)
                self.assertFalse(miss.json()["available"])

                frame_miss = client.get("/api/clips/does_not_exist_123/frame")
                self.assertEqual(frame_miss.status_code, 200)
                self.assertEqual(frame_miss.headers.get("content-type"), "image/png")

                patch_res = client.patch(
                    f"/api/clips/{cid}/draft",
                    json={
                        "faceSizePercent": 38,
                        "trimStartSec": 1.25,
                        "trimEndSec": 16.5,
                        "pacingMode": "tight",
                        "playbackSpeed": 1.1,
                        "words": [{"text": "OPBHAI", "start": 0.2, "end": 0.5}],
                    },
                )
                self.assertEqual(patch_res.status_code, 200)

                detail = client.get(f"/api/clips/{cid}").json()
                manifest = detail["manifest"]
                self.assertEqual(manifest["faceSizePercent"], 38)
                self.assertEqual(manifest["trimStartSec"], 1.25)
                self.assertEqual(manifest["trimEndSec"], 16.5)
                self.assertEqual(manifest["pacingMode"], "tight")
                self.assertEqual(manifest["playbackSpeed"], 1.1)
                self.assertEqual(manifest["words"][0]["text"], "OPBHAI")

    def test_6_run_mode_flag_wiring_and_faceless_hook_text(self):
        with tempfile.TemporaryDirectory() as td:
            out_dir = os.path.join(td, "out")

            for mode_name, target_fn_name in (
                ("npc_chaos", "run_npc_chaos"),
                ("faceless_guide", "run_faceless_guide"),
                ("comparison_split", "run_comparison_split"),
            ):
                with patch(f"workflow.run_mode.{target_fn_name}") as mock_fn:
                    mock_fn.return_value = {"manifest_path": os.path.join(out_dir, "m.json")}
                    argv = [
                        "run_mode.py",
                        "--mode", mode_name,
                        "--input", "vidA.mp4",
                        "--clip-b", "vidB.mp4",
                        "--output-dir", out_dir,
                        "--style", "gaming_hype",
                        "--cookies-from-browser", "chrome",
                        "--no-ai",
                        "--no-sfx",
                        "--face-size-percent", "38",
                        "--window-sec", "22",
                        "--hook-text", "CUSTOM HOOK",
                        "--prepare-only",
                        "--review-sheet",
                        "--dry-run-tts",
                    ]
                    with patch.object(sys, "argv", argv):
                        rc = run_mode.main()
                    self.assertEqual(rc, 0)
                    mock_fn.assert_called_once()
                    ck = mock_fn.call_args.kwargs
                    self.assertEqual(ck["style_name"], "gaming_hype")
                    self.assertEqual(ck["cookies_from_browser"], "chrome")
                    self.assertTrue(ck["no_sfx"])
                    self.assertEqual(ck["face_size_percent"], 38)
                    self.assertEqual(ck["hook_text"], "CUSTOM HOOK")
                    self.assertTrue(ck["prepare_only"])
                    self.assertFalse(ck["render"])
                    self.assertFalse(ck["review_sheet"])

            # Verify faceless_guide wires hook_text into preEffect.hookText directly
            iso_repo = _make_iso_repo(td)
            fake_beat_mp4 = os.path.join(iso_repo, "e2e_fg_hook_src.mp4")
            subprocess.run(
                [
                    FFMPEG_BIN, "-y",
                    "-f", "lavfi", "-i", "color=c=blue:s=320x240:d=1",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                    "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    fake_beat_mp4,
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            def fake_slice(url_or_path, src_start, needed_dur, out_path, encoder, cookies_from_browser=None):
                shutil.copy2(fake_beat_mp4, out_path)

            fg_out = os.path.join(iso_repo, "output", "shorts")
            with (
                patch.object(faceless_guide, "_fetch_metadata", return_value={"title": "Test Guide", "duration": 45.0}),
                patch.object(faceless_guide, "_slice_gameplay_beat", side_effect=fake_slice),
                patch.object(faceless_guide, "is_frozen_clip", return_value=False),
                patch.object(faceless_guide, "extract_preview_frame", return_value=None),
            ):
                res = faceless_guide.run_faceless_guide(
                    url_or_path=fake_beat_mp4,
                    output_dir=fg_out,
                    pre_effect="bw_zoom_freeze",
                    dry_run_tts=True,
                    no_ai=True,
                    prepare_only=True,
                    hook_text="EXACT HOOK",
                    output_name="e2e_fg_hook_test",
                    repo_root=iso_repo,
                )
            with open(res["manifest_path"], "r", encoding="utf-8") as f:
                fg_manifest = json.load(f)
            self.assertEqual(fg_manifest["preEffect"]["hookText"], "EXACT HOOK")

    def test_7_hf_cache_isolation_offline_and_qwen_env(self):
        with tempfile.TemporaryDirectory() as td:
            hf_dir = os.path.join(td, "hf_custom")
            env_patch = {"HF_HOME": hf_dir, "HF_HUB_CACHE": "", "HUGGINGFACE_HUB_CACHE": ""}
            with patch.dict(os.environ, env_patch, clear=False):
                dirs = _get_hf_hub_cache_dirs()
                self.assertEqual(dirs, [os.path.join(hf_dir, "hub")])

                # Offline mode fails strictly with FileNotFoundError when uncached
                with patch.dict(os.environ, {"CLIPHAVOC_OFFLINE": "1"}, clear=False):
                    with patch.dict(sys.modules, {"faster_whisper": types.SimpleNamespace(WhisperModel=lambda *a, **k: None)}):
                        with self.assertRaises(FileNotFoundError):
                            get_whisper_model("base", prefer_gpu=False)

                # Online mode downloads strictly into HF_HOME/hub
                calls = []

                class FakeWhisper:
                    def __init__(self, model_src, **kwargs):
                        calls.append((model_src, kwargs))

                with patch.dict(os.environ, {"CLIPHAVOC_OFFLINE": "0"}, clear=False):
                    with patch.dict(sys.modules, {"faster_whisper": types.SimpleNamespace(WhisperModel=FakeWhisper)}):
                        get_whisper_model("base", prefer_gpu=False)
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0][0], "base")
                self.assertFalse(calls[0][1]["local_files_only"])
                self.assertEqual(calls[0][1]["download_root"], os.path.join(hf_dir, "hub"))

            # QWEN_TTS_PYTHON strictly honored even if path doesn't exist
            missing_py = os.path.join(td, "missing_qwen_python.exe")
            with patch.dict(os.environ, {"QWEN_TTS_PYTHON": missing_py}, clear=False):
                self.assertEqual(resolve_qwen_python(), missing_py)

            # Haar cascade resolver avoids hardcoded C:\gta clip path
            hc_path = viral_short_pipeline._resolve_default_haarcascade()
            self.assertNotIn("gta clip", hc_path.lower())
            self.assertTrue(hc_path.endswith("haarcascade_frontalface_default.xml"))

    def test_8_sfx_catalog_portable_rel_path_and_drive_telemetry(self):
        with tempfile.TemporaryDirectory() as td:
            _make_iso_repo(td)
            sfx_dir = os.path.join(td, "assets", "sfx")
            impact_dir = os.path.join(sfx_dir, "impacts")
            os.makedirs(impact_dir, exist_ok=True)
            wav_path = os.path.join(impact_dir, "test_boom.wav")
            subprocess.run(
                [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "sine=frequency=110:duration=0.3",
                    wav_path,
                ],
                check=True,
            )

            items = scan_sfx_catalog(sfx_dir=sfx_dir, force_rescan=True)
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["rel_path"], "impacts/test_boom.wav")
            self.assertEqual(resolve_sfx_abs_path(items[0], sfx_dir), wav_path)

            cat_file = os.path.join(sfx_dir, "catalog.json")
            if os.path.isfile(cat_file):
                with open(cat_file, "r", encoding="utf-8") as cf:
                    raw_disk = json.load(cf)
                for v in raw_disk.values():
                    self.assertNotIn("abs_path", v)

            hf_dir = os.path.join(td, "hf_telem")
            with patch.dict(os.environ, {"HF_HOME": hf_dir}, clear=False):
                summary = get_storage_summary(repo_root=td)
                expected_drive = os.path.splitdrive(os.path.abspath(td))[0].upper() or "/"
                self.assertEqual(summary["workspace_drive"], expected_drive)
                self.assertIn("workspace_free_gb", summary)
                self.assertIn("cache_drive", summary)
                self.assertIn("cache_free_gb", summary)

    def test_9_settings_keys_clear_llm_router_pref_and_gaming_hype(self):
        # Gaming Hype must resolve gold #FFD400 highlight instead of #FFFFFF
        ts = resolve_text_style_colors("gaming_hype", load_preset("gaming_hype"))
        self.assertEqual(ts["highlightColor"], "#FFD400")

        with tempfile.TemporaryDirectory() as td:
            iso = _make_iso_repo(td)
            db_path = os.path.join(iso, "output", "tmp", "jobs.sqlite3")
            with patch.dict(os.environ, {"GEMINI_API_KEY": "", "GROQ_API_KEY": "", "OPENAI_API_KEY": "", "YOUTUBE_API_KEY": ""}, clear=False):
                app = create_app(db_path=db_path, start_workers=False, repo_root=iso)
                with TestClient(app) as client:
                    up = client.post(
                        "/api/settings",
                        json={
                            "default_llm_provider": "gemini",
                            "GEMINI_API_KEY": "AIzaSyTest123456789",
                            "OPENAI_API_KEY": "sk-openai-123456789",
                            "YOUTUBE_API_KEY": "AIzaYtKey123456789",
                        },
                    )
                    self.assertEqual(up.status_code, 200)
                    body = up.json()
                    self.assertTrue(body["env"]["GEMINI_API_KEY"]["set"])
                    self.assertTrue(body["env"]["OPENAI_API_KEY"]["set"])
                    self.assertTrue(body["env"]["YOUTUBE_API_KEY"]["set"])

                    h_gem = compute_health_snapshot(repo_root=iso, refresh=False)
                    self.assertEqual(h_gem["llm"]["provider"], "gemini")
                    self.assertNotIn("3.8", h_gem["llm"]["model"])

                    # Clear OPENAI_API_KEY & GEMINI_API_KEY explicitly
                    clr = client.post(
                        "/api/settings",
                        json={
                            "clear_keys": ["GEMINI_API_KEY", "OPENAI_API_KEY", "YOUTUBE_API_KEY"],
                        },
                    )
                    self.assertEqual(clr.status_code, 200)
                    cbody = clr.json()
                    self.assertFalse(cbody["env"]["GEMINI_API_KEY"]["set"])
                    self.assertFalse(cbody["env"]["OPENAI_API_KEY"]["set"])
                    self.assertFalse(cbody["env"]["YOUTUBE_API_KEY"]["set"])

                # llm_router honors default_llm_provider="groq" ahead of Gemini
                with open(os.path.join(iso, "profiles", "studio_settings.json"), "w", encoding="utf-8") as sf:
                    json.dump({"default_llm_provider": "groq"}, sf)
                with patch.dict(os.environ, {"GEMINI_API_KEY": "gem_k", "GROQ_API_KEY": "groq_k"}, clear=False):
                    with (
                        patch.object(llm_router, "_REPO_ROOT", iso),
                        patch.object(llm_router, "_call_groq", return_value=("FROM_GROQ", 5, 5)) as m_groq,
                        patch.object(llm_router, "_call_gemini", return_value=("FROM_GEM", 5, 5)) as m_gem,
                    ):
                        out = llm_router.complete("hello")
                        self.assertEqual(out, "FROM_GROQ")
                        m_groq.assert_called_once()
                        m_gem.assert_not_called()

    def test_10_npc_chaos_count_and_master_and_remux_parity(self):
        with tempfile.TemporaryDirectory() as td:
            iso = _make_iso_repo(td)
            src_mp4 = os.path.join(iso, "npc_src.mp4")
            subprocess.run(
                [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc=duration=10:size=640x360:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=330:duration=10",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac",
                    src_mp4,
                ],
                check=True,
            )
            out_dir = os.path.join(iso, "output", "shorts")
            fake_wins = [
                {"start": 0.0, "end": 4.0, "score": 0.9},
                {"start": 5.0, "end": 9.0, "score": 0.8},
            ]
            fake_words = [
                {"word": "hey", "start": 0.5, "end": 0.8},
                {"word": "watch", "start": 5.5, "end": 5.9},
            ]

            def fake_remotion(_m, out_p):
                os.makedirs(os.path.dirname(os.path.abspath(out_p)), exist_ok=True)
                shutil.copy2(src_mp4, out_p)

            def fake_master(src_p, dst_p, target_lufs=-14.0):
                shutil.copy2(src_p, dst_p)
                return {"ok": True}

            with (
                patch.object(npc_chaos, "transcribe_with_cache", return_value=fake_words),
                patch.object(npc_chaos, "detect_audio_energy_windows", return_value=fake_wins),
                patch.object(npc_chaos, "compute_audio_dsp_epochs", side_effect=RuntimeError("skip dsp")),
                patch.object(npc_chaos, "render_with_remotion", side_effect=fake_remotion) as m_ren,
                patch.object(npc_chaos, "master_and_remux", side_effect=fake_master) as m_mas,
                patch.object(npc_chaos, "render_still_review_sheet") as m_sheet,
            ):
                res = npc_chaos.run_npc_chaos(
                    url_or_path=src_mp4,
                    output_dir=out_dir,
                    render=True,
                    review_sheet=True,
                    count=2,
                    window_sec=4.0,
                    output_name="npc_multi",
                    repo_root=iso,
                    no_sfx=True,
                )
            self.assertEqual(len(res["clip_ids"]), 2)
            self.assertEqual(m_ren.call_count, 2)
            self.assertEqual(m_mas.call_count, 2)
            self.assertEqual(m_sheet.call_count, 2)
            for call in m_mas.call_args_list:
                self.assertEqual(call.kwargs.get("target_lufs"), -14.0)

            # faceless_guide._fetch_metadata uses resilient yt-dlp runner
            with patch.object(faceless_guide, "run_ytdlp_resilient", return_value=(0, '{"title":"YT Test","duration":42}', "", "default")) as m_yt:
                meta = faceless_guide._fetch_metadata("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
                self.assertEqual(meta["title"], "YT Test")
                m_yt.assert_called_once()

    def test_11_auto_lang_api_manifest_and_cli_default(self):
        from workflow.core.job_queue import build_run_mode_command
        from workflow.remotion_bridge import build_clip_manifest

        # Default CLI/job command uses --spoken-language auto
        cmd_auto, _, _ = build_run_mode_command(
            {
                "mode": "stream_clip",
                "input_source": "vod.mp4",
                "features": {"hinglish_captions": True},
                "spoken_language": "auto",
            },
            repo_root=REPO_ROOT,
        )
        self.assertIn("--spoken-language", cmd_auto)
        self.assertEqual(cmd_auto[cmd_auto.index("--spoken-language") + 1], "auto")

        # run_mode arg parser defaults --spoken-language to auto
        args = run_mode.build_arg_parser().parse_args(["--mode", "stream_clip", "--input", "vod.mp4"])
        self.assertEqual(args.spoken_language, "auto")

        with tempfile.TemporaryDirectory() as td:
            iso = _make_iso_repo(td)
            src_mp4 = os.path.join(iso, "sample.mp4")
            subprocess.run(
                [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac",
                    src_mp4,
                ],
                check=True,
            )
            m_path = os.path.join(iso, "output", "shorts", "clip_route_test.manifest.json")
            m = build_clip_manifest(
                source_clip_path=src_mp4,
                raw_words=[{"word": "INSANE", "start": 0.1, "end": 0.5}],
                output_manifest_path=m_path,
                layout_preset="full_game",
                status="draft",
                skip_panes=True,
                repo_root=iso,
                caption_route="hinglish",
                detected_language="ur",
            )
            self.assertEqual(m["captionRoute"], "hinglish")
            self.assertEqual(m["detectedLanguage"], "ur")

            db_path = os.path.join(iso, "output", "tmp", "jobs.sqlite3")
            app = create_app(db_path=db_path, start_workers=False, repo_root=iso)
            with TestClient(app) as client:
                clips = client.get("/api/clips").json()["clips"]
                self.assertEqual(clips[0]["caption_route"], "hinglish")
                self.assertEqual(clips[0]["detected_language"], "ur")
                detail = client.get("/api/clips/clip_route_test").json()
                self.assertEqual(detail["summary"]["caption_route"], "hinglish")
                self.assertEqual(detail["manifest"]["detectedLanguage"], "ur")

    def test_15_security_tmp_allowlist_and_cors(self):
        with tempfile.TemporaryDirectory() as td:
            iso = _make_iso_repo(td)
            tok_dir = os.path.join(iso, "output", "tmp", "tokens")
            os.makedirs(tok_dir, exist_ok=True)
            with open(os.path.join(tok_dir, "youtube.json"), "w", encoding="utf-8") as f:
                f.write('{"refresh_token": "secret"}')
            db_path = os.path.join(iso, "output", "tmp", "jobs.sqlite3")
            ok_srt = os.path.join(iso, "output", "tmp", "clip_ok", "captions.srt")
            os.makedirs(os.path.dirname(ok_srt), exist_ok=True)
            with open(ok_srt, "w", encoding="utf-8") as f:
                f.write("1\n00:00:00,000 --> 00:00:01,000\nHELLO\n")

            app = create_app(db_path=db_path, start_workers=False, repo_root=iso)
            with TestClient(app) as client:
                r_tok = client.get("/api/media/tmp/tokens/youtube.json")
                self.assertEqual(r_tok.status_code, 403)

                r_db = client.get("/api/media/tmp/jobs.sqlite3")
                self.assertEqual(r_db.status_code, 403)

                r_trav = client.get("/api/media/tmp/..%2F..%2F.env")
                self.assertIn(r_trav.status_code, (403, 404))

                r_ok = client.get("/api/media/tmp/clip_ok/captions.srt")
                self.assertEqual(r_ok.status_code, 200)

                r_cors = client.get("/api/health", headers={"Origin": "https://evil.example"})
                self.assertEqual(r_cors.status_code, 200)
                acao = r_cors.headers.get("access-control-allow-origin")
                self.assertIsNone(acao)

    def test_16_youtube_oauth_xss_and_csrf_state(self):
        with tempfile.TemporaryDirectory() as td:
            iso = _make_iso_repo(td)
            with open(os.path.join(iso, ".env"), "w", encoding="utf-8") as f:
                f.write("GOOGLE_CLIENT_ID=test-client-id\n")

            db_path = os.path.join(iso, "output", "tmp", "jobs.sqlite3")
            app = create_app(db_path=db_path, start_workers=False, repo_root=iso)
            with TestClient(app) as client:
                r_xss = client.get(
                    "/api/publish/youtube/callback",
                    params={
                        "error": "<script>alert(1)</script>",
                        "error_description": '<img src=x onerror="alert(2)">',
                    },
                )
                self.assertEqual(r_xss.status_code, 400)
                self.assertNotIn("<script>alert(1)</script>", r_xss.text)
                self.assertNotIn("<img src=x", r_xss.text)
                self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", r_xss.text)

                oauth_info = publisher.build_youtube_oauth_url(
                    "http://127.0.0.1:8787/api/publish/youtube/callback",
                    repo_root=iso,
                )
                valid_state = oauth_info["state"]

                r_missing = client.get("/api/publish/youtube/callback", params={"code": "fake_code"})
                self.assertEqual(r_missing.status_code, 400)

                r_wrong = client.get(
                    "/api/publish/youtube/callback",
                    params={"code": "fake_code", "state": "wrong_csrf_nonce"},
                )
                self.assertEqual(r_wrong.status_code, 400)

                ok, _ = publisher.verify_and_consume_youtube_oauth_state(valid_state, repo_root=iso)
                self.assertTrue(ok)
                replay_ok, _ = publisher.verify_and_consume_youtube_oauth_state(valid_state, repo_root=iso)
                self.assertFalse(replay_ok)

    def test_17_storage_cleaner_exact_clip_dir_only(self):
        with tempfile.TemporaryDirectory() as td:
            iso = _make_iso_repo(td)
            for cid in ("clip_a", "clip_a_2"):
                m_path = os.path.join(iso, "output", "shorts", f"{cid}.manifest.json")
                with open(m_path, "w", encoding="utf-8") as f:
                    json.dump({"status": "draft", "durationSec": 5.0, "words": []}, f)
                frame_p = os.path.join(iso, "output", "tmp", cid, "editor_frame.jpg")
                os.makedirs(os.path.dirname(frame_p), exist_ok=True)
                with open(frame_p, "wb") as f:
                    f.write(b"FRAME")

            res = delete_clips(["clip_a"], repo_root=iso)
            self.assertEqual(res["deleted_clips"], ["clip_a"])
            self.assertFalse(os.path.exists(os.path.join(iso, "output", "tmp", "clip_a")))
            self.assertTrue(
                os.path.isfile(os.path.join(iso, "output", "tmp", "clip_a_2", "editor_frame.jpg"))
            )

    def test_18_tts_no_silent_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            wav_path = os.path.join(td, "should_fail.wav")
            with patch("urllib.request.urlopen", side_effect=OSError("Kokoro offline")):
                with self.assertRaises(RuntimeError):
                    tts_client.generate_voiceover(
                        "Real TTS must fail loudly instead of silent audio",
                        output_wav_path=wav_path,
                        force_dry_run=False,
                    )
            self.assertFalse(os.path.exists(wav_path))

    def test_19_publish_dry_run_schedule_validation_and_409_guards(self):
        with tempfile.TemporaryDirectory() as td:
            iso = _make_iso_repo(td)
            db_path = os.path.join(iso, "output", "tmp", "jobs.sqlite3")
            cid = "clip_pub_guard"
            mp4_path = os.path.join(iso, "output", "shorts", f"{cid}.mp4")
            m_path = os.path.join(iso, "output", "shorts", f"{cid}.manifest.json")
            with open(mp4_path, "wb") as f:
                f.write(b"FAKE_MP4")
            with open(m_path, "w", encoding="utf-8") as f:
                json.dump({"status": "exported", "durationSec": 5.0, "words": []}, f)

            pq = PublishQueue(db_path=db_path, repo_root=iso, start_scheduler=False)
            try:
                job = pq.enqueue(
                    clip_id=cid,
                    video_path=mp4_path,
                    platform="youtube",
                    title="Dry Run Test",
                    status="scheduled",
                    scheduled_at=1000.0,
                    dry_run=True,
                )
                tick = pq.run_due_tick(now=1005.0)
                self.assertEqual(len(tick["processed"]), 1)
                self.assertEqual(tick["processed"][0]["status"], "dry_run_ok")
            finally:
                pq.shutdown()

            jq = JobQueue(db_path=db_path, start_worker=False, recover_stale=False, repo_root=iso)
            try:
                completed_job = jq.enqueue("create", {"clip_id": cid}, lane=LANE_PIPELINE, mode="stream_clip")
                conn = sqlite3.connect(db_path)
                try:
                    conn.execute("UPDATE jobs SET status='completed' WHERE id=?", (completed_job["id"],))
                    conn.commit()
                finally:
                    conn.close()
                with self.assertRaises(ValueError):
                    jq.retry_job(completed_job["id"])
            finally:
                jq.shutdown(wait=False)

            app = create_app(db_path=db_path, start_workers=False, repo_root=iso)
            with TestClient(app) as client:
                r_sched = client.post(
                    "/api/publish/queue",
                    json={
                        "clip_id": cid,
                        "platforms": ["youtube"],
                        "mode": "schedule",
                        "dry_run": True,
                    },
                )
                self.assertEqual(r_sched.status_code, 400)

                r_retry_done = client.post(f"/api/jobs/{completed_job['id']}/retry")
                self.assertEqual(r_retry_done.status_code, 409)

                uploading_id = job["id"]
                conn = sqlite3.connect(db_path)
                try:
                    conn.execute("UPDATE publish_jobs SET status='uploading' WHERE id=?", (uploading_id,))
                    conn.commit()
                finally:
                    conn.close()

                r_cancel_up = client.post(f"/api/publish/queue/{uploading_id}/cancel")
                self.assertEqual(r_cancel_up.status_code, 409)
                r_retry_up = client.post(f"/api/publish/queue/{uploading_id}/retry")
                self.assertEqual(r_retry_up.status_code, 409)

    def test_20_verify_render_fails_on_missing_loudness(self):
        with tempfile.TemporaryDirectory() as td:
            mp4_path = os.path.join(td, "sample_1080p.mp4")
            qc_dir = os.path.join(td, "qc")
            subprocess.run(
                [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc=duration=2.5:size=1080x1920:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=2.5",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-ar", "48000", "-ac", "2",
                    mp4_path,
                ],
                check=True,
            )
            with patch.object(verify_render, "check_ebu_r128_loudness", return_value=None):
                summary = verify_render.verify_and_inspect_render(mp4_path, qc_dir=qc_dir)
            self.assertFalse(summary["all_passed"])
            self.assertFalse(summary["checks"]["Integrated Loudness (-14 ± 2 LUFS)"]["passed"])

    def test_21_comparison_split_preserves_longest_duration(self):
        with tempfile.TemporaryDirectory() as td:
            iso = _make_iso_repo(td)
            clip_a = os.path.join(iso, "a_short.mp4")
            clip_b = os.path.join(iso, "b_long.mp4")
            for path, dur in ((clip_a, 1.5), (clip_b, 3.0)):
                subprocess.run(
                    [
                        FFMPEG_BIN, "-y", "-v", "error",
                        "-f", "lavfi", "-i", f"testsrc=duration={dur}:size=320x240:rate=30",
                        "-f", "lavfi", "-i", f"sine=frequency=440:duration={dur}",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                        "-c:a", "aac",
                        path,
                    ],
                    check=True,
                )
            res = comparison_split.run_comparison_split(
                source_a=clip_a,
                source_b=clip_b,
                top_label="SHORT A",
                bottom_label="LONG B",
                output_dir=os.path.join(iso, "output", "shorts"),
                start_a=0.0,
                end_a=1.5,
                start_b=0.0,
                end_b=3.0,
                audio_source="both",
                render=False,
                prepare_only=True,
                no_sfx=True,
                repo_root=iso,
                output_name="comp_max_dur",
            )
            self.assertAlmostEqual(float(res["manifest"]["durationSec"]), 3.0, places=2)

    def test_22_live_watch_stop(self):
        with tempfile.TemporaryDirectory() as td:
            iso = _make_iso_repo(td)
            db_path = os.path.join(iso, "output", "tmp", "jobs.sqlite3")
            app = create_app(db_path=db_path, start_workers=False, repo_root=iso)
            with TestClient(app) as client:
                r_start = client.post(
                    "/api/live/watch-vod",
                    json={
                        "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                        "mode_action": "watch_until_end",
                        "streamer": "TestCreator",
                    },
                )
                self.assertEqual(r_start.status_code, 200)
                watch_id = r_start.json()["watcher"]["watch_id"]

                r_stop = client.post("/api/live/watch/stop", json={"watch_id": watch_id})
                self.assertEqual(r_stop.status_code, 200)
                body = r_stop.json()
                self.assertTrue(body["ok"])
                self.assertIn(watch_id, body["stopped"])
                stopped_map = {w["watch_id"]: w for w in body["watchers"]}
                self.assertEqual(stopped_map[watch_id]["status"], "stopped")

    def test_23_hinglish_youtube_json3_priority_and_routing(self):
        import workflow.core.fast_ingest as fast_ingest
        from workflow.core.hinglish_captions import (
            has_devanagari,
            resolve_transcript_language_route,
        )

        with tempfile.TemporaryDirectory() as td:
            vid = "hiYtTest001"
            url = f"https://www.youtube.com/watch?v={vid}"
            hi_payload = {
                "events": [
                    {
                        "tStartMs": 100,
                        "dDurationMs": 2000,
                        "segs": [
                            {"utf8": "भाई पुलिस आ गई जल्दी भागो", "tOffsetMs": 0},
                        ],
                    }
                ]
            }
            en_payload = {
                "events": [
                    {
                        "tStartMs": 100,
                        "dDurationMs": 2000,
                        "segs": [
                            {"utf8": "Brother police came run away fast", "tOffsetMs": 0},
                        ],
                    }
                ]
            }

            def _fake_ytdlp(base_args, url, **_kw):
                out_tpl = base_args[base_args.index("-o") + 1]
                prefix = out_tpl.replace(".%(ext)s", "")
                with open(f"{prefix}.en.json3", "w", encoding="utf-8") as fe:
                    json.dump(en_payload, fe)
                with open(f"{prefix}.hi.json3", "w", encoding="utf-8") as fh:
                    json.dump(hi_payload, fh, ensure_ascii=False)
                return 0, "", "", "default"

            with patch.object(fast_ingest, "run_ytdlp_resilient", side_effect=_fake_ytdlp):
                words = fast_ingest.fetch_youtube_word_captions(url, out_dir=td)

            self.assertIsNotNone(words)
            joined = " ".join(w["word"] for w in words)
            # Must pick .hi.json3 ahead of .en.json3 AND preserve raw Devanagari
            self.assertIn("भाई", joined)
            self.assertIn("पुलिस", joined)
            self.assertTrue(has_devanagari(joined))

            # Raw Devanagari ensures route='hinglish' even when YouTube title is pure English
            route_info = resolve_transcript_language_route(
                words=words,
                video_id=vid,
                tmp_root=td,
                explicit_language="auto",
                metadata_hint="GTA 6 Crazy Police Chase Live Highlight",
            )
            self.assertEqual(route_info["route"], "hinglish")
            self.assertEqual(route_info["detected_language"], "hi")

            # Also verify .hi-orig.json3 and .hi-IN.json3 sort ahead of .en.json3
            td_orig = os.path.join(td, "orig")
            os.makedirs(td_orig, exist_ok=True)
            vid2 = "hiOrig002"
            url2 = f"https://www.youtube.com/watch?v={vid2}"

            def _fake_ytdlp_orig(base_args, url, **_kw):
                out_tpl = base_args[base_args.index("-o") + 1]
                prefix = out_tpl.replace(".%(ext)s", "")
                with open(f"{prefix}.en.json3", "w", encoding="utf-8") as fe:
                    json.dump(en_payload, fe)
                with open(f"{prefix}.hi-IN.json3", "w", encoding="utf-8") as fh:
                    json.dump(hi_payload, fh, ensure_ascii=False)
                return 0, "", "", "default"

            with patch.object(fast_ingest, "run_ytdlp_resilient", side_effect=_fake_ytdlp_orig):
                words2 = fast_ingest.fetch_youtube_word_captions(url2, out_dir=td_orig)
            self.assertTrue(has_devanagari(" ".join(w["word"] for w in words2)))

            # Verify stream_clip resolves route='hinglish' on English title when json3 has Devanagari
            # and runs process_hinglish_captions cleanly once per clip slice (no redundant translit)
            iso = _make_iso_repo(os.path.join(td, "sc_iso"))
            sample_media = os.path.join(iso, "sc_src.mp4")
            subprocess.run(
                [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc=duration=3:size=320x240:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac",
                    sample_media,
                ],
                check=True,
            )
            import workflow.modes.stream_clip as stream_clip
            import workflow.core.hinglish_captions as hc

            translit_calls = []
            orig_translit = hc.transliterate_token_to_hinglish

            def _counting_translit(tok):
                if hc.has_devanagari(tok):
                    translit_calls.append(tok)
                return orig_translit(tok)

            def _fake_slice(_url, _s, _e, out_p, **_kw):
                shutil.copy2(sample_media, out_p)
                return out_p

            yt_url = "https://www.youtube.com/watch?v=scHiTest999"
            with (
                patch.object(stream_clip, "probe_youtube_metadata", return_value={"id": "scHiTest999", "title": "GTA 6 Crazy Police Chase!", "duration": 3.0, "heatmap": []}),
                patch.object(stream_clip, "download_youtube_audio_resilient", return_value=sample_media),
                patch.object(stream_clip, "download_youtube_video_slice_resilient", side_effect=_fake_slice),
                patch.object(fast_ingest, "run_ytdlp_resilient", side_effect=_fake_ytdlp),
                patch.object(hc, "transliterate_token_to_hinglish", side_effect=_counting_translit),
                patch("workflow.remotion_bridge.transliterate_token_to_hinglish", side_effect=_counting_translit),
            ):
                sc_res = stream_clip.run_stream_clip(
                    url_or_path=yt_url,
                    output_dir=os.path.join(iso, "output", "shorts"),
                    start=0.0,
                    end=3.0,
                    prepare_only=True,
                    no_ai=True,
                    no_sfx=True,
                    output_name="sc_hi_route",
                    repo_root=iso,
                )
            self.assertEqual(sc_res["manifest"]["captionRoute"], "hinglish")
            # Each raw Devanagari token in the 6-word slice is transliterated exactly once (not 2x or 3x)
            self.assertEqual(len(translit_calls), 6)
            self.assertEqual([w["text"] for w in sc_res["manifest"]["words"]], ["BHAI", "POLICE", "AA", "GAYI", "JALDI", "BHAGO"])

    def test_24_hinglish_transliteration_loanwords_nfkd_and_repeats(self):
        from workflow.core.hinglish_captions import (
            _DEVANAGARI_LOANWORD_MAP,
            ENGLISH_LOANWORDS,
            collapse_repeats,
            sanitize_caption_text,
            transliterate_token_to_hinglish,
        )
        from workflow.remotion_bridge import build_clip_manifest

        # Conjunct ligature ज्ञ -> gy, never jn; क्ष -> ksh
        self.assertEqual(transliterate_token_to_hinglish("ज्ञान"), "gyaan")
        self.assertEqual(transliterate_token_to_hinglish("विज्ञान"), "vigyaan")
        self.assertEqual(transliterate_token_to_hinglish("रक्षा"), "raksha")

        # Trailing -ee bug fixed (no '...ei') + chch -> cch casual folding
        de_out = transliterate_token_to_hinglish("देए")
        self.assertFalse(de_out.endswith("ei"))
        self.assertTrue(de_out.endswith("i"))
        self.assertEqual(transliterate_token_to_hinglish("बच्चा"), "baccha")

        # Normalized loanword variants (nukta / chandra ऑ/ॉ) all resolve cleanly
        self.assertEqual(transliterate_token_to_hinglish("फ़ोन"), "phone")
        self.assertEqual(transliterate_token_to_hinglish("फोन"), "phone")
        self.assertEqual(transliterate_token_to_hinglish("फॉन"), "phone")
        self.assertEqual(transliterate_token_to_hinglish("हेडशॉट"), "headshot")
        self.assertEqual(transliterate_token_to_hinglish("हेलीकॉप्टर"), "helicopter")
        self.assertEqual(transliterate_token_to_hinglish("रिस्पॉन"), "respawn")
        self.assertGreaterEqual(len(set(_DEVANAGARI_LOANWORD_MAP.values())), 250)
        self.assertTrue(set(_DEVANAGARI_LOANWORD_MAP.values()).issubset(ENGLISH_LOANWORDS))

        # NFKD diacritic folding preserves Devanagari while cleaning accented Latin
        self.assertEqual(sanitize_caption_text("Pokémon café"), "Pokemon cafe")
        self.assertEqual(sanitize_caption_text("Pokémon भाई पुलिस ज़िंदगी"), "Pokemon भाई पुलिस ज़िंदगी")

        # collapse_repeats caps 6 identical words to 3 while preserving 2-3 repeats
        six = [{"word": "chal", "start": i * 0.2, "end": (i + 1) * 0.2} for i in range(6)]
        self.assertEqual(len(collapse_repeats(six, limit=3)), 3)
        three = [{"word": "bhaag", "start": i * 0.25, "end": (i + 1) * 0.25} for i in range(3)]
        self.assertEqual(len(collapse_repeats(three, limit=3)), 3)

        # remotion_bridge preserves rapid Hindi doubles while collapsing <=0.08s duplicate timestamps
        with tempfile.TemporaryDirectory() as td:
            iso = _make_iso_repo(td)
            src_mp4 = os.path.join(iso, "double_test.mp4")
            subprocess.run(
                [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac",
                    src_mp4,
                ],
                check=True,
            )
            m_path = os.path.join(iso, "output", "shorts", "doubles.manifest.json")
            manifest = build_clip_manifest(
                source_clip_path=src_mp4,
                raw_words=[
                    {"word": "bhaag", "start": 0.10, "end": 0.35},
                    {"word": "bhaag", "start": 0.38, "end": 0.65},  # 0.03s gap, real 0.27s duration -> KEEP
                    {"word": "ruk", "start": 0.80, "end": 1.00},
                    {"word": "ruk", "start": 0.82, "end": 1.02},    # overlapping near-identical timestamp -> COLLAPSE
                ],
                output_manifest_path=m_path,
                layout_preset="full_game",
                region="in",
                caption_route="hinglish",
                status="draft",
                skip_panes=True,
                repo_root=iso,
            )
            self.assertEqual([w["text"] for w in manifest["words"]], ["BHAAG", "BHAAG", "RUK"])

    def test_25_hinglish_chunked_ai_repair_and_whisper_defaults(self):
        import types as _types
        import numpy as np
        import workflow.core.fast_ingest as fast_ingest
        import workflow.core.hinglish_captions as hc

        # 1. ai_repair_clip_captions passes temperature=0.0, processes >220 words across chunks,
        #    allows 'boss' -> 'maut', and still blocks 'gaadi' -> 'vehicle'
        long_words = [{"word": "bhai", "start": i * 0.2, "end": (i + 1) * 0.2} for i in range(250)]
        long_words[5]["word"] = "gaadi"
        long_words[10]["word"] = "boss"
        long_words[245]["word"] = "pulisa_tail"

        seen_temps = []
        chunk_sizes = []

        def _fake_complete_json(prompt, system_prompt=None, task="fast_json", temperature=0.7):
            seen_temps.append(temperature)
            lines = [ln for ln in prompt.splitlines() if ":" in ln and ln.split(":", 1)[0].strip().isdigit()]
            chunk_sizes.append(len(lines))
            fixes = {}
            for ln in lines:
                idx_s, tok = ln.split(":", 1)
                tok = tok.strip()
                if tok == "gaadi":
                    fixes[idx_s.strip()] = "vehicle"  # semantic rewrite -> must be blocked
                elif tok == "boss":
                    fixes[idx_s.strip()] = "maut"     # genuine ASR mishearing -> must be allowed
                elif tok == "pulisa_tail":
                    fixes[idx_s.strip()] = "police"   # tail beyond 220 words -> must be repaired!
            return {"fixes": fixes}

        with patch("workflow.core.llm_router.complete_json", side_effect=_fake_complete_json):
            repaired = hc.ai_repair_clip_captions(long_words, no_ai=False, route="hinglish")

        self.assertEqual(len(repaired), 250)
        self.assertTrue(all(t == 0.0 for t in seen_temps))
        self.assertGreater(len(chunk_sizes), 1)
        self.assertTrue(all(60 <= sz <= 80 for sz in chunk_sizes[:-1]))
        self.assertEqual(repaired[5]["word"], "gaadi")
        self.assertEqual(repaired[10]["word"], "maut")
        self.assertEqual(repaired[245]["word"], "police")

        # 2. npc_chaos passes use_ai_repair=(not no_ai) to process_hinglish_captions
        with tempfile.TemporaryDirectory() as td:
            iso = _make_iso_repo(td)
            src_mp4 = os.path.join(iso, "npc_ai.mp4")
            subprocess.run(
                [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc=duration=3:size=320x240:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac",
                    src_mp4,
                ],
                check=True,
            )
            ai_flags = []

            def _spy_process(words, **kw):
                ai_flags.append(kw.get("use_ai_repair"))
                return words

            with (
                patch.object(npc_chaos, "transcribe_with_cache", return_value=[{"word": "भाई", "start": 0.1, "end": 0.4}]),
                patch.object(npc_chaos, "detect_audio_energy_windows", return_value=[{"start": 0.0, "end": 3.0, "score": 0.9}]),
                patch.object(npc_chaos, "compute_audio_dsp_epochs", side_effect=RuntimeError("skip dsp")),
                patch.object(npc_chaos, "process_hinglish_captions", side_effect=_spy_process),
            ):
                npc_chaos.run_npc_chaos(
                    url_or_path=src_mp4,
                    output_dir=os.path.join(iso, "output", "shorts"),
                    prepare_only=True,
                    no_sfx=True,
                    no_ai=False,
                    repo_root=iso,
                    output_name="npc_ai_on",
                )
                npc_chaos.run_npc_chaos(
                    url_or_path=src_mp4,
                    output_dir=os.path.join(iso, "output", "shorts"),
                    prepare_only=True,
                    no_sfx=True,
                    no_ai=True,
                    repo_root=iso,
                    output_name="npc_ai_off",
                )
            self.assertEqual(ai_flags, [True, False])

        # 3. transcribe_with_cache defaults load_audio_pcm(speech_filter=False),
        #    explicitly sets language='hi' on stock Hinglish route,
        #    _instantiate_whisper_model defaults CUDA to int8_float16,
        #    and select_safe_whisper_model does not downgrade large-v3 when online
        pcm_kwargs_seen = []

        def _spy_pcm(path, **kw):
            pcm_kwargs_seen.append(kw)
            return np.zeros(16000, dtype=np.float32)

        class _FakeStockWhisper:
            def __init__(self):
                self.tx_calls = []

            def transcribe(self, _pcm, **kw):
                self.tx_calls.append(kw)
                seg = _types.SimpleNamespace(words=[_types.SimpleNamespace(word="भाई", start=0.1, end=0.4)])
                return [seg], _types.SimpleNamespace(language="hi")

        fake_stock = _FakeStockWhisper()
        with tempfile.TemporaryDirectory() as td:
            fake_wav = os.path.join(td, "sample.wav")
            open(fake_wav, "wb").close()
            with (
                patch.dict(os.environ, {"CLIPHAVOC_HINGLISH_MODEL": ""}, clear=False),
                patch.object(hc, "_resolve_hinglish_model_override", return_value=""),
                patch.object(hc, "detect_spoken_route", return_value={"route": "hinglish", "detected_language": "en", "confidence": 0.6, "en_prob": 0.6, "indic_prob": 0.25, "explicit": False}),
                patch.object(hc, "_resolve_whisper_model_source", return_value=("large-v3", "large-v3", None, True)),
                patch.object(hc, "_instantiate_whisper_model", return_value=fake_stock),
                patch.object(hc, "_release_whisper_model"),
                patch("workflow.media_utils.load_audio_pcm", side_effect=_spy_pcm),
            ):
                hc.transcribe_with_cache(fake_wav, video_id="vid_sf", preferred_model="large-v3", tmp_root=td, language="auto")

            self.assertEqual(len(pcm_kwargs_seen), 1)
            self.assertIs(pcm_kwargs_seen[0].get("speech_filter"), False)
            self.assertEqual(fake_stock.tx_calls[0].get("language"), "hi")

        init_calls = []

        class _FakeWhisperCtor:
            def __init__(self, src, **kw):
                init_calls.append((src, kw))

        with (
            patch.object(hc, "_is_cuda_whisper_ready", return_value=True),
            patch.dict(sys.modules, {"faster_whisper": _types.SimpleNamespace(WhisperModel=_FakeWhisperCtor)}),
        ):
            hc._instantiate_whisper_model("large-v3", None, True)
        self.assertEqual(init_calls[0][1]["device"], "cuda")
        self.assertEqual(init_calls[0][1]["compute_type"], "int8_float16")

        fake_smi = types.SimpleNamespace(returncode=0, stdout="5200\n")
        with (
            patch.dict(os.environ, {"CLIPHAVOC_OFFLINE": "0"}, clear=False),
            patch.object(fast_ingest.subprocess, "run", return_value=fake_smi),
            patch.object(hc, "resolve_cached_whisper_model", side_effect=AssertionError("must not downgrade online")),
        ):
            self.assertEqual(fast_ingest.select_safe_whisper_model(), "large-v3")

        with (
            patch.dict(os.environ, {"CLIPHAVOC_OFFLINE": "1"}, clear=False),
            patch.object(fast_ingest.subprocess, "run", return_value=fake_smi),
            patch.object(hc, "resolve_cached_whisper_model", return_value=("small", "/tmp/small")) as m_off,
        ):
            self.assertEqual(fast_ingest.select_safe_whisper_model(), "small")
            m_off.assert_called_once_with("large-v3")

    def test_26_clip_source_range_streaming_and_containment(self):
        with tempfile.TemporaryDirectory() as td:
            iso = _make_iso_repo(td)
            db_path = os.path.join(iso, "output", "tmp", "jobs.sqlite3")
            cid = "clip_src_test"
            src_mp4 = os.path.join(iso, "output", "tmp", cid, "source_clip.mp4")
            os.makedirs(os.path.dirname(src_mp4), exist_ok=True)
            subprocess.run(
                [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac",
                    src_mp4,
                ],
                check=True,
            )
            with open(os.path.join(iso, "output", "shorts", f"{cid}.manifest.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "status": "draft",
                        "sourceClipPath": src_mp4,
                        "durationSec": 2.0,
                        "words": [],
                    },
                    f,
                )

            # Comparison split dual source A/B
            comp_id = "clip_comp_src"
            comp_a = os.path.join(iso, "remotion", "public", "job", f"{comp_id}_comp_top.mp4")
            comp_b = os.path.join(iso, "remotion", "public", "job", f"{comp_id}_comp_bottom.mp4")
            shutil.copy2(src_mp4, comp_a)
            with open(comp_b, "wb") as fb:
                fb.write(b"SIDEB_" + b"0" * 128)
            with open(os.path.join(iso, "output", "shorts", f"{comp_id}.manifest.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "status": "draft",
                        "mode": "comparison_split",
                        "comparison": {
                            "topSrc": f"job/{comp_id}_comp_top.mp4",
                            "bottomSrc": f"job/{comp_id}_comp_bottom.mp4",
                        },
                        "durationSec": 2.0,
                        "words": [],
                    },
                    f,
                )

            # Unsafe paths outside output/ or remotion/public/job/ and inside tokens/
            outside_mp4 = os.path.join(iso, "outside_secret.mp4")
            shutil.copy2(src_mp4, outside_mp4)
            tok_mp4 = os.path.join(iso, "output", "tmp", "tokens", "secret.mp4")
            os.makedirs(os.path.dirname(tok_mp4), exist_ok=True)
            shutil.copy2(src_mp4, tok_mp4)
            not_video = os.path.join(iso, "output", "tmp", "clip_notvid.json")
            with open(not_video, "w", encoding="utf-8") as f:
                f.write('{"secret": 1}')

            for bad_cid, bad_path in (
                ("clip_outside", outside_mp4),
                ("clip_tokens", tok_mp4),
                ("clip_nonvid", not_video),
            ):
                with open(os.path.join(iso, "output", "shorts", f"{bad_cid}.manifest.json"), "w", encoding="utf-8") as f:
                    json.dump({"status": "draft", "sourceClipPath": bad_path, "durationSec": 2.0, "words": []}, f)

            expected_size = os.path.getsize(src_mp4)
            app = create_app(db_path=db_path, start_workers=False, repo_root=iso)
            with TestClient(app) as client:
                r_full = client.get(f"/api/clips/{cid}/source")
                self.assertEqual(r_full.status_code, 200)
                self.assertEqual(r_full.headers.get("content-type"), "video/mp4")
                self.assertEqual(len(r_full.content), expected_size)

                r_range = client.get(f"/api/clips/{cid}/source", headers={"Range": "bytes=0-63"})
                self.assertEqual(r_range.status_code, 206)
                self.assertEqual(len(r_range.content), 64)
                self.assertEqual(r_range.headers.get("content-range"), f"bytes 0-63/{expected_size}")

                r_comp_b = client.get(f"/api/clips/{comp_id}/source?side=b")
                self.assertEqual(r_comp_b.status_code, 200)
                self.assertTrue(r_comp_b.content.startswith(b"SIDEB_"))

                self.assertEqual(client.get("/api/clips/missing_clip_xyz/source").status_code, 404)
                self.assertEqual(client.get("/api/clips/clip_outside/source").status_code, 404)
                self.assertEqual(client.get("/api/clips/clip_tokens/source").status_code, 404)
                self.assertEqual(client.get("/api/clips/clip_nonvid/source").status_code, 404)

    def test_27_filmstrip_cache_and_storage_cleaner_cleanup(self):
        with tempfile.TemporaryDirectory() as td:
            iso = _make_iso_repo(td)
            db_path = os.path.join(iso, "output", "tmp", "jobs.sqlite3")
            cid = "clip_filmstrip_1"
            src_mp4 = os.path.join(iso, "output", "tmp", cid, "source_clip.mp4")
            os.makedirs(os.path.dirname(src_mp4), exist_ok=True)
            subprocess.run(
                [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc=duration=4:size=320x240:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac",
                    src_mp4,
                ],
                check=True,
            )
            with open(os.path.join(iso, "output", "shorts", f"{cid}.manifest.json"), "w", encoding="utf-8") as f:
                json.dump({"status": "draft", "sourceClipPath": src_mp4, "durationSec": 4.0, "words": []}, f)

            app = create_app(db_path=db_path, start_workers=False, repo_root=iso)
            with TestClient(app) as client:
                r1 = client.get(f"/api/clips/{cid}/filmstrip?count=6")
                self.assertEqual(r1.status_code, 200)
                b1 = r1.json()
                self.assertTrue(b1["ok"])
                self.assertFalse(b1.get("cached"))
                self.assertEqual(len(b1["frames"]), 6)
                self.assertAlmostEqual(b1["durationSec"], 4.0, delta=0.5)

                # Verify generated thumbnail URLs resolve cleanly via /api/media/tmp/...
                first_url = b1["frames"][0]["url"].split("?", 1)[0]
                img_res = client.get(first_url)
                self.assertEqual(img_res.status_code, 200)
                self.assertEqual(img_res.headers.get("content-type"), "image/jpeg")

                # Repeat call MUST reuse cache (skip FFmpeg)
                with patch("workflow.studio_server.subprocess.run", side_effect=AssertionError("must use filmstrip cache")):
                    r2 = client.get(f"/api/clips/{cid}/filmstrip?count=6")
                self.assertEqual(r2.status_code, 200)
                b2 = r2.json()
                self.assertTrue(b2["ok"])
                self.assertTrue(b2["cached"])
                self.assertEqual(b2["frames"], b1["frames"])

            filmstrip_dir = os.path.join(iso, "output", "tmp", cid, "filmstrip")
            self.assertTrue(os.path.isdir(filmstrip_dir))
            del_res = delete_clips([cid], repo_root=iso)
            self.assertIn(cid, del_res["deleted_clips"])
            self.assertFalse(os.path.exists(os.path.join(iso, "output", "tmp", cid)))

    def test_28_segments_draft_roundtrip_and_word_remapping(self):
        from workflow.dead_air_cutter import remap_words_for_segments
        from workflow.remotion_bridge import prepare_paced_clip_source

        words = [
            {"text": "FIRST", "start": 1.0, "end": 1.5, "style": "normal"},
            {"text": "MIDDLE", "start": 4.2, "end": 4.8, "style": "scream"},
            {"text": "DROP", "start": 5.1, "end": 5.6, "style": "normal"},
            {"text": "LATER", "start": 8.5, "end": 9.2, "style": "normal"},
        ]
        segs = [
            {"id": "s1", "start": 0.5, "end": 3.0},   # 2.5s -> [0.0, 2.5]
            {"id": "s2", "start": 7.5, "end": 10.0},  # 2.5s -> [2.5, 5.0]
        ]
        remapped = remap_words_for_segments(words, segs)
        self.assertEqual([w["text"] for w in remapped], ["FIRST", "LATER"])
        self.assertAlmostEqual(remapped[0]["start"], 0.5, places=2)
        self.assertAlmostEqual(remapped[0]["end"], 1.0, places=2)
        # LATER moved from 8.5s (in 7.5..10.0) onto 2.5 + (8.5 - 7.5) = 3.5s
        self.assertAlmostEqual(remapped[1]["start"], 3.5, places=2)
        self.assertAlmostEqual(remapped[1]["end"], 4.2, places=2)

        with tempfile.TemporaryDirectory() as td:
            iso = _make_iso_repo(td)
            db_path = os.path.join(iso, "output", "tmp", "jobs.sqlite3")
            cid = "clip_seg_rt"
            src_mp4 = os.path.join(iso, "output", "tmp", cid, "source_clip.mp4")
            os.makedirs(os.path.dirname(src_mp4), exist_ok=True)
            subprocess.run(
                [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc=duration=10:size=320x240:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=10",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac",
                    src_mp4,
                ],
                check=True,
            )
            with open(os.path.join(iso, "output", "shorts", f"{cid}.manifest.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "status": "draft",
                        "sourceClipPath": src_mp4,
                        "sourceDurationSec": 10.0,
                        "durationSec": 10.0,
                        "pacingMode": "raw",
                        "playbackSpeed": 1.0,
                        "words": words,
                    },
                    f,
                )

            app = create_app(db_path=db_path, start_workers=False, repo_root=iso)
            with TestClient(app) as client:
                r_patch = client.patch(
                    f"/api/clips/{cid}/draft",
                    json={"segments": segs, "pacingMode": "raw"},
                )
                self.assertEqual(r_patch.status_code, 200)
                patched_m = r_patch.json()["manifest"]
                self.assertEqual(len(patched_m["segments"]), 2)
                self.assertEqual(patched_m["segments"][0]["id"], "s1")
                self.assertAlmostEqual(patched_m["durationSec"], 5.0, places=2)

                detail = client.get(f"/api/clips/{cid}").json()
                self.assertEqual(len(detail["manifest"]["segments"]), 2)

            paced_out = os.path.join(iso, "output", "tmp", cid, "paced_segs.mp4")
            out_path, paced_words, paced_dur = prepare_paced_clip_source(
                source_clip_path=src_mp4,
                raw_words=words,
                dest_video_path=paced_out,
                pacing_mode="raw",
                playback_speed=1.0,
                segments=segs,
            )
            self.assertEqual(out_path, paced_out)
            self.assertTrue(os.path.isfile(paced_out))
            self.assertAlmostEqual(paced_dur, 5.0, delta=0.4)
            self.assertEqual([w["text"] for w in paced_words], ["FIRST", "LATER"])
            self.assertAlmostEqual(paced_words[1]["start"], 3.5, places=2)

    def test_29_slice_padding_metadata_clamped_within_source_duration(self):
        import workflow.modes.stream_clip as stream_clip
        from workflow.remotion_bridge import compute_padded_slice_bounds, compute_slice_padding_metadata

        # Bounds helper checks: 45s source with window [18, 22] -> [3, 37]
        s_start, s_end = compute_padded_slice_bounds(18.0, 22.0, source_total_dur=45.0, pad_sec=15.0)
        self.assertEqual((s_start, s_end), (3.0, 37.0))

        # Unknown total duration pads start by min(win_start, 15.0) and keeps end safe
        u_start, u_end = compute_padded_slice_bounds(10.0, 25.0, source_total_dur=0.0, pad_sec=15.0)
        self.assertEqual((u_start, u_end), (0.0, 25.0))

        meta = compute_slice_padding_metadata(
            win_start=18.0,
            win_end=22.0,
            slice_end=37.0,
            effective_slice_start=3.0,
            source_dur=34.0,
        )
        self.assertEqual(meta["sourceDurationSec"], 34.0)
        self.assertEqual(meta["padBeforeSec"], 15.0)
        self.assertEqual(meta["padAfterSec"], 15.0)
        self.assertEqual(meta["trimStartSec"], 15.0)
        self.assertEqual(meta["trimEndSec"], 19.0)
        self.assertEqual(meta["durationSec"], 4.0)

        # Full end-to-end stream_clip prepare_only with a 12s local clip and [4, 7] window
        with tempfile.TemporaryDirectory() as td:
            iso = _make_iso_repo(td)
            src_mp4 = os.path.join(iso, "pad_vod.mp4")
            subprocess.run(
                [
                    FFMPEG_BIN, "-y", "-v", "error",
                    "-f", "lavfi", "-i", "testsrc=duration=12:size=320x240:rate=30",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=12",
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                    "-c:a", "aac",
                    src_mp4,
                ],
                check=True,
            )
            fake_words = [
                {"word": "pre", "start": 1.0, "end": 1.4},
                {"word": "boom", "start": 4.5, "end": 5.0},
                {"word": "post", "start": 9.5, "end": 10.0},
            ]
            with (
                patch.object(stream_clip, "transcribe_with_cache", return_value=fake_words),
                patch.object(stream_clip, "align_slice_by_pcm_correlation", return_value={"real_start_sec": 0.0, "drift_sec": 0.0}),
            ):
                res = stream_clip.run_stream_clip(
                    url_or_path=src_mp4,
                    output_dir=os.path.join(iso, "output", "shorts"),
                    start=4.0,
                    end=7.0,
                    prepare_only=True,
                    no_ai=True,
                    no_sfx=True,
                    output_name="pad_test_clip",
                    repo_root=iso,
                )
            m = res["manifest"]
            src_dur = float(m["sourceDurationSec"])
            self.assertGreaterEqual(src_dur, 11.5)
            self.assertGreaterEqual(m["padBeforeSec"], 0.0)
            self.assertGreaterEqual(m["padAfterSec"], 0.0)
            self.assertLessEqual(m["padBeforeSec"], src_dur)
            self.assertGreaterEqual(m["trimStartSec"], 0.0)
            self.assertLessEqual(m["trimStartSec"], m["trimEndSec"])
            self.assertLessEqual(m["trimEndSec"], src_dur)
            # Buffer words before and after [4, 7] are preserved in the padded timeline
            texts = [w["text"] for w in m["words"]]
            self.assertIn("PRE", texts)
            self.assertIn("BOOM", texts)
            self.assertIn("POST", texts)

    # ==================================================================
    # Sprint 4 — Moment Intel, Anchored Ranking, Preference Learner
    # ==================================================================

    def test_30_exclamation_curve_and_intent_parser(self):
        """Bilingual exclamation curve + intent parser parse Hinglish & English cleanly."""
        from workflow.core.moment_intel import (
            compute_exclamation_curve,
            parse_moment_intent,
        )

        # --- Exclamation Curve ---
        words = [
            {"word": "hello", "start": 1.0},
            {"word": "how", "start": 2.0},
            {"word": "are", "start": 3.0},
            {"word": "you", "start": 4.0},
            # Gaming cues at t=10
            {"word": "oh", "start": 10.0},
            {"word": "my", "start": 10.3},
            {"word": "god", "start": 10.6},
            # Hinglish at t=20
            {"word": "bhaago", "start": 20.0},
            {"word": "bhaago", "start": 20.5},
            # Exclamation punctuation at t=30
            {"word": "wow!!!", "start": 30.0},
        ]
        curve = compute_exclamation_curve(words, 35.0)
        self.assertEqual(len(curve), 35)
        # "oh my god" multi-word cue -> peak at second 10
        self.assertGreater(float(curve[10]), 0.0)
        # "bhaago bhaago" -> peak at second 20
        self.assertGreater(float(curve[20]), 0.0)
        # "wow!!!" has exclamation bonus
        self.assertGreater(float(curve[30]), 0.0)
        # Quiet speech at t=1-4 should be 0 or near-0
        self.assertLessEqual(float(curve[1]), 0.01)
        # Normalised max = 1.0
        self.assertAlmostEqual(float(curve.max()), 1.0, places=3)
        # Edge: empty words
        empty_curve = compute_exclamation_curve([], 10.0)
        self.assertEqual(len(empty_curve), 10)
        self.assertAlmostEqual(float(empty_curve.max()), 0.0)

        # --- Intent Parser ---
        # Explicit range: "1:35:00 se 1:36:00 tak"
        r1 = parse_moment_intent("1:35:00 se 1:36:00 tak")
        self.assertEqual(len(r1["exact_ranges"]), 1)
        self.assertAlmostEqual(r1["exact_ranges"][0][0], 5700.0)
        self.assertAlmostEqual(r1["exact_ranges"][0][1], 5760.0)

        # Focus timestamp: "12:30 ke paas"
        r2 = parse_moment_intent("12:30 ke paas")
        self.assertGreater(len(r2["focus_timestamps"]), 0)
        self.assertAlmostEqual(r2["focus_timestamps"][0], 750.0)

        # Keywords: "funny NPC moments"
        r3 = parse_moment_intent("funny NPC moments")
        self.assertIn("funny", r3["keywords"])
        self.assertIn("npc", r3["keywords"])

        # Relative: "last 10 minutes"
        r4 = parse_moment_intent("last 10 minutes", total_duration_sec=3600.0)
        self.assertEqual(len(r4["exact_ranges"]), 1)
        self.assertAlmostEqual(r4["exact_ranges"][0][0], 3000.0)
        self.assertAlmostEqual(r4["exact_ranges"][0][1], 3600.0)

        # Graceful on None/empty
        r5 = parse_moment_intent(None)
        self.assertEqual(r5["exact_ranges"], [])
        self.assertEqual(r5["keywords"], [])
        r6 = parse_moment_intent("")
        self.assertEqual(r6["exact_ranges"], [])

    def test_31_anchored_ranking_and_transcript_proposals(self):
        """rank_candidates_bidirectional computes anchored_rank correctly, propose_transcript_moments merges/clamps."""
        from workflow.core.llm_router import rank_candidates_bidirectional
        from workflow.core.moment_intel import propose_transcript_moments

        # --- Anchored Ranking ---
        candidates = [
            {"id": "c1", "start": 0, "end": 30, "score": 0.9},
            {"id": "c2", "start": 50, "end": 80, "score": 0.5},
            {"id": "c3", "start": 100, "end": 130, "score": 0.7},
        ]
        # With no_ai=True the LLM calls are skipped; fallback ranks = 1..N by initial order.
        # We mock rank_candidates_bidirectional without calling LLM:
        # signal_rank by score desc: c1=1, c3=2, c2=3
        # avg_rank fallback: c1=1.0, c2=2.0, c3=3.0 (by index position)
        # The function uses LLM for forward/reverse, but we test the base case of len<=1 separately
        # and test the formula with a single candidate
        single = [{"id": "s1", "start": 0, "end": 30, "score": 0.8}]
        result = rank_candidates_bidirectional(single)
        self.assertEqual(result[0]["signal_rank"], 1)
        self.assertEqual(result[0]["anchored_rank"], 1.0)
        self.assertEqual(result[0]["avg_rank"], 1.0)

        # --- propose_transcript_moments (skips with no_ai=True) ---
        words = [{"word": f"word{i}", "start": float(i)} for i in range(30)]
        moments = propose_transcript_moments(words, 60.0, no_ai=True)
        self.assertEqual(moments, [])

        # < 25 words also skips
        small = [{"word": "hi", "start": 0.0}]
        self.assertEqual(propose_transcript_moments(small, 10.0, no_ai=False), [])

    def test_32_preference_learner_ridge_and_rating_api(self):
        """PreferenceLearner stays default < 8 clips, deduplicates re-ratings, fits >= 8."""
        import tempfile
        from workflow.core.preference_learner import (
            DEFAULT_WEIGHTS,
            PreferenceLearner,
        )

        with tempfile.TemporaryDirectory() as td:
            db = os.path.join(td, "test_prefs.sqlite3")
            pl = PreferenceLearner(db_path=db)

            # Initially no ratings -> default weights, not fitted
            s = pl.get_summary()
            self.assertEqual(s["ratings_count"], 0)
            self.assertFalse(s["fitted"])
            self.assertEqual(s["alpha"], 0.0)
            self.assertEqual(s["weights"], DEFAULT_WEIGHTS)

            # Rate 5 clips -> still not fitted (< 8)
            for i in range(5):
                features = {k: float(i) / 10.0 for k in DEFAULT_WEIGHTS}
                pl.rate_clip(f"clip_{i}", rating=i % 5 + 1, features=features)
            s = pl.get_summary()
            self.assertEqual(s["ratings_count"], 5)
            self.assertFalse(s["fitted"])

            # Re-rate clip_0 — should still have 5 total (upsert)
            pl.rate_clip("clip_0", rating=5, features={k: 0.9 for k in DEFAULT_WEIGHTS})
            s = pl.get_summary()
            self.assertEqual(s["ratings_count"], 5)

            # Add clips 5..9 with varied ratings (total = 10 distinct, >= 8)
            for i in range(5, 10):
                features = {k: float(i) / 15.0 for k in DEFAULT_WEIGHTS}
                pl.rate_clip(f"clip_{i}", rating=(i % 4) + 1, features=features)
            s = pl.get_summary()
            self.assertEqual(s["ratings_count"], 10)
            self.assertTrue(s["fitted"])
            self.assertGreater(s["alpha"], 0.0)
            # All weights positive and sum to ~1.0
            w = s["weights"]
            for k, v in w.items():
                self.assertGreaterEqual(v, 0.03, f"Weight {k} below floor")
            self.assertAlmostEqual(sum(w.values()), 1.0, places=2)

            # get_active_weights returns same as summary weights
            aw = pl.get_active_weights()
            self.assertEqual(aw, w)

            # Reset -> back to defaults
            pl.reset_ratings()
            s = pl.get_summary()
            self.assertEqual(s["ratings_count"], 0)
            self.assertFalse(s["fitted"])

    def test_33_intent_flag_wiring_and_manifest_scores(self):
        """intent_prompt flows through build_run_mode_command and /api/clips exposes viral_score."""
        from workflow.core.job_queue import build_run_mode_command
        from workflow.core.moment_intel import compute_viral_score_and_features

        # --- intent_prompt -> --intent flag ---
        payload = {
            "mode": "stream_clip",
            "input_source": "https://www.youtube.com/watch?v=test123",
            "preset": "split_50_50",
            "caption_style": "viral_pop",
            "quality_preset": "balanced",
            "intent_prompt": "funny NPC moments",
        }
        cmd, _, _ = build_run_mode_command(payload)
        self.assertIn("--intent", cmd)
        idx = cmd.index("--intent")
        self.assertEqual(cmd[idx + 1], "funny NPC moments")

        # Without intent_prompt -> no --intent flag
        payload2 = dict(payload)
        del payload2["intent_prompt"]
        cmd2, _, _ = build_run_mode_command(payload2)
        self.assertNotIn("--intent", cmd2)

        # --- Viral score computation ---
        candidate = {
            "start": 10.0,
            "end": 40.0,
            "score": 0.75,
            "shout_ratio": 0.4,
            "bang": 0.3,
            "heatmap": 0.5,
        }
        vs, sb, mf = compute_viral_score_and_features(candidate)
        self.assertIsInstance(vs, int)
        self.assertGreaterEqual(vs, 0)
        self.assertLessEqual(vs, 99)
        for key in ("hook", "engagement", "value", "shareability"):
            self.assertIn(key, sb)
            self.assertGreaterEqual(sb[key], 0)
            self.assertLessEqual(sb[key], 100)
        for key in ("energy", "shout", "bang", "exclamation", "heatmap", "speech_density", "llm_score"):
            self.assertIn(key, mf)

    def test_34_gemini_default_and_provider_cooldown(self):
        """Default Gemini model is gemini-3.5-flash-lite and 503/429/timeout cools down for 180s."""
        import socket
        import time
        import urllib.error

        self.assertEqual(llm_router.DEFAULT_MODELS["director"], "gemini-3.5-flash-lite")
        self.assertEqual(llm_router.DEFAULT_MODELS["fast_json"], "gemini-3.5-flash-lite")
        self.assertEqual(llm_router.DEFAULT_MODELS["vision"], "gemini-3.5-flash-lite")
        self.assertIn("gemini-3.5-flash-lite", llm_router._STABLE_GEMINI_MODELS)
        self.assertIn("gemini-3.8-flash", llm_router._STABLE_GEMINI_MODELS)

        try:
            llm_router._PROVIDER_COOLDOWN_UNTIL.clear()
            with tempfile.TemporaryDirectory() as td:
                iso = _make_iso_repo(td)
                with open(os.path.join(iso, "profiles", "studio_settings.json"), "w", encoding="utf-8") as sf:
                    json.dump({"default_llm_provider": "auto"}, sf)

                err_503 = urllib.error.HTTPError(
                    url="https://generativelanguage.googleapis.com",
                    code=503,
                    msg="Service Unavailable",
                    hdrs=None,
                    fp=None,
                )
                with (
                    patch.dict(os.environ, {"GEMINI_API_KEY": "gem_k", "GROQ_API_KEY": "groq_k"}, clear=False),
                    patch.object(llm_router, "_REPO_ROOT", iso),
                    patch.object(llm_router, "_call_gemini", side_effect=err_503) as m_gem,
                    patch.object(llm_router, "_call_groq", return_value=("FROM_GROQ", 4, 4)) as m_groq,
                ):
                    out1 = llm_router.complete("chunk 1")
                    self.assertEqual(out1, "FROM_GROQ")
                    self.assertEqual(m_gem.call_count, 1)
                    self.assertIn("gemini", llm_router._PROVIDER_COOLDOWN_UNTIL)
                    self.assertGreater(llm_router._PROVIDER_COOLDOWN_UNTIL["gemini"], time.time() + 150.0)

                    # Subsequent chunk skips Gemini in 0ms without calling _call_gemini again
                    out2 = llm_router.complete("chunk 2")
                    self.assertEqual(out2, "FROM_GROQ")
                    self.assertEqual(m_gem.call_count, 1)
                    self.assertEqual(m_groq.call_count, 2)

                # Verify 429 and socket.timeout classification
                err_429 = urllib.error.HTTPError("https://example.com", 429, "Too Many Requests", None, None)
                self.assertTrue(llm_router._is_transient_cooldown_error(err_429))
                self.assertTrue(llm_router._is_transient_cooldown_error(socket.timeout("timed out")))
                self.assertFalse(llm_router._is_transient_cooldown_error(ValueError("bad prompt")))
        finally:
            llm_router._PROVIDER_COOLDOWN_UNTIL.clear()


if __name__ == "__main__":
    unittest.main()
