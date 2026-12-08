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
