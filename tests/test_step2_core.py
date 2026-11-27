"""
tests/test_step2_core.py

Clean-room verification suite for Step 2 Core Engine Hardening:
  a) 5-layer Hinglish captions: ENAPISI/PULISA/JASANA/RIYALISTIKA/EMBULEMSAJ,
     पुलिसवाले, KEEP_HINDI, nukta decomposition, and '|' / '[Music]' / '[Applause]' sanitization.
  b) All 6 AI caption-repair validators (timestamp lock + number merge, Devanagari reject,
     semantic rewrite reject, Title Case undo, echoed index strip vs spoken '1.', skipped-word alignment & fallback).
  c) snap_clean_end never cuts on hanging connectors ('aur', 'matlab', 'toh', 'lekin', 'ki', 'and', 'but', 'so').
  d) facecam_detect rejects static/blank frames with found=False (and detect_facecam_crop returns None).
  e) Game context mapping, anti-hallucination hook gate, audio_dsp heatmap blending, and Whisper cache check.
"""

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from workflow.core.audio_dsp import compute_audio_dsp_epochs, extract_heatmap_curve
from workflow.core.facecam_detect import detect_facecam, detect_facecam_crop
from workflow.core.fast_ingest import (
    LiveStreamRejectedError,
    build_ytdlp_retry_ladder,
    detect_js_runtimes,
    probe_youtube_metadata,
)
from workflow.core.games import detect_game_context
from workflow.core.hinglish_captions import (
    ai_repair_clip_captions,
    apply_glossary,
    process_hinglish_captions,
    sanitize_caption_text,
    snap_clean_end,
    split_precomposed_nukta,
    transliterate_token_to_hinglish,
    trim_leading_dead_air,
    validate_and_apply_ai_repair,
    verify_whisper_model_cache,
)
from workflow.core.llm_router import verify_hook_and_highlights


class TestHinglishCaptions(unittest.TestCase):
    def test_a_devanagari_gate_loanwords_suffixes_and_pipes(self):
        # Pure Latin tokens untouched by Stages (a)-(b)
        self.assertEqual(transliterate_token_to_hinglish("Awesome"), "Awesome")
        self.assertEqual(transliterate_token_to_hinglish("GTA6"), "GTA6")

        # Precomposed nukta decomposition (U+0958..U+095F)
        self.assertEqual(split_precomposed_nukta("\u095e\u094b\u0928"), "\u092b\u093c\u094b\u0928")
        self.assertEqual(split_precomposed_nukta("\u0932\u095c\u0915\u0940"), "\u0932\u0921\u093c\u0915\u0940")

        # Loanword transliteration: Devanagari forms that previously yielded ENAPISI/PULISA/JASANA/RIYALISTIKA/EMBULEMSAJ
        self.assertEqual(transliterate_token_to_hinglish("एनपीसी"), "npc")
        self.assertEqual(transliterate_token_to_hinglish("पुलिस"), "police")
        self.assertEqual(transliterate_token_to_hinglish("जेसन"), "jason")
        self.assertEqual(transliterate_token_to_hinglish("रियलिस्टिक"), "realistic")
        self.assertEqual(transliterate_token_to_hinglish("एम्बुलेंसज"), "ambulances")

        # Suffix stripping on loanwords
        self.assertEqual(transliterate_token_to_hinglish("पुलिसवाले"), "police wale")
        self.assertEqual(transliterate_token_to_hinglish("फ़ोनों"), "phones")

        # KEEP_HINDI protection
        self.assertEqual(transliterate_token_to_hinglish("इन"), "in")
        self.assertEqual(transliterate_token_to_hinglish("बस"), "bas")
        self.assertEqual(transliterate_token_to_hinglish("ना"), "na")
        self.assertEqual(transliterate_token_to_hinglish("पर"), "par")

        # Corrupted Romanized tokens + pipes + [Music]/[Applause] repaired cleanly through full pipeline
        words = [
            {"word": "ENAPISI|", "start": 0.1, "end": 0.4},
            {"word": "PULISA", "start": 0.4, "end": 0.7},
            {"word": "[Music]", "start": 0.7, "end": 0.9},
            {"word": "JASANA", "start": 0.9, "end": 1.2},
            {"word": "RIYALISTIKA", "start": 1.2, "end": 1.6},
            {"word": "EMBULEMSAJ|", "start": 1.6, "end": 2.0},
            {"word": "[Applause]", "start": 2.0, "end": 2.2},
            {"word": "पुलिसवाले", "start": 2.2, "end": 2.6},
        ]
        cleaned = process_hinglish_captions(words, use_ai_repair=True, llm_fn=lambda u, s: {"fixes": {}})
        texts = [w["word"] for w in cleaned]
        self.assertEqual(texts, ["npc", "police", "jason", "realistic", "ambulances", "police wale"])
        for t in texts:
            self.assertNotIn("|", t)
            self.assertNotIn("[Music]", t)
            self.assertNotIn("[Applause]", t)

        # Extra space stripping
        self.assertEqual(sanitize_caption_text("bhai |  [Music]  kya   [Applause]  hai "), "bhai kya hai")

    def test_b_all_6_ai_repair_validators(self):
        base = [
            {"word": "ek", "start": 0.10, "end": 0.40},
            {"word": "gaadi", "start": 0.40, "end": 0.80},
            {"word": "mein", "start": 0.80, "end": 1.10},
            {"word": "twenty", "start": 1.10, "end": 1.40},
            {"word": "five", "start": 1.40, "end": 1.70},
            {"word": "1.", "start": 1.70, "end": 2.00},
            {"word": "bhai", "start": 2.00, "end": 2.30},
        ]

        # Test Validators 1 (number merge without downstream shift), 2 (Devanagari reject),
        # 3 (semantic rewrite reject), 4 (title-case undo), 5 (echoed index strip vs spoken '1.')
        llm_resp = {
            "fixes": {
                "0": "0: Ek",          # Validator 5: strips '0: ' -> 'Ek', Validator 4: undoes blanket Title Case
                "1": "Vehicle",        # Validator 3: semantic rewrite of Hindi 'gaadi' -> REJECTED -> 'gaadi'
                "2": "में",            # Validator 2: Devanagari in output -> REJECTED -> 'mein'
                "3": "25",             # Validator 1: merged number start
                "4": "",               # Validator 1: merged second token -> dropped, end merged into idx 3
                "5": "1.",             # Validator 5: spoken number '1.' MUST be preserved!
                "6": "Bhai",           # Validator 4: Title Case
            }
        }
        res = validate_and_apply_ai_repair(base, llm_resp)
        self.assertEqual(len(res), 6)
        self.assertEqual(res[0]["word"].lower(), "ek")
        self.assertEqual(res[1]["word"], "gaadi")
        self.assertEqual(res[2]["word"], "mein")
        self.assertEqual(res[3]["word"], "25")
        self.assertEqual(res[3]["start"], 1.10)
        self.assertEqual(res[3]["end"], 1.70)
        # Downstream timestamps strictly locked!
        self.assertEqual(res[4]["word"], "1.")
        self.assertEqual(res[4]["start"], 1.70)
        self.assertEqual(res[4]["end"], 2.00)
        self.assertEqual(res[5]["start"], 2.00)
        self.assertEqual(res[5]["end"], 2.30)

        # Validator 4: blanket Title Case undo across lowercase sentence
        tc_base = [
            {"word": "yeh", "start": 0.0, "end": 0.2},
            {"word": "kya", "start": 0.2, "end": 0.4},
            {"word": "kar", "start": 0.4, "end": 0.6},
            {"word": "diya", "start": 0.6, "end": 0.8},
        ]
        tc_res = validate_and_apply_ai_repair(tc_base, ["Yeh", "Kya", "Kar", "Diya"])
        self.assertEqual([w["word"] for w in tc_res], ["yeh", "kya", "kar", "diya"])

        # Validator 6: Skipped word re-alignment & fallback on severe length mismatch / timeout
        skipped_res = validate_and_apply_ai_repair(
            tc_base,
            ["yeh", "kar", "diya"],  # skipped 'kya'
        )
        self.assertEqual([w["word"] for w in skipped_res], ["yeh", "kya", "kar", "diya"])
        self.assertEqual([w["start"] for w in skipped_res], [0.0, 0.2, 0.4, 0.6])

        # Severe length mismatch -> fallback to base
        mismatch_res = validate_and_apply_ai_repair(tc_base, ["onlyone"])
        self.assertEqual([w["word"] for w in mismatch_res], ["yeh", "kya", "kar", "diya"])

        # Timeout / exception fallback in ai_repair_clip_captions
        def _boom(u, s):
            raise TimeoutError("simulated timeout")

        fallback_res = ai_repair_clip_captions(tc_base, llm_fn=_boom, no_ai=False)
        self.assertEqual([w["word"] for w in fallback_res], ["yeh", "kya", "kar", "diya"])

    def test_c_snap_clean_end_and_dead_air(self):
        words = [
            {"word": "bhai", "start": 3.0, "end": 3.3},
            {"word": "maine", "start": 3.3, "end": 3.7},
            {"word": "police", "start": 3.7, "end": 4.1},
            {"word": "dekha", "start": 4.1, "end": 4.5},
            {"word": "aur", "start": 4.5, "end": 4.8},
            {"word": "wo", "start": 4.85, "end": 5.1},
            {"word": "matlab", "start": 5.1, "end": 5.4},
            {"word": "bhag", "start": 5.45, "end": 5.8},
            {"word": "gaya!", "start": 5.8, "end": 6.2},
            {"word": "toh", "start": 6.8, "end": 7.1},
            {"word": "ab", "start": 7.15, "end": 7.4},
            {"word": "kya.", "start": 7.4, "end": 7.8},
        ]
        # Target end lands right on 'aur' (4.8s) -> must extend cleanly to 'gaya!' (~6.35s)
        snapped_1 = snap_clean_end(words, target_end_sec=4.8, max_extend=8.0)
        self.assertGreaterEqual(snapped_1, 6.2)
        self.assertLess(snapped_1, 6.8)

        # Target end lands right on 'matlab' (5.4s) -> must NOT cut on 'matlab'
        snapped_2 = snap_clean_end(words, target_end_sec=5.4, max_extend=8.0)
        self.assertGreaterEqual(snapped_2, 6.2)

        # Target end lands on 'toh' (7.1s) -> must extend to 'kya.' (~7.95s)
        snapped_3 = snap_clean_end(words, target_end_sec=7.1, max_extend=8.0)
        self.assertGreaterEqual(snapped_3, 7.8)

        # If target_end_sec lands on trailing connector with max_extend=0, steps backward
        snapped_back = snap_clean_end(words[:5], target_end_sec=4.8, max_extend=0.0)
        self.assertLessEqual(snapped_back, 4.7)

        # Leading dead air trim (> 2.5s)
        trimmed, offset = trim_leading_dead_air(words, max_leading_dead_air=2.5)
        self.assertGreater(offset, 2.5)
        self.assertLess(trimmed[0]["start"], 0.5)

    def test_d_facecam_detect_rejects_static_and_blank_frames(self):
        # 14 identical blank frames -> found: False
        blank_frames = [np.zeros((360, 640, 3), dtype=np.uint8) for _ in range(14)]
        res_blank = detect_facecam(frames=blank_frames)
        self.assertFalse(res_blank["found"])
        self.assertIsNone(res_blank["crop"])
        self.assertIsNone(detect_facecam_crop(frames=blank_frames))

        # 14 identical static frames with a white square (static logo/avatar) -> std == 0.0 -> rejected
        static_frame = np.zeros((360, 640, 3), dtype=np.uint8)
        static_frame[10:120, 480:630] = (255, 255, 255)
        static_frames = [static_frame.copy() for _ in range(14)]
        res_static = detect_facecam(frames=static_frames)
        self.assertFalse(res_static["found"])
        self.assertFalse(res_static["is_live"])
        self.assertLess(res_static["temporal_std"], 0.35)

    def test_e_games_hook_gate_dsp_ingest_and_whisper_cache(self):
        # Game context detection
        ctx_gta = detect_game_context("Mythpat Plays GTA 6 Vice City!")
        self.assertEqual(ctx_gta.canonical_name, "GTA 6")
        self.assertIn("#GTA6", ctx_gta.hashtags)

        ctx_bgmi = detect_game_context("1v4 Clutch in BGMI Erangel")
        self.assertEqual(ctx_bgmi.canonical_name, "BGMI")
        self.assertIn("#BGMI", ctx_bgmi.hashtags)

        # Anti-hallucination hook gate
        clip_words = [
            {"word": "भाई", "start": 0.1, "end": 0.4},
            {"word": "पुलिस", "start": 0.4, "end": 0.8},
            {"word": "आ", "start": 0.8, "end": 1.0},
            {"word": "गई", "start": 1.0, "end": 1.3},
        ]
        bad_gate = verify_hook_and_highlights(
            hook="50 POLICE CARS SURROUNDED HIM",
            evidence="50 cars chased him",
            highlight_words=["police", "helicopter", "bhai"],
            clip_words=clip_words,
        )
        self.assertFalse(bad_gate["verified"])
        self.assertTrue(bad_gate["used_fallback"])
        # Only actually spoken words survive highlight_words filter
        self.assertEqual(bad_gate["highlight_words"], ["police", "bhai"])

        good_gate = verify_hook_and_highlights(
            hook="BHAI POLICE AA GAYI!",
            evidence="bhai police",
            highlight_words=["police", "fakeword"],
            clip_words=clip_words,
        )
        self.assertTrue(good_gate["verified"])
        self.assertEqual(good_gate["highlight_words"], ["police"])

        # Audio DSP heatmap blending
        sr = 8000
        pcm = np.random.default_rng(42).normal(0, 0.05, size=sr * 10).astype(np.float32)
        hm = [{"start_time": 4.0, "end_time": 6.0, "value": 1.0}]
        curve = extract_heatmap_curve(hm, 10)
        self.assertEqual(curve[4], 1.0)
        self.assertEqual(curve[0], 0.0)
        epochs = compute_audio_dsp_epochs(pcm, heatmap_data=hm)
        self.assertIn("heatmap", epochs)
        self.assertEqual(len(epochs["composite_score"]), 10)

        # Whisper half-downloaded cache guard
        with tempfile.TemporaryDirectory() as tmpdir:
            snap = os.path.join(tmpdir, "models--Systran--faster-whisper-large-v3", "snapshots", "abc")
            os.makedirs(snap, exist_ok=True)
            with open(os.path.join(snap, "config.json"), "w", encoding="utf-8") as f:
                f.write("{}")
            # Missing model.bin -> must report False (not hang)
            ok, _, _ = verify_whisper_model_cache("large-v3", cache_dir=tmpdir)
            self.assertFalse(ok)

        # yt-dlp retry ladder & live stream rejection
        ladder = build_ytdlp_retry_ladder(cookies_path="__nonexistent__")
        names = [n for n, _ in ladder]
        self.assertEqual(names, ["default", "tv+web_safari", "ios", "mweb"])
        self.assertIsInstance(detect_js_runtimes(), list)

        with patch("workflow.core.fast_ingest.run_ytdlp_resilient") as mock_run:
            mock_run.return_value = (0, '{"id":"abc","title":"Live Stream","is_live":true}', "", "default")
            with self.assertRaises(LiveStreamRejectedError):
                probe_youtube_metadata("https://www.youtube.com/watch?v=dQw4w9WgXcQ", reject_live=True)

        # Stage (c) glossary timestamp lock
        gl_words = [
            {"word": "white", "start": 1.0, "end": 1.4},
            {"word": "city", "start": 1.4, "end": 1.8},
        ]
        gl_out = apply_glossary(gl_words)
        self.assertEqual([w["word"] for w in gl_out], ["Vice", "City"])
        self.assertEqual(gl_out[0]["start"], 1.0)
        self.assertEqual(gl_out[1]["end"], 1.8)

    def test_f_export_srt_and_cross_platform_npx(self):
        from unittest.mock import MagicMock
        from workflow.core.hinglish_captions import export_srt, format_srt_timestamp
        from workflow import remotion_bridge

        self.assertEqual(format_srt_timestamp(0.0), "00:00:00,000")
        self.assertEqual(format_srt_timestamp(65.125), "00:01:05,125")

        words = [
            {"word": "Bhai|", "start": 0.10, "end": 0.45},
            {"text": "kya", "start": 0.45, "end": 0.80},
            {"word": "scene.", "start": 0.80, "end": 1.25},
            {"text": "Police", "start": 2.50, "end": 2.95},
            {"word": "aa", "start": 2.95, "end": 3.20},
            {"text": "gayi!", "start": 3.20, "end": 3.70},
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            srt_path = os.path.join(tmpdir, "clip_01.srt")
            out_path = export_srt(words, srt_path)
            self.assertEqual(out_path, srt_path)
            self.assertTrue(os.path.isfile(srt_path))
            with open(srt_path, "r", encoding="utf-8") as f:
                content = f.read()
            self.assertIn("1\n00:00:00,100 --> 00:00:01,250\nBhai kya scene.", content)
            self.assertIn("2\n00:00:02,500 --> 00:00:03,700\nPolice aa gayi!", content)
            self.assertNotIn("|", content)

            # Cross-platform npx resolution & shell=False enforcement
            with patch("workflow.remotion_bridge.os.name", "posix"), patch(
                "workflow.remotion_bridge.shutil.which", side_effect=lambda name: "/usr/local/bin/npx" if name == "npx" else None
            ):
                self.assertEqual(remotion_bridge.resolve_npx_executable(), "/usr/local/bin/npx")

            with patch("workflow.remotion_bridge.os.name", "nt"), patch(
                "workflow.remotion_bridge.shutil.which", side_effect=lambda name: r"C:\nodejs\npx.cmd" if name == "npx.cmd" else None
            ):
                self.assertEqual(remotion_bridge.resolve_npx_executable(), r"C:\nodejs\npx.cmd")

            manifest_path = os.path.join(tmpdir, "manifest.json")
            out_mp4 = os.path.join(tmpdir, "out.mp4")
            out_jpg = os.path.join(tmpdir, "sheet.jpg")
            with open(manifest_path, "w", encoding="utf-8") as f:
                f.write('{"showSafeZones": false}')

            class _DummyProc:
                stdout = iter(["rendered 1/1\n"])
                returncode = 0

                def wait(self, timeout=None):
                    return 0

                def kill(self):
                    pass

            with patch("workflow.remotion_bridge.os.name", "posix"), patch(
                "workflow.remotion_bridge.shutil.which", return_value="/usr/bin/npx"
            ), patch("workflow.remotion_bridge.subprocess.Popen", return_value=_DummyProc()) as mock_popen, patch(
                "workflow.remotion_bridge.subprocess.run",
                return_value=MagicMock(returncode=0, stdout="ok"),
            ) as mock_run:
                with open(out_mp4, "wb") as f:
                    f.write(b"fake")
                with open(out_jpg, "wb") as f:
                    f.write(b"fake")
                remotion_bridge.render_with_remotion(manifest_path, out_mp4)
                popen_args, popen_kwargs = mock_popen.call_args
                self.assertEqual(popen_args[0][0], "/usr/bin/npx")
                self.assertEqual(popen_args[0][1:3], ["remotion", "render"])
                self.assertFalse(popen_kwargs.get("shell"))
                self.assertEqual(popen_kwargs["env"]["NODE_OPTIONS"], "--max-old-space-size=8192")

                remotion_bridge.render_still_review_sheet(manifest_path, out_jpg)
                run_args, run_kwargs = mock_run.call_args
                self.assertEqual(run_args[0][0], "/usr/bin/npx")
                self.assertEqual(run_args[0][1:3], ["remotion", "still"])
                self.assertFalse(run_kwargs.get("shell"))

    def test_g_auto_language_detection_and_dual_routing(self):
        import types as _types
        from unittest.mock import MagicMock
        import workflow.core.hinglish_captions as hc
        from workflow.core.llm_router import generate_verified_hook

        # (d) Explicit overrides bypass auto-detection & never load Whisper
        with patch.object(hc, "_instantiate_whisper_model") as mock_inst:
            r_en = hc.detect_spoken_route("unused.wav", explicit_language="en")
            r_hi = hc.detect_spoken_route("unused.wav", explicit_language="hinglish")
            self.assertEqual(r_en["route"], "english")
            self.assertEqual(r_en["detected_language"], "en")
            self.assertTrue(r_en["explicit"])
            self.assertEqual(r_hi["route"], "hinglish")
            self.assertEqual(r_hi["detected_language"], "hi")
            self.assertTrue(r_hi["explicit"])
            mock_inst.assert_not_called()

        # (a) & (b) Auto-detect with mocked load_audio_pcm (zero PyAV dependency) & WhisperModel.detect_language
        class _ProbeModel:
            def __init__(self, lang, conf, probs):
                self._res = (lang, conf, probs)
                self.vad_calls = []

            def detect_language(self, audio, **kwargs):
                self.vad_calls.append(kwargs)
                return self._res

        pcm_calls = []

        def _fake_load_audio_pcm(path, sample_rate=16000, **_kw):
            pcm_calls.append((path, sample_rate))
            return np.zeros(sample_rate, dtype=np.float32)

        release_calls = []

        def _fake_release(m):
            release_calls.append(m)

        # HF models--owner--repo cache lookup in verify_whisper_model_cache
        with tempfile.TemporaryDirectory() as hf_tmp:
            snap_dir = os.path.join(hf_tmp, "models--abhayhadez--anchor-hinglish-apex-ct2", "snapshots", "rev123")
            os.makedirs(snap_dir, exist_ok=True)
            with open(os.path.join(snap_dir, "config.json"), "w", encoding="utf-8") as f:
                f.write('{"model_type": "whisper", "test": true}')
            with open(os.path.join(snap_dir, "tokenizer.json"), "w", encoding="utf-8") as f:
                f.write('{"version": "1.0"}')
            with open(os.path.join(snap_dir, "model.bin"), "wb") as f:
                f.write(b"\x00" * 1_100_000)
            ok_hf, snap_hf, _ = hc.verify_whisper_model_cache("abhayhadez/anchor-hinglish-apex-ct2", cache_dir=hf_tmp)
            self.assertTrue(ok_hf)
            self.assertEqual(snap_hf, snap_dir)

        # (a) High English / low Indic -> 'english' via load_audio_pcm
        probe_en = _ProbeModel("en", 0.88, [("en", 0.88), ("hi", 0.03), ("ur", 0.02)])
        with (
            patch("workflow.media_utils.load_audio_pcm", side_effect=_fake_load_audio_pcm),
            patch.object(hc, "_resolve_whisper_model_source", return_value=("tiny", "tiny", None, True)),
            patch.object(hc, "_instantiate_whisper_model", return_value=probe_en),
            patch.object(hc, "_release_whisper_model", side_effect=_fake_release),
        ):
            out_en = hc.detect_spoken_route("clip_en.wav", explicit_language="auto", metadata_hint="GTA 6 Funny Moment")
            self.assertEqual(out_en["route"], "english")
            self.assertEqual(out_en["detected_language"], "en")
            self.assertGreaterEqual(out_en["en_prob"], 0.70)
            self.assertLess(out_en["indic_prob"], 0.15)
            self.assertTrue(probe_en.vad_calls[0]["vad_filter"])
            self.assertEqual(probe_en.vad_calls[0]["language_detection_segments"], 3)
            self.assertEqual(pcm_calls[0], ("clip_en.wav", 16000))
            self.assertEqual(len(release_calls), 1)

            # Devanagari in metadata_hint forces hinglish even when en >= 0.70
            out_hint = hc.detect_spoken_route("clip_en.wav", explicit_language="auto", metadata_hint="भाई पुलिस")
            self.assertEqual(out_hint["route"], "hinglish")

        # (b1) Urdu top_lang -> 'hinglish'
        probe_ur = _ProbeModel("ur", 0.62, [("ur", 0.62), ("en", 0.30)])
        with (
            patch("workflow.media_utils.load_audio_pcm", side_effect=_fake_load_audio_pcm),
            patch.object(hc, "_resolve_whisper_model_source", return_value=("tiny", "tiny", None, True)),
            patch.object(hc, "_instantiate_whisper_model", return_value=probe_ur),
            patch.object(hc, "_release_whisper_model", side_effect=_fake_release),
        ):
            out_ur = hc.detect_spoken_route("clip_ur.wav", explicit_language="auto")
            self.assertEqual(out_ur["route"], "hinglish")
            self.assertEqual(out_ur["detected_language"], "ur")

        # (b2) Code-switched en=0.65, hi=0.22 -> indic_prob >= 0.15 -> 'hinglish'
        probe_cs = _ProbeModel("en", 0.65, [("en", 0.65), ("hi", 0.22), ("ur", 0.01)])
        with (
            patch("workflow.media_utils.load_audio_pcm", side_effect=_fake_load_audio_pcm),
            patch.object(hc, "_resolve_whisper_model_source", return_value=("tiny", "tiny", None, True)),
            patch.object(hc, "_instantiate_whisper_model", return_value=probe_cs),
            patch.object(hc, "_release_whisper_model", side_effect=_fake_release),
        ):
            out_cs = hc.detect_spoken_route("clip_cs.wav", explicit_language="auto")
            self.assertEqual(out_cs["route"], "hinglish")
            self.assertAlmostEqual(out_cs["indic_prob"], 0.23, places=2)

        # (c) Dual routing behavior: english skips Devanagari transliteration; hinglish runs it
        mixed_words = [
            {"word": "पुलिस", "start": 0.1, "end": 0.4},
            {"word": "white", "start": 0.4, "end": 0.8},
            {"word": "city", "start": 0.8, "end": 1.1},
        ]
        # Pure Latin tokens bypass transliterate_token_to_hinglish on both english & skip_translit=True
        with patch.object(hc, "transliterate_token_to_hinglish", side_effect=AssertionError("must not call translit")) as _:
            eng_out = hc.process_hinglish_captions(
                [{"word": "white", "start": 0.1, "end": 0.4}, {"word": "city", "start": 0.4, "end": 0.8}, {"word": "enapisi|", "start": 0.8, "end": 1.1}],
                route="english",
            )
            self.assertEqual([w["word"] for w in eng_out], ["Vice", "City", "enapisi"])

            # Direct-Hinglish model bypasses layers (a)-(b) on Latin tokens while still applying glossary + AI repair
            dh_prompts = []
            def _dh_llm(up, sp):
                dh_prompts.append(sp)
                return {"fixes": {"2": "npc"}}

            dh_out = hc.process_hinglish_captions(
                [{"word": "white", "start": 0.1, "end": 0.4}, {"word": "city", "start": 0.4, "end": 0.8}, {"word": "enapisi|", "start": 0.8, "end": 1.1}],
                route="hinglish",
                skip_translit=True,
                use_ai_repair=True,
                llm_fn=_dh_llm,
            )
            self.assertEqual([w["word"] for w in dh_out], ["Vice", "City", "npc"])
            self.assertIn("Hinglish", dh_prompts[0])

        # With skip_translit=True, only individual tokens containing stray Devanagari run Stages (a)-(b)
        stray_out = hc.process_hinglish_captions(mixed_words, route="hinglish", skip_translit=True)
        self.assertEqual([w["word"] for w in stray_out], ["police", "Vice", "City"])

        # Standard hinglish runs full 5-layer pipeline including Devanagari transliteration
        hi_out = hc.process_hinglish_captions(mixed_words, route="hinglish")
        self.assertEqual([w["word"] for w in hi_out], ["police", "Vice", "City"])

        # English vs Hinglish snap_clean_end connector behavior
        eng_conn_words = [
            {"word": "watch", "start": 0.0, "end": 0.5},
            {"word": "toh", "start": 0.6, "end": 1.0},  # 'toh' is NOT an English connector
            {"word": "and", "start": 1.6, "end": 2.0},  # 'and' IS an English connector
            {"word": "win!", "start": 2.1, "end": 2.6},
        ]
        # At t=0.9s ('toh', followed by 0.6s gap), English stops cleanly instead of treating 'toh' as Hindi connector
        self.assertLess(hc.snap_clean_end(eng_conn_words, 0.9, max_extend=5.0, route="english"), 1.5)
        self.assertGreater(hc.snap_clean_end(eng_conn_words, 0.9, max_extend=5.0, route="hinglish"), 2.0)

        # Sequential VRAM release + CLIPHAVOC_HINGLISH_MODEL (compute_type="default", language="en") + persistence
        with tempfile.TemporaryDirectory() as tmpdir:
            events = []
            fake_audio = os.path.join(tmpdir, "vid.wav")
            open(fake_audio, "wb").close()

            class _FakeDirectModel:
                def transcribe(self, _pcm, **kwargs):
                    events.append(("transcribe", kwargs))
                    seg = _types.SimpleNamespace(
                        words=[_types.SimpleNamespace(word="bhai", start=0.1, end=0.4)]
                    )
                    return [seg], _types.SimpleNamespace(language="en")

            def _tracked_inst(src, dl, local_only, compute_type=None):
                events.append(("load", src, compute_type))
                if src == "tiny":
                    return _ProbeModel("hi", 0.92, [("hi", 0.92), ("en", 0.05)])
                return _FakeDirectModel()

            def _tracked_rel(m):
                events.append(("release", type(m).__name__))

            with (
                patch.dict("os.environ", {"CLIPHAVOC_HINGLISH_MODEL": "abhayhadez/anchor-hinglish-apex-ct2"}, clear=False),
                patch.object(hc, "_resolve_whisper_model_source", side_effect=lambda p: (p, p, None, True)),
                patch.object(hc, "_instantiate_whisper_model", side_effect=_tracked_inst),
                patch.object(hc, "_release_whisper_model", side_effect=_tracked_rel),
                patch("workflow.media_utils.load_audio_pcm", side_effect=_fake_load_audio_pcm),
            ):
                tw = hc.transcribe_with_cache(fake_audio, video_id="vid_dh", preferred_model="small", tmp_root=tmpdir, language="auto")
                self.assertEqual([w["word"] for w in tw], ["bhai"])
                # Strictly: load tiny -> release tiny -> load direct model (default) -> transcribe(en) -> release
                self.assertEqual(events[0], ("load", "tiny", None))
                self.assertEqual(events[1], ("release", "_ProbeModel"))
                self.assertEqual(events[2], ("load", "abhayhadez/anchor-hinglish-apex-ct2", "default"))
                self.assertEqual(events[3][0], "transcribe")
                self.assertEqual(events[3][1]["language"], "en")
                self.assertTrue(events[3][1]["vad_filter"])
                self.assertEqual(events[4], ("release", "_FakeDirectModel"))

                bundle = hc.load_cached_transcript_bundle("vid_dh", tmp_root=tmpdir)
                self.assertEqual(bundle["language_detection"]["route"], "hinglish")
                self.assertEqual(bundle["language_detection"]["detected_language"], "hi")
                self.assertTrue(bundle["language_detection"]["direct_hinglish_model"])

        # Route-aware verified hook prompts
        seen_sys = []
        sample_clip_words = [{"word": "crazy", "start": 0.1, "end": 0.5}, {"word": "shot", "start": 0.5, "end": 0.9}]
        generate_verified_hook(sample_clip_words, llm_fn=lambda u, s: seen_sys.append(("en", s)) or {"hook": "CRAZY SHOT", "evidence": "crazy shot"}, route="english")
        generate_verified_hook(sample_clip_words, llm_fn=lambda u, s: seen_sys.append(("hi", s)) or {"hook": "CRAZY SHOT", "evidence": "crazy shot"}, route="hinglish")
        self.assertIn("native English", seen_sys[0][1])
        self.assertIn("Romanized Hinglish", seen_sys[1][1])


if __name__ == "__main__":
    unittest.main()
