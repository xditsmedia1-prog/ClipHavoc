"""
Creator Preference Learning Loop — SQLite-backed Ridge regression
that learns personalised moment-scoring weights from creator clip ratings.

Sprint 4 — 100% clean-room implementation.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

# Default scoring weights over the 7 moment features.
DEFAULT_WEIGHTS: Dict[str, float] = {
    "energy": 0.20,
    "shout": 0.15,
    "bang": 0.10,
    "exclamation": 0.15,
    "heatmap": 0.15,
    "speech_density": 0.10,
    "llm_score": 0.15,
}

FEATURE_NAMES: List[str] = sorted(DEFAULT_WEIGHTS.keys())  # deterministic order
MIN_CLIPS_FOR_FIT = 8
WEIGHT_FLOOR = 0.03

DEFAULT_JOBS_DB_PATH = os.path.join("output", "tmp", "jobs.sqlite3")


class PreferenceLearner:
    """SQLite-backed preference learner with L2-regularised Ridge regression."""

    def __init__(self, db_path: str = DEFAULT_JOBS_DB_PATH):
        self._db_path = db_path
        self._ensure_table()

    # ------------------------------------------------------------------
    # SQLite plumbing (WAL, busy_timeout, explicit transactions)
    # ------------------------------------------------------------------

    def _get_conn(self) -> sqlite3.Connection:
        os.makedirs(os.path.dirname(os.path.abspath(self._db_path)), exist_ok=True)
        conn = sqlite3.Connection(self._db_path, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=15000")
        return conn

    def _ensure_table(self) -> None:
        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS clip_ratings (
                    clip_id    TEXT PRIMARY KEY,
                    rating     INTEGER NOT NULL,
                    tags_json  TEXT NOT NULL DEFAULT '[]',
                    features_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
            """)
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def rate_clip(
        self,
        clip_id: str,
        rating: int,
        features: Dict[str, float],
        tags: Optional[List[str]] = None,
    ) -> None:
        """Record or update a creator rating for a clip.

        ``rating`` must be 1..5.  ``features`` is a dict of normalised moment
        features (energy, shout, bang, exclamation, heatmap, speech_density,
        llm_score).  Missing features default to 0.0.
        """
        rating = max(1, min(5, int(rating)))
        norm_features = {k: float(features.get(k, 0.0)) for k in FEATURE_NAMES}
        tags_json = json.dumps(tags or [], ensure_ascii=False)
        features_json = json.dumps(norm_features, ensure_ascii=False)

        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                """
                INSERT INTO clip_ratings (clip_id, rating, tags_json, features_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(clip_id) DO UPDATE SET
                    rating = excluded.rating,
                    tags_json = excluded.tags_json,
                    features_json = excluded.features_json,
                    updated_at = excluded.updated_at
                """,
                (clip_id, rating, tags_json, features_json, time.time()),
            )
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def get_active_weights(self) -> Dict[str, float]:
        """Return the currently active scoring weights.

        Returns ``DEFAULT_WEIGHTS`` until >= 8 rated clips with non-zero
        rating variance exist.  After that, returns Ridge-fitted weights
        blended conservatively with defaults.
        """
        summary = self.get_summary()
        return dict(summary["weights"])

    def get_summary(self) -> Dict[str, Any]:
        """Return preference learning status and weights."""
        rows = self._load_ratings()
        n = len(rows)

        result: Dict[str, Any] = {
            "ratings_count": n,
            "min_required": MIN_CLIPS_FOR_FIT,
            "fitted": False,
            "alpha": 0.0,
            "weights": dict(DEFAULT_WEIGHTS),
            "default_weights": dict(DEFAULT_WEIGHTS),
        }

        if n < MIN_CLIPS_FOR_FIT:
            return result

        # Build feature matrix X (n x d) and target vector y (n,).
        X, y = self._build_matrices(rows)

        # Check for non-zero rating variance.
        if np.std(y) < 1e-9:
            return result

        # --- Clean-room L2-regularised Ridge regression ---
        # Center y relative to its mean.
        y_mean = y.mean()
        y_centered = y - y_mean

        # Ridge: w = (X^T X + lambda * I)^{-1} X^T y_centered
        # Use lambda = 1.0 (moderate regularisation toward 0, then we blend with defaults).
        lam = 1.0
        d = X.shape[1]
        XtX = X.T @ X + lam * np.eye(d)
        Xty = X.T @ y_centered
        try:
            w = np.linalg.solve(XtX, Xty)
        except np.linalg.LinAlgError:
            return result

        # Clamp weights >= WEIGHT_FLOOR, then normalise to sum 1.
        w = np.maximum(w, WEIGHT_FLOOR)
        w_sum = w.sum()
        if w_sum <= 0:
            return result
        w = w / w_sum

        # Blend with defaults using alpha = min(0.85, (n - 7) / 60.0).
        alpha = min(0.85, (n - 7) / 60.0)
        default_arr = np.array([DEFAULT_WEIGHTS[k] for k in FEATURE_NAMES])
        blended = alpha * w + (1.0 - alpha) * default_arr

        # Re-normalise after blending.
        blended = np.maximum(blended, WEIGHT_FLOOR)
        blended = blended / blended.sum()

        fitted_weights = {k: round(float(blended[i]), 4) for i, k in enumerate(FEATURE_NAMES)}

        result["fitted"] = True
        result["alpha"] = round(alpha, 4)
        result["weights"] = fitted_weights
        return result

    def reset_ratings(self) -> None:
        """Clear all clip ratings, resetting to default weights."""
        conn = self._get_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM clip_ratings")
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _load_ratings(self) -> List[Tuple[str, int, Dict[str, float]]]:
        """Load all ratings from the database."""
        conn = self._get_conn()
        try:
            rows = conn.execute(
                "SELECT clip_id, rating, features_json FROM clip_ratings"
            ).fetchall()
        finally:
            conn.close()

        result = []
        for clip_id, rating, feat_json in rows:
            try:
                features = json.loads(feat_json)
            except (json.JSONDecodeError, TypeError):
                features = {}
            result.append((clip_id, int(rating), features))
        return result

    def _build_matrices(
        self, rows: List[Tuple[str, int, Dict[str, float]]]
    ) -> Tuple[np.ndarray, np.ndarray]:
        """Build the feature matrix X and target vector y."""
        n = len(rows)
        d = len(FEATURE_NAMES)
        X = np.zeros((n, d), dtype=np.float64)
        y = np.zeros(n, dtype=np.float64)

        for i, (clip_id, rating, features) in enumerate(rows):
            for j, fname in enumerate(FEATURE_NAMES):
                X[i, j] = float(features.get(fname, 0.0))
            y[i] = float(rating)

        return X, y
