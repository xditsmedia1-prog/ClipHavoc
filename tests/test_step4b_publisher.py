import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from workflow.core.publisher import (  # noqa: E402
    PublishQueue,
    build_youtube_oauth_url,
    exchange_youtube_oauth_code,
    publish_instagram_reel,
    publish_webhook,
    publish_youtube_short,
    save_platform_config,
)
from workflow.studio_server import create_app  # noqa: E402


class TestStep4BPublisher(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "output" / "shorts").mkdir(parents=True, exist_ok=True)
        (self.root / "output" / "tmp" / "tokens").mkdir(parents=True, exist_ok=True)
        self.db_path = str(self.root / "output" / "tmp" / "jobs.sqlite3")
        self.sample_mp4 = self.root / "output" / "shorts" / "clip_pub_1.mp4"
        self.sample_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 512)
        self.sample_manifest = self.root / "output" / "shorts" / "clip_pub_1.manifest.json"
        self.sample_manifest.write_text(
            json.dumps(
                {
                    "status": "exported",
                    "durationSec": 18.0,
                    "gameBadge": "GTA 6",
                    "hookCard": {"enabled": True, "text": "INSANE POLICE ESCAPE"},
                    "words": [{"text": "BHAI", "start": 0.1, "end": 0.4}],
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self):
        self._tmp.cleanup()

    def test_1_publish_queue_spacing_daily_cap_and_recovery(self):
        # Seed a stale 'uploading' job to verify startup recovery
        pq_seed = PublishQueue(
            db_path=self.db_path,
            repo_root=str(self.root),
            start_scheduler=False,
        )
        stale = pq_seed.enqueue(
            clip_id="clip_pub_1",
            video_path=str(self.sample_mp4),
            platform="youtube",
            title="Stale Test",
            status="scheduled",
        )
        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE publish_jobs SET status='uploading' WHERE id=?", (stale["id"],))
        conn.commit()
        conn.close()

        uploaded_calls = []

        def fake_uploader(job):
            uploaded_calls.append(job["id"])
            return {
                "ok": True,
                "remote_id": f"yt_{len(uploaded_calls)}",
                "published_url": f"https://youtube.com/shorts/yt_{len(uploaded_calls)}",
            }

        pq = PublishQueue(
            db_path=self.db_path,
            repo_root=str(self.root),
            start_scheduler=False,
            upload_handler=fake_uploader,
        )
        recovered = pq.get_job(stale["id"])
        self.assertEqual(recovered["status"], "failed")
        self.assertIn("restarted", recovered["error"].lower())

        t0 = 1_800_000_000.0
        j1 = pq.enqueue(
            clip_id="clip_pub_1",
            video_path=str(self.sample_mp4),
            platform="youtube",
            title="Short 1",
            scheduled_at=t0,
            minutes_between_posts=30,
            daily_post_limit=2,
        )
        j2 = pq.enqueue(
            clip_id="clip_pub_1",
            video_path=str(self.sample_mp4),
            platform="youtube",
            title="Short 2",
            scheduled_at=t0,
            minutes_between_posts=30,
            daily_post_limit=2,
        )
        j3 = pq.enqueue(
            clip_id="clip_pub_1",
            video_path=str(self.sample_mp4),
            platform="youtube",
            title="Short 3",
            scheduled_at=t0,
            minutes_between_posts=30,
            daily_post_limit=2,
        )

        # At t0: j1 publishes; j2 & j3 must wait 30 min due to minutes_between_posts=30
        res1 = pq.run_due_tick(now=t0, max_jobs=5)
        self.assertEqual([j["id"] for j in res1["processed"]], [j1["id"]])
        self.assertEqual(pq.get_job(j1["id"])["status"], "published")
        self.assertEqual(pq.get_job(j2["id"])["status"], "scheduled")

        # At t0 + 10 min: still blocked by 30-min spacing
        res_early = pq.run_due_tick(now=t0 + 600, max_jobs=5)
        self.assertEqual(res_early["processed"], [])
        self.assertEqual(pq.get_job(j2["id"])["status"], "scheduled")

        # At t0 + 31 min: j2 publishes!
        res2 = pq.run_due_tick(now=t0 + 1860, max_jobs=5)
        self.assertEqual([j["id"] for j in res2["processed"]], [j2["id"]])
        self.assertEqual(pq.get_job(j2["id"])["status"], "published")

        # At t0 + 62 min: spacing cleared, but daily_post_limit=2 reached -> j3 stays scheduled!
        res3 = pq.run_due_tick(now=t0 + 3720, max_jobs=5)
        self.assertEqual(res3["processed"], [])
        self.assertEqual(pq.get_job(j3["id"])["status"], "scheduled")

        # Cancel + retry j3
        canceled = pq.cancel_job(j3["id"])
        self.assertEqual(canceled["status"], "canceled")
        retried = pq.retry_job(j3["id"])
        self.assertEqual(retried["status"], "scheduled")

    def test_2_mocked_youtube_instagram_webhook_connectors(self):
        save_platform_config(
            "youtube",
            {"GOOGLE_CLIENT_ID": "yt-cid-123456", "GOOGLE_CLIENT_SECRET": "yt-sec-999999"},
            repo_root=str(self.root),
        )
        oauth = build_youtube_oauth_url("http://127.0.0.1:8787/api/publish/youtube/callback", repo_root=str(self.root))
        self.assertIn("accounts.google.com", oauth["auth_url"])

        calls = []

        def mock_http(url, method="GET", headers=None, data=None, timeout=30.0):
            calls.append((method, url))
            if "oauth2.googleapis.com/token" in url:
                return 200, {}, json.dumps(
                    {"access_token": "ya29.mock", "refresh_token": "1//mockref", "expires_in": 3600}
                ).encode()
            if "upload/youtube/v3/videos" in url:
                return 200, {"location": "https://upload.youtube.com/session/abc"}, b""
            if "upload.youtube.com/session/abc" in url:
                return 200, {}, json.dumps({"id": "vid789"}).encode()
            if url.endswith("/178400/media"):
                return 200, {}, json.dumps({"id": "cre_111", "uri": "https://rupload.facebook.com/ig-api-upload/v21.0/cre_111"}).encode()
            if "rupload.facebook.com" in url:
                return 200, {}, json.dumps({"success": True}).encode()
            if "fields=status_code" in url:
                return 200, {}, json.dumps({"status_code": "FINISHED"}).encode()
            if url.endswith("/178400/media_publish"):
                return 200, {}, json.dumps({"id": "ig_media_222"}).encode()
            if "fields=permalink" in url:
                return 200, {}, json.dumps({"permalink": "https://www.instagram.com/reel/ABC/"}).encode()
            if "webhook.local" in url:
                return 200, {}, json.dumps({"id": "wh_333", "url": "https://x.com/post/333"}).encode()
            return 404, {}, b"{}"

        tok = exchange_youtube_oauth_code(
            code="auth-code-1",
            redirect_uri="http://127.0.0.1:8787/api/publish/youtube/callback",
            repo_root=str(self.root),
            http_fn=mock_http,
        )
        self.assertEqual(tok["refresh_token"], "1//mockref")

        # Dry-run & Live YouTube
        yt_dry = publish_youtube_short(
            video_path=str(self.sample_mp4),
            title="Clutch Moment",
            description="Crazy play",
            dry_run=True,
            repo_root=str(self.root),
            http_fn=mock_http,
        )
        self.assertTrue(yt_dry["dry_run"])
        self.assertIn("#Shorts", yt_dry["metadata"]["snippet"]["title"])

        yt_live = publish_youtube_short(
            video_path=str(self.sample_mp4),
            title="Clutch Moment",
            description="Crazy play",
            visibility="public",
            dry_run=False,
            repo_root=str(self.root),
            http_fn=mock_http,
        )
        self.assertEqual(yt_live["remote_id"], "vid789")
        self.assertEqual(yt_live["published_url"], "https://youtube.com/shorts/vid789")

        # Instagram Reels
        save_platform_config(
            "instagram",
            {"IG_USER_ID": "178400", "IG_ACCESS_TOKEN": "EAAG_MOCK_TOKEN"},
            repo_root=str(self.root),
        )
        ig_live = publish_instagram_reel(
            video_path=str(self.sample_mp4),
            caption="GTA 6 Reel",
            dry_run=False,
            repo_root=str(self.root),
            http_fn=mock_http,
            poll_interval_sec=0.0,
        )
        self.assertEqual(ig_live["remote_id"], "ig_media_222")
        self.assertEqual(ig_live["published_url"], "https://www.instagram.com/reel/ABC/")

        # Webhook Bridge
        save_platform_config(
            "webhook",
            {"webhook_url": "https://webhook.local/cliphavoc", "webhook_token": "tok_abc", "send_mode": "multipart"},
            repo_root=str(self.root),
        )
        wh_live = publish_webhook(
            video_path=str(self.sample_mp4),
            metadata={"title": "Test Webhook"},
            dry_run=False,
            repo_root=str(self.root),
            http_fn=mock_http,
        )
        self.assertEqual(wh_live["remote_id"], "wh_333")
        self.assertEqual(wh_live["published_url"], "https://x.com/post/333")

    def test_3_publish_fastapi_endpoints(self):
        app = create_app(db_path=self.db_path, start_workers=False, repo_root=str(self.root))
        with TestClient(app) as client:
            r_acc = client.get("/api/publish/accounts")
            self.assertEqual(r_acc.status_code, 200)
            self.assertIn("youtube", r_acc.json()["accounts"])
            self.assertIn("instagram", r_acc.json()["accounts"])
            self.assertIn("webhook", r_acc.json()["accounts"])

            # Save webhook config
            r_cfg = client.post(
                "/api/publish/accounts/webhook/config",
                json={"webhook_url": "https://example.invalid/hook", "webhook_token": "sec123456", "send_mode": "json"},
            )
            self.assertEqual(r_cfg.status_code, 200)
            self.assertTrue(r_cfg.json()["accounts"]["webhook"]["connected"])
            # Ensure masked secret in overview response
            self.assertIn("...", r_cfg.json()["accounts"]["webhook"]["fields"]["webhook_token"])

            # Queue dry-run multi-platform publish jobs
            r_enq = client.post(
                "/api/publish/queue",
                json={
                    "clip_id": "clip_pub_1",
                    "platforms": ["youtube", "webhook"],
                    "title": "API Queue Test",
                    "caption": "Testing",
                    "visibility": "unlisted",
                    "mode": "now",
                    "dry_run": True,
                },
            )
            self.assertEqual(r_enq.status_code, 200)
            jobs = r_enq.json()["jobs"]
            self.assertEqual(len(jobs), 2)

            r_list = client.get("/api/publish/queue")
            self.assertEqual(r_list.status_code, 200)
            self.assertEqual(len(r_list.json()["jobs"]), 2)

            pub_id = jobs[0]["id"]
            r_can = client.post(f"/api/publish/queue/{pub_id}/cancel")
            self.assertEqual(r_can.status_code, 200)
            self.assertEqual(r_can.json()["job"]["status"], "canceled")

            r_ret = client.post(f"/api/publish/queue/{pub_id}/retry")
            self.assertEqual(r_ret.status_code, 200)
            self.assertEqual(r_ret.json()["job"]["status"], "scheduled")


if __name__ == "__main__":
    unittest.main()
