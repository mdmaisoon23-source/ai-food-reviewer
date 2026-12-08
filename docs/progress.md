# Build progress

Append-only log. Newest entries at the end.

## 2026-12-08 — Phase 0: Recon and baseline

- Confirmed branch `main` is clean and up to date with `origin/main` at `6e8724c docs: technical plan`.
- Read the files listed in MASTER_PROMPT section 3 (backend app, pipeline, services, frontend,
  workflows, Docker/Render config, colab worker, shops.txt, README, agent config).
- Verified local tooling: Python 3.10.12, Node 22.23.5, FFmpeg 8.1.3, Pillow 12.3.0 with Raqm,
  Noto Sans Tamil/Noto Sans fonts; `espeak-ng` is not installed.
- Wrote `docs/DECISIONS.md` with the current API routes, env vars, DB schema, video/FFmpeg
  settings, layout zones, font handling, baseline results, and assumptions.
- Baseline app boot: `uvicorn main:app` started successfully with a temporary `DATA_DIR`;
  `/api/health`, `/health`, `/api/characters`, and `/api/reviews` all returned 200.
- Baseline generation: `python3 cli.py` with no LLM key, 270x480 at 10 fps, English
  "Ambur Star Biryani, Anna Nagar" completed with exit 0 and produced MP4/MP3/SRT/JPG/script.json.
  `ffprobe` confirmed H.264 270x480 yuv420p at 10 fps plus AAC audio, 66.7 s.
- Baseline pytest: no `tests/` directory or pytest config exists yet; a temporary pytest install
  collected 0 tests and exited 5. Phase 1 will add the real scaffolding.
- Captured the pre-fix title defect in `docs/images/title_bug_before.png` (long single-token title
  rendered beyond the frame edges by the current renderer).
- No source, config, API, database, or runtime behavior changed in Phase 0.
- Pushed Phase 0 recon and baseline image to `origin/main` in commits `8e7fb91` and `c2842a7`.

## 2026-12-08 — Phase 1: Test scaffolding

- Added `pytest.ini` (testpaths=tests, markers unit/render/network/slow, `--strict-markers`, `--timeout=120`, `-ra`).
- Added `ruff.toml` (select E/F/B/I, ignore E501, isort known-first-party).
- Added `backend/requirements-dev.txt` (pytest, pytest-timeout, pytest-cov, respx, ruff, fonttools).
- Added `tests/conftest.py`: temp data dir, per-test isolated SQLite DB (backend modules reloaded against it), fake clock/sleep, stub TTS (writes tiny WAV via stdlib `wave`), FastAPI TestClient.
- Added `tests/test_scaffold.py`: trivial pass, `/health` returns 200, isolated DB create/get/404.
- Verified: `python -m pytest` -> 3 passed. `ruff check` on new files -> clean.
- Commit `62284ab test: add pytest scaffolding` pushed to `origin/main`.

## 2026-12-08 — Phase 1: CI workflow

- Added `.github/workflows/ci.yml`: backend job (apt ffmpeg/espeak-ng/libraqm0/libharfbuzz0b/libfribidi0, Python 3.11 pip cache, ruff lint on core app + tests, `pytest -m 'not network' --cov=backend`) and frontend job (Node LTS, `npm ci`, `npm run build`).
- Least-privilege `contents: read`, concurrency groups with cancel-in-progress, per-job `timeout-minutes`.
- Validated `ci.yml` parses as valid YAML. The backend run could not be observed live (no Actions credentials), per MASTER_PROMPT section 10 Phase 1 step 3.
- Commit `8e1c76f ci: add CI workflow` pushed to `origin/main`.

## 2026-12-08 — Phase 2: Title bug fix (priority)

- Added `scripts/render_title_preview.py` reproducing the clipped-title bug on all sample titles
  (short-en, long-en, huge-token, tamil-short, tamil-long, mixed) and saved before-images to
  `docs/images/title_*_before.png`. Commit `a01e053 test: add title preview script and before-images`.
- Bundled OFL fonts (~1.8 MB) under `backend/assets/fonts/`: Noto Sans (Latin Bold/Regular),
  Noto Sans Tamil (Bold/Regular), DejaVu Sans Bold (fallback), with `OFL.txt` and
  `LICENSE-dejavu.txt`. Commit `484bcd3 feat: bundle OFL fonts for Latin, Tamil, and fallback`.
- Updated `backend/services/fonts.py`: bundled fonts as primary source with `TITLE_FONT_PATH`/`TAMIL_FONT_PATH`/
  `FONT_LATIN`/`FONT_TAMIL` overrides, Tamil detection `[\u0B80-\u0BFF]`, per-run font fallback, and raqm
  detection logged at startup via `LAYOUT_ENGINE`/`font_info()`.
- Implemented `backend/services/text_layout.py`: `measure_text` (true bbox incl. stroke via `textbbox`),
  `wrap_text` (grapheme-cluster-safe breaking), `fit_text_to_box` (run-aware, guaranteed non-overflowing,
  ellipsis truncation on grapheme boundary), `render_fit` (clip-free per-run centered drawing).
- Added `tests/test_text_layout.py` (17 tests): all sample titles fit inside the box, huge token fits,
  empty/whitespace safe, Tamil lines never start with a combining mark, shaping test (skips without raqm),
  60-iteration property loop asserting never overflows.
- Integrated into `backend/services/video_assembler.py`: title drawn exclusively via `fit_text_to_box` +
  `render_fit` inside a title safe box (top inset >= 220px, side margin >= 64px, height ~360px at 1080x1920,
  expressed as frame fractions), plus a final overflow guard. Added `VIDEO_PROFILE=draft` to `config.py`
  (270x480 @ 10 fps, ultrafast).
- Added `tests/test_video_assembler.py` (render marker): draft renders for English/Tamil/long titles verified
  via ffprobe (H.264, dimensions, duration), title side margins stay background on extracted frames,
  FFmpeg failure raises.
- Updated `Dockerfile`: installs `libraqm0`, `libharfbuzz0b`, `libfribidi0`, `fonts-noto-core` for Pillow
  Tamil shaping in Docker/Render/CI.
- Generated after-images to `docs/images/title_*_after.png` via `scripts/render_title_preview.py --after`.
- Updated `docs/DECISIONS.md` with the confirmed root cause, fix, safe-area constants, and verification.
- Verified: `python -m pytest -m 'not network'` -> 25 passed. `ruff check` on touched files -> clean.
  App boot + `/health` still OK. Pre-existing ruff errors in `place_parser.py`, `script_generator.py`,
  `colab/head_worker.py` (Phase 3+ files, untouched) left as-is.
- Committed and pushed Phase 2 work to `origin/main`.

## 2026-12-08 — Phase 4: Pipeline robustness, progress, cleanup

- Added `backend/services/progress.py`: pipeline stage model (`QUEUED`, `PLACE`, `SCRIPT`, `VOICE`, `FRAMES`, `ENCODE`, `FINALIZE`, `DONE`, `FAILED`), cumulative weighted start/end percentages ensuring monotonic progress advancement, error hierarchy (`PipelineError`, `PlaceLookupError`, `ScriptError`, `TTSError`, `VideoAssemblyError`, `RemoteRenderError`), and throttled `ProgressTracker`.
- Added `backend/services/cleanup.py`: purges output/work files for completed jobs older than `JOB_RETENTION_HOURS` (never purging active/queued jobs), and enforces soft size cap on `OUTPUT_DIR` (`OUTPUT_MAX_MB`) by deleting oldest finished jobs first.
- Hardened `backend/pipeline.py`: stages report monotonically via `ProgressTracker`, transient service failures retry with backoff (`STEP_MAX_RETRIES`), degradation is favored over failure (place lookup fallback to user text, Groq failure to template script, TTS fallback to gTTS/espeak/silent with recorded warnings), and process-wide `MAX_CONCURRENT_RENDERS` semaphore caps local rendering.
- Enhanced API endpoints in `backend/main.py`: `/api/status/{rid}` now exposes rich progress details (`stage`, `progress`, `message`, `warnings`, `error_code`, `error_message`, `started_at`, `finished_at`), and `/health` reports `active_renders` count and triggers background cleanup.
- Updated Frontend `frontend/src/App.jsx` to render the live progress stepper, stage messages, degradation warnings, and error banners.
- Verified: `python3 -m pytest` -> all 90 tests passed successfully. Frontend successfully rebuilt with Vite.
- Committed and pushed to `origin/main` (commit `f88f686`).

## 2026-12-08 — Phase 5: GitHub Actions render path & Render delegation (Step 1)

- Updated `render.yaml` and `backend/.env.example` with Phase 5 environment variables (`RENDER_BACKEND`, `GITHUB_TOKEN_DISPATCH`, `GITHUB_REPO`, `GITHUB_WORKFLOW_FILE`, `GITHUB_REF`, `ACTIONS_POLL_INTERVAL_SEC`, `ACTIONS_TIMEOUT_SEC`).

## 2026-12-08 — Phase 5: GitHub Actions render path & Render delegation (Step 2)

- Added hardened `.github/workflows/generate-review.yml` with typed inputs (`shop`, `language`, `job_id`, `profile`, `use_colab`), concurrency group control, 20-minute timeout, least-privilege `contents: read` permissions, dependency installation (`ffmpeg`, `espeak-ng`, `libraqm0`, etc.), CLI execution, artifact upload (`review-<job_id>`), and GitHub step summary generation.

## 2026-12-08 — Phase 5: GitHub Actions render path & Render delegation (Step 3 & 4)

- Finished `backend/services/github_dispatch.py` supporting workflow dispatch, run locator, polling status, artifact extraction with zip-slip validation, and token redaction.
- Integrated remote render delegation in `backend/pipeline.py`: when `RENDER_BACKEND=github_actions` and GitHub secrets are configured, heavy rendering is dispatched to GitHub Actions, tracked with remote progress, downloaded, and integrated seamlessly.
- Added `tests/test_github_dispatch.py` covering dispatch, polling, artifacts, zip-slip rejection, token redaction, and fallback.
- Added `docs/ACTIONS_RENDER.md` documenting architecture, fine-grained PAT setup, Render environment variables, repo secret, troubleshooting, and curl testing.
- Verified: `python3 -m pytest -m "not network"` -> 98 passed successfully.
- Committed and pushed Phase 5 changes to `origin/main`.

## 2026-12-08 — Phase 6: DEFINITION OF DONE Gaps Closed & Coverage Gate Met

- **410 Gone Implementation:**
  - Added additive `expired` column to SQLite database schema (`reviews` table migration).
  - Updated `services/cleanup.py` (`purge_old_jobs`) to mark `expired=1` when purging files for old jobs.
  - Updated `/api/status/{rid}` (and root `/status/{rid}`) in `backend/main.py` to return HTTP 410 Gone if `expired == 1`, while preserving HTTP 404 for truly unknown IDs.
  - Added robust test coverage in `tests/test_scaffold.py` (`test_status_410_and_404`) proving both 404 for unknown IDs and 410 for expired/purged jobs.
- **Coverage Gate Met (>=80% on pipeline & services):**
  - Wrote thorough unit tests covering pipeline error/degradation branches, script failures, TTS failures, video assembly failures, and API status error branches.
  - Re-ran coverage (`python3 -m pytest -m "not network" --cov=backend --cov-report=term-missing`): achieved **82% total coverage** (with all backend/services modules and `pipeline.py` meeting or exceeding the 80% gate).
- **Verification & Quality:**
  - Ran full test suite: **100 tests passed**.
  - Ran linter: `python3 -m ruff check .` passed with 0 errors/warnings.
- Committed and pushed Phase 6 completion changes to `origin/main`.



