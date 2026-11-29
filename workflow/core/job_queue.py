"""
workflow/core/job_queue.py

Thread-safe SQLite-backed non-blocking Job Queue for ClipHavoc Studio:
  - Backed by SQLite (default: output/tmp/jobs.sqlite3) with WAL mode and atomic
    BEGIN IMMEDIATE job claiming.
  - Strictly 1 heavy render worker (`lane="pipeline"`) at a time so Whisper,
    Qwen3-TTS, and Remotion never collide on an 8 GB VRAM RTX 3050.
  - Independent `lane="reexport"` worker (max 1) so cached single-clip Remotion
    re-exports NEVER block behind a stalled or failed YouTube download.
  - Automatic startup recovery: any stale `running` jobs are marked `interrupted`
    for explicit user Retry.
  - Runs `workflow/run_mode.py` in an unbuffered subprocess (`python -u`) and maps
    stdout telemetry to canonical pipeline stages (`Ingesting` -> `DSP` ->
    `Hinglish` -> `TTS` -> `Remotion`) plus a bounded log tail.
  - Non-blocking `cancel` (immediate on `queued`, async tree termination via
    `taskkill /F /T /PID` on Windows for active `running` subprocesses).
"""

import json
import os
import queue
import re
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

DEFAULT_JOBS_DB_PATH = os.path.join(_REPO_ROOT, "output", "tmp", "jobs.sqlite3")

LANE_PIPELINE = "pipeline"
LANE_REEXPORT = "reexport"
VALID_LANES = (LANE_PIPELINE, LANE_REEXPORT)

CANONICAL_STAGES = (
    "Queued",
    "Ingesting",
    "DSP",
    "Hinglish",
    "TTS",
    "Remotion",
    "Done",
)

TERMINAL_STATUSES = {"completed", "failed", "cancelled", "interrupted"}
_MAX_LOG_TAIL_LINES = 120

GPU_RENDER_SEMAPHORE = threading.Semaphore(1)

DEFAULT_STAGE_TIMEOUTS_SEC: Dict[str, float] = {
    "Ingesting": 600.0,
    "DSP": 600.0,
    "Hinglish": 900.0,
    "TTS": 600.0,
    "Remotion": 1200.0,
}
DEFAULT_JOB_TOTAL_DEADLINE_SEC = 2400.0
DEFAULT_INGEST_STALL_TIMEOUT_SEC = 180.0


def _now() -> float:
    return round(time.time(), 3)


def _terminate_process_tree(proc: Optional[subprocess.Popen], pid: Optional[int]) -> None:
    """Cleanly terminate an active subprocess and its descendants without hanging."""
    target_pid = pid or (proc.pid if proc else None)
    if target_pid:
        if sys.platform == "win32":
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(int(target_pid))],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except Exception:
                pass
        else:
            try:
                os.kill(int(target_pid), 15)
            except Exception:
                pass

    if proc is not None:
        try:
            proc.terminate()
        except Exception:
            pass
        try:
            proc.wait(timeout=2.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def detect_stage_from_line(
    line: str,
    current_stage: str,
    current_progress: float,
) -> Tuple[str, float, Optional[int], Optional[int], str]:
    """
    Parse one unbuffered stdout/stderr line into canonical stage telemetry:
      (stage, progress, frame, total_frames, eta)
    Canonical stages: Ingesting -> DSP -> Hinglish -> TTS -> Remotion -> Done.
    """
    clean = (line or "").strip()
    low = clean.lower()

    frame: Optional[int] = None
    total_frames: Optional[int] = None
    eta = ""

    m_ren = re.search(r"Rendered\s+(\d+)\s*/\s*(\d+)", clean)
    if m_ren:
        frame = int(m_ren.group(1))
        total_frames = max(1, int(m_ren.group(2)))
        m_eta = re.search(r"time remaining:\s*([^,\n]+)", clean, flags=re.IGNORECASE)
        if m_eta:
            eta = m_eta.group(1).strip()
        prog = round(min(0.95, 0.72 + 0.23 * (frame / total_frames)), 4)
        return "Remotion", max(current_progress, prog), frame, total_frames, eta

    # Remotion & Audio Mastering
    if any(
        tok in low
        for tok in (
            "[remotion:",
            "npx.cmd remotion",
            "npx remotion",
            "starting remotion",
            "pre-rendering facecam",
            "master_and_remux",
            "mastering",
            "lufs",
            "[audio qa]",
            "reviewsheet",
        )
    ):
        prog = 0.74
        if "master" in low or "lufs" in low:
            prog = 0.94
        elif "[audio qa]" in low:
            prog = 0.97
        elif "reviewsheet" in low:
            prog = 0.98
        return "Remotion", max(current_progress, prog), None, None, ""

    # TTS Voice Cloning
    if any(
        tok in low
        for tok in (
            "[tts_client",
            "[qwen_worker",
            "voice engine:",
            "synthesiz",
            "voiceover",
            "qwen3-tts",
            "kokoro",
        )
    ):
        return "TTS", max(current_progress, 0.58), None, None, ""

    # Hinglish 5-layer captions & LLM verification
    if any(
        tok in low
        for tok in (
            "[hinglish",
            "whisper",
            "transcrib",
            "caption",
            "glossary",
            "ai_repair",
            "llm_router",
            "verified hook",
            "youtube word captions",
            "loaded cached transcript",
        )
    ):
        return "Hinglish", max(current_progress, 0.44), None, None, ""

    # Audio DSP & Moment Scoring
    if any(
        tok in low
        for tok in (
            "[audio_dsp",
            "dsp",
            "heatmap",
            "epoch",
            "loudness",
            "audio energy",
            "re-ranking",
            "cross-correlation",
            "dead air",
            "pcm",
        )
    ):
        return "DSP", max(current_progress, 0.28), None, None, ""

    # Ingest / Download / Slicing
    if any(
        tok in low
        for tok in (
            "[fast_ingest",
            "ingest",
            "yt-dlp",
            "yt_dlp",
            "probing",
            "downloading",
            "acquiring",
            "slicing",
            "trimming slice",
            "cloning audio",
        )
    ):
        prog = 0.18 if "slic" in low else 0.10
        return "Ingesting", max(current_progress, prog), None, None, ""

    stage_out = current_stage if current_stage in CANONICAL_STAGES else "Ingesting"
    return stage_out, current_progress, None, None, ""


def build_run_mode_command(
    payload: Dict[str, Any],
    repo_root: str = _REPO_ROOT,
    default_job_id: Optional[str] = None,
) -> Tuple[List[str], str, str]:
    """
    Construct an unbuffered `python -u workflow/run_mode.py ...` CLI invocation
    from a Studio job payload.

    Returns (cmd_args, output_dir, output_name).
    """
    mode = str(payload.get("mode") or "stream_clip").strip()
    if mode not in ("stream_clip", "npc_chaos", "faceless_guide", "comparison_split"):
        raise ValueError(f"Unsupported pipeline mode: {mode}")

    input_source = str(payload.get("input_source") or "").strip()
    if not input_source:
        raise ValueError("input_source is required")

    output_dir = str(payload.get("output_dir") or os.path.join(repo_root, "output", "shorts"))
    raw_name = str(payload.get("output_name") or "").strip()
    if raw_name:
        output_name = re.sub(r"[^a-zA-Z0-9_\-]", "_", raw_name)
    else:
        short_id = re.sub(r"[^a-zA-Z0-9_\-]", "", (default_job_id or str(uuid.uuid4())[:8]))[:10]
        output_name = f"clip_{mode}_{short_id}"

    cmd = [
        sys.executable,
        "-u",
        os.path.join(repo_root, "workflow", "run_mode.py"),
        "--mode",
        mode,
        "-i",
        input_source,
        "-o",
        output_dir,
        "--output-name",
        output_name,
    ]

    preset = payload.get("preset") or payload.get("layout_preset")
    if preset:
        preset_norm = "blurred_pillarbox" if preset == "blurred" else str(preset)
        cmd.extend(["--preset", preset_norm])

    style = payload.get("caption_style") or payload.get("style")
    if style:
        cmd.extend(["--style", str(style)])

    if payload.get("streamer"):
        cmd.extend(["--streamer", str(payload["streamer"])])

    if payload.get("hook_text"):
        cmd.extend(["--hook-text", str(payload["hook_text"])])

    if payload.get("game_badge"):
        cmd.extend(["--game-badge", str(payload["game_badge"])])

    if payload.get("watermark") is not None and str(payload.get("watermark")).strip():
        cmd.extend(["--watermark", str(payload["watermark"])])

    if payload.get("start") is not None and str(payload.get("start")) != "":
        cmd.extend(["--start", str(float(payload["start"]))])

    if payload.get("end") is not None and str(payload.get("end")) != "":
        cmd.extend(["--end", str(float(payload["end"]))])

    if payload.get("window_sec") is not None:
        cmd.extend(["--window-sec", str(float(payload["window_sec"]))])

    # comparison_split extras
    if payload.get("clip_b"):
        cmd.extend(["--clip-b", str(payload["clip_b"])])
    if payload.get("start_b") is not None and str(payload.get("start_b")) != "":
        cmd.extend(["--start-b", str(float(payload["start_b"]))])
    if payload.get("end_b") is not None and str(payload.get("end_b")) != "":
        cmd.extend(["--end-b", str(float(payload["end_b"]))])
    if payload.get("label_a"):
        cmd.extend(["--label-a", str(payload["label_a"])])
    if payload.get("label_b"):
        cmd.extend(["--label-b", str(payload["label_b"])])
    if payload.get("audio_source"):
        cmd.extend(["--audio-source", str(payload["audio_source"])])

    # faceless_guide topic
    if payload.get("topic"):
        cmd.extend(["--topic", str(payload["topic"])])

    if payload.get("words_to_avoid"):
        wta = payload["words_to_avoid"]
        if isinstance(wta, list):
            wta = ",".join(str(x).strip() for x in wta if str(x).strip())
        if str(wta).strip():
            cmd.extend(["--words-to-avoid", str(wta)])

    if payload.get("cookies_from_browser") and str(payload["cookies_from_browser"]).lower() != "none":
        cmd.extend(["--cookies-from-browser", str(payload["cookies_from_browser"])])

    # TTS options
    if payload.get("tts_engine"):
        cmd.extend(["--tts-engine", str(payload["tts_engine"])])
    if payload.get("voice_ref"):
        cmd.extend(["--voice-ref", str(payload["voice_ref"])])
    if payload.get("voice_ref_text"):
        cmd.extend(["--voice-ref-text", str(payload["voice_ref_text"])])
    if payload.get("qwen_model"):
        cmd.extend(["--qwen-model", str(payload["qwen_model"])])

    # Quality & Feature tiles
    quality = str(payload.get("quality_preset") or payload.get("quality") or "balanced").lower()
    if quality in ("fast", "balanced", "best"):
        cmd.extend(["--quality", quality])

    features = payload.get("features") if isinstance(payload.get("features"), dict) else {}

    sp_lang = str(payload.get("spoken_language") or "").strip().lower()
    hinglish = features.get("hinglish_captions")

    if sp_lang in ("en", "english"):
        cmd.extend(["--region", str(payload.get("region") or "intl"), "--spoken-language", "en"])
    elif sp_lang in ("hi", "hinglish", "hindi"):
        norm_sp = "hinglish" if sp_lang in ("hinglish", "hindi") else "hi"
        cmd.extend(["--region", str(payload.get("region") or "in"), "--spoken-language", norm_sp])
    elif sp_lang == "auto":
        if payload.get("region"):
            cmd.extend(["--region", str(payload["region"])])
        eff_sp = "en" if hinglish is False else "auto"
        cmd.extend(["--spoken-language", eff_sp])
    elif hinglish is False:
        cmd.extend(["--region", str(payload.get("region") or "intl"), "--spoken-language", "en"])
    else:
        if payload.get("region"):
            cmd.extend(["--region", str(payload["region"])])
        cmd.extend(["--spoken-language", sp_lang or "auto"])

    ai_fix = features.get("ai_spelling_fix")
    if ai_fix is False or payload.get("no_ai"):
        cmd.append("--no-ai")

    if features.get("clean_endings") is False:
        cmd.append("--no-clean-end")

    if features.get("most_replayed") is False:
        cmd.append("--no-heatmap")

    if features.get("game_aware") is False:
        cmd.append("--no-game-aware")

    if payload.get("no_sfx"):
        cmd.append("--no-sfx")

    if payload.get("bgm"):
        cmd.extend(["--bgm", str(payload["bgm"])])

    if payload.get("face_size_percent") is not None:
        cmd.extend(["--face-size-percent", str(int(payload["face_size_percent"]))])

    if payload.get("pre_effect"):
        cmd.extend(["--pre-effect", str(payload["pre_effect"])])

    if payload.get("intent_prompt"):
        cmd.extend(["--intent", str(payload["intent_prompt"])])

    clip_count = int(payload.get("clip_count") or payload.get("count") or 3)
    clip_count = max(1, min(15, clip_count))
    cmd.extend(["--count", str(clip_count)])

    prepare_only = bool(payload.get("prepare_only", False))
    if prepare_only:
        cmd.append("--prepare-only")
    else:
        if payload.get("render", True):
            cmd.append("--render")
        if payload.get("review_sheet", True):
            cmd.append("--review-sheet")

    return cmd, output_dir, output_name


class JobQueue:
    """
    SQLite-backed job queue with atomic BEGIN IMMEDIATE claiming,
    single heavy GPU/render worker (`pipeline`), independent `reexport` lane,
    startup `interrupted` recovery, live SSE subscriber broadcast, and non-blocking cancel.
    """

    def __init__(
        self,
        db_path: Optional[str] = None,
        start_worker: bool = True,
        recover_stale: bool = True,
        repo_root: Optional[str] = None,
        reexport_handler: Optional[
            Callable[[Dict[str, Any], Callable[..., None], Callable[[], bool]], Dict[str, Any]]
        ] = None,
        pipeline_runner_fn: Optional[
            Callable[[Dict[str, Any], Callable[..., None], Callable[[], bool]], Dict[str, Any]]
        ] = None,
        ingest_stall_timeout_sec: float = DEFAULT_INGEST_STALL_TIMEOUT_SEC,
        stage_timeouts_sec: Optional[Dict[str, float]] = None,
        total_deadline_sec: float = DEFAULT_JOB_TOTAL_DEADLINE_SEC,
    ) -> None:
        self.repo_root = repo_root or _REPO_ROOT
        self.db_path = db_path or DEFAULT_JOBS_DB_PATH
        os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)

        self.ingest_stall_timeout_sec = float(ingest_stall_timeout_sec)
        self.stage_timeouts_sec = dict(DEFAULT_STAGE_TIMEOUTS_SEC)
        if stage_timeouts_sec:
            self.stage_timeouts_sec.update({str(k): float(v) for k, v in stage_timeouts_sec.items()})
        self.total_deadline_sec = float(total_deadline_sec)
        self.gpu_semaphore = GPU_RENDER_SEMAPHORE
        self._reexport_handler = reexport_handler
        self._pipeline_runner_fn = pipeline_runner_fn

        # Dedicated SQLite lock + manual BEGIN IMMEDIATE transaction handling
        self._db_lock = threading.RLock()
        self._conn = sqlite3.connect(
            self.db_path,
            timeout=30.0,
            isolation_level=None,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._init_db()

        self._sub_lock = threading.Lock()
        self._subscribers: Dict[str, List[queue.Queue]] = {}

        self._proc_lock = threading.Lock()
        self._active_procs: Dict[str, subprocess.Popen] = {}
        self._cancel_requested: Dict[str, bool] = {}

        self._wake_events: Dict[str, threading.Event] = {
            LANE_PIPELINE: threading.Event(),
            LANE_REEXPORT: threading.Event(),
        }
        self._stop_event = threading.Event()
        self._workers: List[threading.Thread] = []

        if recover_stale:
            recovered = self.recover_stale_jobs()
            if recovered:
                print(f"[job_queue] Marked {recovered} stale running job(s) as 'interrupted'.")

        if start_worker:
            self.start_workers()

    # ------------------------------------------------------------------
    # Schema & Row Serialization
    # ------------------------------------------------------------------
    def _init_db(self) -> None:
        with self._db_lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA busy_timeout=15000;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    lane TEXT NOT NULL,
                    action TEXT NOT NULL,
                    mode TEXT,
                    status TEXT NOT NULL,
                    stage TEXT NOT NULL,
                    progress REAL NOT NULL DEFAULT 0.0,
                    frame INTEGER NOT NULL DEFAULT 0,
                    total_frames INTEGER NOT NULL DEFAULT 0,
                    eta TEXT NOT NULL DEFAULT '',
                    log_tail TEXT NOT NULL DEFAULT '[]',
                    last_log TEXT NOT NULL DEFAULT '',
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    result_json TEXT NOT NULL DEFAULT '{}',
                    error TEXT,
                    pid INTEGER,
                    created_at REAL NOT NULL,
                    started_at REAL,
                    updated_at REAL NOT NULL,
                    finished_at REAL
                );
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_jobs_lane_status_created ON jobs (lane, status, created_at);"
            )

    def _row_to_dict(self, row: Optional[sqlite3.Row]) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        try:
            log_tail = json.loads(row["log_tail"] or "[]")
        except Exception:
            log_tail = []
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except Exception:
            payload = {}
        try:
            result = json.loads(row["result_json"] or "{}")
        except Exception:
            result = {}

        status = row["status"]
        return {
            "id": row["id"],
            "job_id": row["id"],
            "lane": row["lane"],
            "action": row["action"],
            "mode": row["mode"] or payload.get("mode") or "stream_clip",
            "status": status,
            "stage": row["stage"],
            "progress": round(float(row["progress"] or 0.0), 4),
            "frame": int(row["frame"] or 0),
            "total_frames": int(row["total_frames"] or 0),
            "eta": row["eta"] or "",
            "log_tail": log_tail,
            "last_log": row["last_log"] or "",
            "log": row["last_log"] or "",
            "payload": payload,
            "result": result,
            "error": row["error"],
            "pid": row["pid"],
            "done": status in TERMINAL_STATUSES,
            "output_video": result.get("video_url") or result.get("output_video"),
            "sheet_url": result.get("sheet_url"),
            "clip_id": result.get("clip_id") or payload.get("clip_id"),
            "qa_result": result.get("audio_qa"),
            "created_at": row["created_at"],
            "started_at": row["started_at"],
            "updated_at": row["updated_at"],
            "finished_at": row["finished_at"],
        }

    def set_reexport_handler(
        self,
        handler: Callable[[Dict[str, Any], Callable[..., None], Callable[[], bool]], Dict[str, Any]],
    ) -> None:
        self._reexport_handler = handler

    # ------------------------------------------------------------------
    # SSE Subscriber Broadcasts
    # ------------------------------------------------------------------
    def subscribe(self, job_id: str) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=256)
        with self._sub_lock:
            self._subscribers.setdefault(job_id, []).append(q)
        return q

    def unsubscribe(self, job_id: str, q: queue.Queue) -> None:
        with self._sub_lock:
            lst = self._subscribers.get(job_id, [])
            if q in lst:
                lst.remove(q)
            if not lst and job_id in self._subscribers:
                self._subscribers.pop(job_id, None)

    def _notify_subscribers(self, job_dict: Optional[Dict[str, Any]]) -> None:
        if not job_dict:
            return
        jid = job_dict["id"]
        with self._sub_lock:
            listeners = list(self._subscribers.get(jid, []))
        for q in listeners:
            try:
                if q.full():
                    try:
                        q.get_nowait()
                    except queue.Empty:
                        pass
                q.put_nowait(job_dict)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Core Atomic Queue Operations
    # ------------------------------------------------------------------
    def recover_stale_jobs(self) -> int:
        """Mark any jobs left in `running` state from a previous crash/restart as `interrupted`."""
        now = _now()
        recovered_ids: List[str] = []
        with self._db_lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                rows = self._conn.execute(
                    "SELECT id FROM jobs WHERE status = 'running'"
                ).fetchall()
                recovered_ids = [r["id"] for r in rows]
                if recovered_ids:
                    self._conn.execute(
                        """
                        UPDATE jobs
                        SET status = 'interrupted',
                            stage = 'Interrupted',
                            pid = NULL,
                            error = 'Interrupted by server restart — click Retry to run again.',
                            updated_at = ?
                        WHERE status = 'running'
                        """,
                        (now,),
                    )
                self._conn.execute("COMMIT")
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

        for jid in recovered_ids:
            self._notify_subscribers(self.get_job(jid))
        return len(recovered_ids)

    def enqueue(
        self,
        action: str,
        payload: Dict[str, Any],
        lane: Optional[str] = None,
        mode: Optional[str] = None,
        job_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        eff_lane = lane or (LANE_REEXPORT if action in ("reexport", "review_sheet") else LANE_PIPELINE)
        if eff_lane not in VALID_LANES:
            raise ValueError(f"Invalid lane: {eff_lane}")

        jid = job_id or f"job_{uuid.uuid4().hex[:8]}"
        eff_mode = mode or str(payload.get("mode") or ("reexport" if eff_lane == LANE_REEXPORT else "stream_clip"))
        now = _now()
        init_log = f"[queue] Queued {action} ({eff_mode}) on {eff_lane} lane"
        target_clip_id = str(payload.get("clip_id") or "").strip() if eff_lane == LANE_REEXPORT else ""

        with self._db_lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                # Coalesce rapid queued re-export requests for the same clip_id in place
                if target_clip_id:
                    queued_rows = self._conn.execute(
                        """
                        SELECT * FROM jobs
                        WHERE lane = ? AND status = 'queued'
                        ORDER BY created_at DESC
                        """,
                        (LANE_REEXPORT,),
                    ).fetchall()
                    for qr in queued_rows:
                        try:
                            q_payload = json.loads(qr["payload_json"] or "{}")
                        except Exception:
                            q_payload = {}
                        if str(q_payload.get("clip_id") or "").strip() == target_clip_id:
                            tail = json.loads(qr["log_tail"] or "[]")
                            coal_msg = f"[queue] Coalesced updated re-export settings for {target_clip_id}"
                            tail = (tail + [coal_msg])[-_MAX_LOG_TAIL_LINES:]
                            self._conn.execute(
                                """
                                UPDATE jobs
                                SET payload_json = ?,
                                    log_tail = ?,
                                    last_log = ?,
                                    updated_at = ?
                                WHERE id = ? AND status = 'queued'
                                """,
                                (json.dumps(payload), json.dumps(tail), coal_msg, now, qr["id"]),
                            )
                            updated_row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (qr["id"],)).fetchone()
                            self._conn.execute("COMMIT")
                            job = self._row_to_dict(updated_row)
                            assert job is not None
                            job["coalesced"] = True
                            self._notify_subscribers(job)
                            self._wake_events[eff_lane].set()
                            return job

                self._conn.execute(
                    """
                    INSERT INTO jobs (
                        id, lane, action, mode, status, stage, progress,
                        frame, total_frames, eta, log_tail, last_log,
                        payload_json, result_json, error, pid,
                        created_at, started_at, updated_at, finished_at
                    ) VALUES (?, ?, ?, ?, 'queued', 'Queued', 0.0, 0, 0, '', ?, ?, ?, '{}', NULL, NULL, ?, NULL, ?, NULL)
                    """,
                    (
                        jid,
                        eff_lane,
                        action,
                        eff_mode,
                        json.dumps([init_log]),
                        init_log,
                        json.dumps(payload),
                        now,
                        now,
                    ),
                )
                row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (jid,)).fetchone()
                self._conn.execute("COMMIT")
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

        job = self._row_to_dict(row)
        assert job is not None
        job["coalesced"] = False
        self._notify_subscribers(job)
        self._wake_events[eff_lane].set()
        return job

    def claim_next_job(self, lane: str = LANE_PIPELINE) -> Optional[Dict[str, Any]]:
        """
        Atomically claim the oldest queued job in `lane` via BEGIN IMMEDIATE.
        Enforces strictly 1 running worker per lane (so Whisper, Qwen3-TTS, and
        heavy Remotion renders never collide on an 8 GB VRAM GPU).
        """
        now = _now()
        with self._db_lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                running_cnt = self._conn.execute(
                    "SELECT COUNT(*) FROM jobs WHERE status = 'running' AND lane = ?",
                    (lane,),
                ).fetchone()[0]
                if running_cnt >= 1:
                    self._conn.execute("ROLLBACK")
                    return None

                cand = self._conn.execute(
                    """
                    SELECT * FROM jobs
                    WHERE status = 'queued' AND lane = ?
                    ORDER BY created_at ASC, rowid ASC
                    LIMIT 1
                    """,
                    (lane,),
                ).fetchone()
                if cand is None:
                    self._conn.execute("ROLLBACK")
                    return None

                initial_stage = "Remotion" if lane == LANE_REEXPORT else "Ingesting"
                tail = json.loads(cand["log_tail"] or "[]")
                claim_msg = f"[queue] Worker claimed job on {lane} lane -> {initial_stage}"
                tail = (tail + [claim_msg])[-_MAX_LOG_TAIL_LINES:]

                cur = self._conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'running',
                        stage = ?,
                        progress = CASE WHEN progress < 0.03 THEN 0.03 ELSE progress END,
                        last_log = ?,
                        log_tail = ?,
                        error = NULL,
                        started_at = ?,
                        updated_at = ?
                    WHERE id = ? AND status = 'queued'
                    """,
                    (initial_stage, claim_msg, json.dumps(tail), now, now, cand["id"]),
                )
                if cur.rowcount != 1:
                    self._conn.execute("ROLLBACK")
                    return None

                row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (cand["id"],)).fetchone()
                self._conn.execute("COMMIT")
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

        job = self._row_to_dict(row)
        self._notify_subscribers(job)
        return job

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._db_lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row_to_dict(row)

    def list_jobs(
        self,
        limit: int = 50,
        status: Optional[str] = None,
        lane: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if lane:
            clauses.append("lane = ?")
            params.append(lane)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM jobs {where} ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._db_lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [d for d in (self._row_to_dict(r) for r in rows) if d is not None]

    def register_active_proc(self, job_id: str, proc: Optional[subprocess.Popen]) -> None:
        """Register or clear a spawned child process (e.g., Remotion during reexport) for cancellation."""
        with self._proc_lock:
            if proc is None:
                self._active_procs.pop(job_id, None)
            else:
                self._active_procs[job_id] = proc
        if proc is not None and proc.pid:
            self.update_job_progress(job_id, pid=proc.pid)

    def _is_cancel_requested(self, job_id: str) -> bool:
        with self._proc_lock:
            if self._cancel_requested.get(job_id):
                return True
        job = self.get_job(job_id)
        return bool(job and job["status"] == "cancelled")

    def cancel_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        """
        Cancel a queued job immediately, or mark a running job cancelled and
        terminate its subprocess tree asynchronously without hanging the server.
        """
        now = _now()
        proc_to_kill: Optional[subprocess.Popen] = None
        pid_to_kill: Optional[int] = None

        with self._db_lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if row is None:
                    self._conn.execute("ROLLBACK")
                    return None

                cur_status = row["status"]
                if cur_status in ("completed", "failed", "cancelled"):
                    self._conn.execute("COMMIT")
                    return self._row_to_dict(row)

                pid_to_kill = row["pid"]
                tail = json.loads(row["log_tail"] or "[]")
                cancel_msg = "[queue] Cancelled by user"
                tail = (tail + [cancel_msg])[-_MAX_LOG_TAIL_LINES:]

                self._conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'cancelled',
                        stage = 'Cancelled',
                        last_log = ?,
                        log_tail = ?,
                        error = 'Cancelled by user',
                        finished_at = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (cancel_msg, json.dumps(tail), now, now, job_id),
                )
                updated_row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                self._conn.execute("COMMIT")
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

        with self._proc_lock:
            self._cancel_requested[job_id] = True
            proc_to_kill = self._active_procs.get(job_id)

        if proc_to_kill is not None or pid_to_kill:
            threading.Thread(
                target=_terminate_process_tree,
                args=(proc_to_kill, pid_to_kill),
                daemon=True,
                name=f"cancel-kill-{job_id}",
            ).start()

        job = self._row_to_dict(updated_row)
        self._notify_subscribers(job)
        return job

    def retry_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        """Re-queue an interrupted, failed, or cancelled job for execution."""
        now = _now()
        with self._proc_lock:
            self._cancel_requested.pop(job_id, None)

        with self._db_lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if row is None:
                    self._conn.execute("ROLLBACK")
                    return None

                if row["status"] in ("queued", "running", "completed"):
                    if self._conn.in_transaction:
                        self._conn.execute("ROLLBACK")
                    raise ValueError(f"Cannot retry job in '{row['status']}' state")

                lane = row["lane"]
                tail = json.loads(row["log_tail"] or "[]")
                msg = "[queue] Re-queued for retry"
                tail = (tail + [msg])[-_MAX_LOG_TAIL_LINES:]

                self._conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'queued',
                        stage = 'Queued',
                        progress = 0.0,
                        frame = 0,
                        total_frames = 0,
                        eta = '',
                        log_tail = ?,
                        last_log = ?,
                        error = NULL,
                        pid = NULL,
                        started_at = NULL,
                        finished_at = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (json.dumps(tail), msg, now, job_id),
                )
                updated = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                self._conn.execute("COMMIT")
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

        job = self._row_to_dict(updated)
        self._notify_subscribers(job)
        self._wake_events[lane].set()
        return job

    def update_job_progress(
        self,
        job_id: str,
        stage: Optional[str] = None,
        progress: Optional[float] = None,
        frame: Optional[int] = None,
        total_frames: Optional[int] = None,
        eta: Optional[str] = None,
        log_line: Optional[str] = None,
        pid: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        now = _now()
        with self._db_lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if row is None:
                    self._conn.execute("ROLLBACK")
                    return None
                if row["status"] == "cancelled":
                    self._conn.execute("COMMIT")
                    return self._row_to_dict(row)

                tail = json.loads(row["log_tail"] or "[]")
                new_last_log = row["last_log"] or ""
                if log_line:
                    clean_log = log_line.strip()
                    if clean_log:
                        tail = (tail + [clean_log])[-_MAX_LOG_TAIL_LINES:]
                        new_last_log = clean_log

                new_stage = stage or row["stage"]
                new_progress = float(progress) if progress is not None else float(row["progress"] or 0.0)
                new_progress = round(max(0.0, min(0.99, new_progress)), 4)
                new_frame = int(frame) if frame is not None else int(row["frame"] or 0)
                new_total = int(total_frames) if total_frames is not None else int(row["total_frames"] or 0)
                new_eta = eta if eta is not None else (row["eta"] or "")
                new_pid = int(pid) if pid is not None else row["pid"]

                self._conn.execute(
                    """
                    UPDATE jobs
                    SET stage = ?,
                        progress = ?,
                        frame = ?,
                        total_frames = ?,
                        eta = ?,
                        log_tail = ?,
                        last_log = ?,
                        pid = ?,
                        updated_at = ?
                    WHERE id = ? AND status = 'running'
                    """,
                    (
                        new_stage,
                        new_progress,
                        new_frame,
                        new_total,
                        new_eta,
                        json.dumps(tail),
                        new_last_log,
                        new_pid,
                        now,
                        job_id,
                    ),
                )
                updated = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                self._conn.execute("COMMIT")
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

        job = self._row_to_dict(updated)
        self._notify_subscribers(job)
        return job

    def complete_job(
        self,
        job_id: str,
        result: Optional[Dict[str, Any]] = None,
        log_line: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        now = _now()
        with self._db_lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if row is None:
                    self._conn.execute("ROLLBACK")
                    return None
                if row["status"] == "cancelled":
                    self._conn.execute("COMMIT")
                    return self._row_to_dict(row)

                tail = json.loads(row["log_tail"] or "[]")
                msg = (log_line or "[queue] Completed cleanly").strip()
                tail = (tail + [msg])[-_MAX_LOG_TAIL_LINES:]

                self._conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'completed',
                        stage = 'Done',
                        progress = 1.0,
                        eta = '',
                        log_tail = ?,
                        last_log = ?,
                        result_json = ?,
                        error = NULL,
                        pid = NULL,
                        finished_at = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (json.dumps(tail), msg, json.dumps(result or {}), now, now, job_id),
                )
                updated = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                self._conn.execute("COMMIT")
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

        job = self._row_to_dict(updated)
        self._notify_subscribers(job)
        return job

    def fail_job(self, job_id: str, error: str, stage: str = "Error") -> Optional[Dict[str, Any]]:
        now = _now()
        with self._db_lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if row is None:
                    self._conn.execute("ROLLBACK")
                    return None
                if row["status"] == "cancelled":
                    self._conn.execute("COMMIT")
                    return self._row_to_dict(row)

                tail = json.loads(row["log_tail"] or "[]")
                err_msg = f"[queue:error] {error}"
                tail = (tail + [err_msg])[-_MAX_LOG_TAIL_LINES:]

                self._conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'failed',
                        stage = ?,
                        log_tail = ?,
                        last_log = ?,
                        error = ?,
                        pid = NULL,
                        finished_at = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (stage, json.dumps(tail), err_msg, str(error), now, now, job_id),
                )
                updated = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                self._conn.execute("COMMIT")
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

        job = self._row_to_dict(updated)
        self._notify_subscribers(job)
        return job

    # ------------------------------------------------------------------
    # Worker Loops & Subprocess Runner
    # ------------------------------------------------------------------
    def start_workers(self) -> None:
        if self._workers:
            return
        self._stop_event.clear()
        for lane in VALID_LANES:
            t = threading.Thread(
                target=self._worker_loop,
                args=(lane,),
                daemon=True,
                name=f"job-worker-{lane}",
            )
            t.start()
            self._workers.append(t)

    def shutdown(self, wait: bool = False) -> None:
        self._stop_event.set()
        for ev in self._wake_events.values():
            ev.set()

        # Terminate any active child processes cleanly
        with self._proc_lock:
            active = list(self._active_procs.items())
        for _, proc in active:
            _terminate_process_tree(proc, proc.pid if proc else None)

        if wait:
            for t in self._workers:
                t.join(timeout=3.0)
        self._workers.clear()

        with self._db_lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def _worker_loop(self, lane: str) -> None:
        wake = self._wake_events[lane]
        while not self._stop_event.is_set():
            try:
                job = self.claim_next_job(lane=lane)
            except Exception as exc:
                print(f"[job_queue:{lane}] claim error: {exc}", file=sys.stderr)
                job = None

            if job is None:
                wake.wait(timeout=0.4)
                wake.clear()
                continue

            self._execute_claimed_job(job)

    def _execute_claimed_job(self, job: Dict[str, Any]) -> None:
        jid = job["id"]
        lane = job["lane"]

        def progress_cb(
            stage: Optional[str] = None,
            progress: Optional[float] = None,
            frame: Optional[int] = None,
            total_frames: Optional[int] = None,
            eta: Optional[str] = None,
            log_line: Optional[str] = None,
            pid: Optional[int] = None,
        ) -> None:
            self.update_job_progress(
                jid,
                stage=stage,
                progress=progress,
                frame=frame,
                total_frames=total_frames,
                eta=eta,
                log_line=log_line,
                pid=pid,
            )

        def is_cancelled_cb() -> bool:
            return self._is_cancel_requested(jid) or self._stop_event.is_set()

        def _acquire_gpu_slot() -> bool:
            while not self._stop_event.is_set():
                if is_cancelled_cb():
                    return False
                if GPU_RENDER_SEMAPHORE.acquire(timeout=0.5):
                    return True
            return False

        try:
            if lane == LANE_REEXPORT and self._reexport_handler is not None:
                if not _acquire_gpu_slot():
                    return
                try:
                    result = self._reexport_handler(job, progress_cb, is_cancelled_cb)
                finally:
                    GPU_RENDER_SEMAPHORE.release()
            elif lane == LANE_PIPELINE and self._pipeline_runner_fn is not None:
                if not _acquire_gpu_slot():
                    return
                try:
                    result = self._pipeline_runner_fn(job, progress_cb, is_cancelled_cb)
                finally:
                    GPU_RENDER_SEMAPHORE.release()
            elif lane == LANE_PIPELINE:
                result = self._run_pipeline_subprocess(job, progress_cb, is_cancelled_cb)
            else:
                raise RuntimeError(f"No handler registered for job lane '{lane}'")

            if is_cancelled_cb():
                return
            self.complete_job(jid, result=result, log_line="[queue] Job completed successfully!")
        except Exception as exc:
            if is_cancelled_cb():
                return
            self.fail_job(jid, error=str(exc))

    def _run_pipeline_subprocess(
        self,
        job: Dict[str, Any],
        progress_cb: Callable[..., None],
        is_cancelled_cb: Callable[[], bool],
    ) -> Dict[str, Any]:
        jid = job["id"]
        payload = job.get("payload") or {}
        cmd, output_dir, output_name = build_run_mode_command(
            payload,
            repo_root=self.repo_root,
            default_job_id=jid,
        )

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"

        popen_kwargs: Dict[str, Any] = {
            "cwd": self.repo_root,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
            "env": env,
        }
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

        proc = subprocess.Popen(cmd, **popen_kwargs)
        with self._proc_lock:
            self._active_procs[jid] = proc

        progress_cb(
            stage="Ingesting",
            progress=0.05,
            pid=proc.pid,
            log_line=f"[queue] Launched: {' '.join(cmd)}",
        )

        cur_stage = "Ingesting"
        cur_prog = 0.05
        job_start_mono = time.monotonic()
        stage_start_mono = job_start_mono
        last_activity = job_start_mono
        stall_abort_reason: Optional[str] = None
        collected_tail: List[str] = []
        emitted_clip_ids: List[str] = []
        gpu_sem_held = False

        # Watchdog thread: enforces Ingest stall timeout, per-stage limits, and total job deadline
        watchdog_stop = threading.Event()

        def _watchdog() -> None:
            nonlocal stall_abort_reason
            while not watchdog_stop.wait(timeout=2.0):
                if proc.poll() is not None or is_cancelled_cb():
                    return
                now_m = time.monotonic()
                if (now_m - job_start_mono) > self.total_deadline_sec:
                    stall_abort_reason = (
                        f"Job exceeded total deadline ({int(self.total_deadline_sec)}s) — aborted."
                    )
                    _terminate_process_tree(proc, proc.pid)
                    return
                if cur_stage == "Ingesting" and (now_m - last_activity) > self.ingest_stall_timeout_sec:
                    stall_abort_reason = (
                        f"Ingest stalled with no output for {int(self.ingest_stall_timeout_sec)}s — aborted."
                    )
                    _terminate_process_tree(proc, proc.pid)
                    return
                stage_limit = self.stage_timeouts_sec.get(cur_stage)
                if stage_limit is not None and (now_m - stage_start_mono) > stage_limit:
                    stall_abort_reason = (
                        f"Stage '{cur_stage}' exceeded {int(stage_limit)}s timeout — aborted."
                    )
                    _terminate_process_tree(proc, proc.pid)
                    return

        wd_thread = threading.Thread(target=_watchdog, daemon=True)
        wd_thread.start()

        try:
            assert proc.stdout is not None
            for raw_line in proc.stdout:
                last_activity = time.monotonic()
                if is_cancelled_cb():
                    _terminate_process_tree(proc, proc.pid)
                    break

                line = raw_line.rstrip("\r\n")
                if line.startswith("CLIPHAVOC_CLIPS_JSON:"):
                    try:
                        parsed_ids = json.loads(line.split("CLIPHAVOC_CLIPS_JSON:", 1)[1].strip())
                        if isinstance(parsed_ids, list):
                            emitted_clip_ids = [str(x) for x in parsed_ids if str(x).strip()]
                    except Exception:
                        pass
                if line.strip():
                    collected_tail = (collected_tail + [line.strip()])[-30:]

                next_stage, next_prog, frame, total_frames, eta = detect_stage_from_line(
                    line,
                    cur_stage,
                    cur_prog,
                )
                if next_stage != cur_stage:
                    stage_start_mono = time.monotonic()
                if next_stage in ("Hinglish", "TTS", "Remotion") and not gpu_sem_held:
                    while not self._stop_event.is_set():
                        if is_cancelled_cb():
                            _terminate_process_tree(proc, proc.pid)
                            break
                        if GPU_RENDER_SEMAPHORE.acquire(timeout=0.5):
                            gpu_sem_held = True
                            break
                cur_stage = next_stage
                cur_prog = next_prog

                progress_cb(
                    stage=cur_stage,
                    progress=cur_prog,
                    frame=frame,
                    total_frames=total_frames,
                    eta=eta if eta else None,
                    log_line=line if line.strip() else None,
                )

            rc = proc.wait()
        finally:
            watchdog_stop.set()
            if gpu_sem_held:
                GPU_RENDER_SEMAPHORE.release()
            with self._proc_lock:
                self._active_procs.pop(jid, None)

        if is_cancelled_cb():
            return {"cancelled": True}

        if stall_abort_reason:
            raise RuntimeError(stall_abort_reason)

        if rc != 0:
            err_tail = " | ".join(collected_tail[-5:]) if collected_tail else f"exit code {rc}"
            raise RuntimeError(f"Pipeline failed (exit {rc}): {err_tail}")

        primary_id = emitted_clip_ids[0] if emitted_clip_ids else output_name
        manifest_path = os.path.join(output_dir, f"{primary_id}.manifest.json")
        mp4_path = os.path.join(output_dir, f"{primary_id}.mp4")
        sheet_path = os.path.join(output_dir, f"{primary_id}_sheet.jpg")

        ts = int(time.time())
        result: Dict[str, Any] = {
            "clip_id": primary_id,
            "clip_ids": emitted_clip_ids or [output_name],
            "prepare_only": bool(payload.get("prepare_only", False)),
            "manifest_path": manifest_path if os.path.isfile(manifest_path) else None,
            "video_url": f"/api/media/shorts/{primary_id}.mp4?mtime={ts}" if os.path.isfile(mp4_path) else None,
            "sheet_url": f"/api/media/shorts/{primary_id}_sheet.jpg?mtime={ts}" if os.path.isfile(sheet_path) else None,
        }
        return result
