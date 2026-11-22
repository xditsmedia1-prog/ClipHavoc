---
name: ui-code-qa
description: Adversarial UI and Code Quality Assurance Specialist that rigorously audits the Studio UI (http://127.0.0.1:5173), Remotion compositions, and Python backend for visual defects, layout overflows, console errors, broken reactivity, audio compliance, and TypeScript compile failures.
---

# UI + Code QA Auditor Guide

This skill guides the adversarial audit of the ClipHavoc Studio Web UI, Remotion rendering engine, and Python pipeline backend.

## 1. Audit Scope & Gate Checklist

### A. Static Code Gates
- `studio/`: Run `npx tsc --noEmit` -> Must pass with 0 errors.
- `remotion/`: Run `npx tsc --noEmit` -> Must pass with 0 errors.
- Working tree cleanliness: No temporary `.py` test files or exposed credentials.

### B. Backend Health & Contract Verification
- `GET http://127.0.0.1:8787/api/projects`: Must return valid project array with companion metadata.
- `GET http://127.0.0.1:8787/api/presets`: Must return 6 ordered presets (`reach_zero_logo`, `glow_pill`, `viral_pop`, `minimal_bar`, `clean_authority`, `gaming_hype`).
- `POST http://127.0.0.1:8787/api/style-prompt`: Must return structured actions, summary, diff, and preserve active word highlight colors.
- `POST http://127.0.0.1:8787/api/projects/{id}/auto-switch`: Must return alternating `fullscreen_cam` and `fullscreen_gameplay` slices with $\ge 1.4\text{s}$ shot hold.

### C. Live Studio UI Audit (http://127.0.0.1:5173)
Execute automated or live interactive checks using Playwright or Chrome DevTools:
1. **Console & Errors:**
   - Zero `Uncaught (in promise)` or React rendering error boundaries.
   - Zero missing resource 404s for audio/video assets.
2. **Monitor & Canvas Manipulation:**
   - 100% full-bleed blur backdrop with zero black bars in `blurred_pillarbox`.
   - Seam divider bar strictly hidden in `blurred_pillarbox`, `fullscreen_cam`, `fullscreen_gameplay`, and `smart_switch`.
   - Free 2D drag for captions and hook card with magnetic center snapping ($X=540, Y=960$).
   - Live X/Y coordinate readout in top-left corner only while dragging. Zero opaque sticker pills covering the video.
3. **Typography & Styling:**
   - Captions stay within `CENTER_W = 696px`.
   - Adding a white hook card MUST NOT change subtitle active word color to white.
4. **Timeline & Reactivity:**
   - Timeline playhead needle animates smoothly at 60fps without lagging.
   - Default timeline zoom is `2.5x`.
   - Layout slices are color-coded: Amber (`FULL CAM`), Blue (`FULL GAME`), Purple (`BLUR 16:9`), Teal (`50/50`).

## 2. Standardized Audit Output Report Format

Each audit MUST conclude with an actionable Markdown report:

```markdown
# Studio UI & Code Quality Audit Report

### 1. Executive Summary
- Overall Status: PASS | WARN | FAIL
- Timestamp: <ISO-8601>
- Environment: Windows 11 · Chrome · Remotion 4.0 · Vite 5 · FastAPI

### 2. Audit Matrix
| Verification Area | Check Target | Observed Behavior | Status |
| :--- | :--- | :--- | :--- |
| TypeScript Compiler | studio/ & remotion/ | 0 errors | PASS |
| Backend API | Endpoints 200 OK | All endpoints healthy | PASS |
| Browser Console | 0 errors / rejections | Clean console | PASS |
| 9:16 Canvas & Guides | Safe-zone & full-bleed | 0 black bars, zero blocking stickers | PASS |
| 2D Direct Drag | Captions & Hook Card | Smooth 2D drag with top-left readout | PASS |
| Timeline & Playhead | 60fps decoupled needle | 2.5x default zoom, color-coded slices | PASS |

### 3. Detected Issues & Regressions
(None or detailed breakdown with file links and repro steps)

### 4. Verdict & Recommendations
```
