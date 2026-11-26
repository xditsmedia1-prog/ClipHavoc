# ClipHavoc Agent Setup Prompt

Copy and paste the prompt below into **Cursor**, **Antigravity**, or **VS Code Copilot / Agent** if you want an AI coding assistant to install, configure, and troubleshoot ClipHavoc for you automatically.

---

```text
You are helping me set up and launch ClipHavoc from this repository root.
Work step-by-step and do NOT guess paths or hardcode any personal usernames or drive letters.

1. CHECK & INSTALL PREREQUISITES:
   - Verify Python 3.10-3.12 (`py -3.12` preferred), Node.js >= 18, and `ffmpeg` on PATH.
   - If any prerequisite is missing on Windows, show me the exact `winget` command (`Python.Python.3.12`, `OpenJS.NodeJS.LTS`, or `Gyan.FFmpeg`) and pause until installed.

2. RUN 1-CLICK INSTALLER:
   - Run `scripts/install.ps1` (or `ClipHavoc-Setup.bat`) from the repo root.
   - Ask me which drive/folder to use for AI model weights (`HF_HOME` and `TORCH_HOME`) so `C:` does not fill up (prefer `D:\ai-cache` if `D:` exists, otherwise the repo drive).
   - Confirm `.venv`, `remotion/node_modules`, `studio/node_modules`, `studio/dist`, and `.env` were created cleanly.

3. CONFIGURE API KEYS SAFELY (`.env` ONLY):
   - Open `.env` (never commit `.env` or share secrets in logs) and ask me for whichever keys I want to enable:
     * Required for AI hooks / caption repair / Studio AI edits: `GEMINI_API_KEY` (or `GROQ_API_KEY`, or confirm local Ollama).
     * Optional for Live Radar VOD discovery: `YOUTUBE_API_KEY`.
     * Optional for Publish Portal auto-posting:
       - YouTube Shorts OAuth: `GOOGLE_CLIENT_ID` & `GOOGLE_CLIENT_SECRET`
       - Instagram Reels (Business/Creator account required): `IG_USER_ID` & `IG_ACCESS_TOKEN`
       - Multi-Platform Webhook (n8n/Make/Discord/etc.): `PUBLISH_WEBHOOK_URL` (+ optional `PUBLISH_WEBHOOK_TOKEN`)

4. VERIFY HEALTH & UNIT TESTS:
   - Run `.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_step*.py" -v` and confirm all tests pass.
   - Run `npx.cmd tsc --noEmit` inside `remotion/` and `studio/` and confirm zero TypeScript errors.

5. LAUNCH CLIPHAVOC STUDIO:
   - Start Studio via `ClipHavoc-Start.bat` (or `.\.venv\Scripts\python.exe workflow/studio_server.py`) and verify `http://127.0.0.1:8787/api/health` returns HTTP 200.

6. COMMON TROUBLESHOOTING GUIDE (apply if any issue occurs):
   - "yt-dlp 403 / Sign in to confirm you're not a bot": Guide me to export a fresh browser `cookies.txt` to the repo root (already gitignored) or install Deno so yt-dlp JS challenges solve cleanly.
   - "CUDA / VRAM out of memory": Verify NVIDIA drivers + `nvidia-smi`; ClipHavoc auto-steps down Whisper (`large-v3` -> `turbo` -> `base`) and falls back to `libx264` CPU encoding when needed.
   - "Instagram Reels publish error": Remind me that Instagram Graph API only works on Instagram Business/Creator accounts connected to a Facebook Page.
   - "Running out of disk space": Run `.\.venv\Scripts\python.exe workflow/cleanup.py --list` or use Studio's multi-select **Delete Selected** / **Clean Orphan Temp** buttons.
```
