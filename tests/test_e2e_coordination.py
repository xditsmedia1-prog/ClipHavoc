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
import workflow.run_mode as run_mode  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
