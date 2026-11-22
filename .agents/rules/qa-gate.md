---
trigger: always_on
---

# Mandatory UI QA Gate
After completing ANY frontend (`studio/`), Remotion (`remotion/`), or Studio API (`workflow/studio_server.py`) change:
1. Ensure both FastAPI (`127.0.0.1:8787`) and Vite (`127.0.0.1:5173`) are running with the latest code.
2. Invoke the `ui-qa-auditor` subagent via `invoke_subagent` against `http://127.0.0.1:5173` before claiming the task is finished.
3. If `ui-qa-auditor` returns **FAIL** with any Critical or High bugs, fix those exact `file:line` issues and re-run `ui-qa-auditor` until it passes (or explicitly list any remaining blockers).
4. Always append the `ui-qa-auditor` subagent's **Final Report** verbatim at the end of your final response to the user.
