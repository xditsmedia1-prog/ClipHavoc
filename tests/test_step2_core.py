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


if __name__ == "__main__":
    unittest.main()
