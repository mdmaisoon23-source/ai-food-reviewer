# Technical Plan: AI Food Reviewer Engine

Based on MASTER_PROMPT.md sections 2-10 (section 10 = build phases). This plan only adds docs/plan.md; no source code is modified here.

## Current file tree (one line per dir)
.github/workflows/        generate-review.yml
backend/                  main.py pipeline.py config.py database.py cli.py requirements.txt .env.example assets/
backend/services/         script_generator.py tts_service.py video_assembler.py characters.py fonts.py place_parser.py
backend/assets/           README.md
colab/                    head_worker_colab.ipynb head_worker.py
docs/                     (empty)
frontend/                 index.html package.json vite.config.js tailwind.config.js postcss.config.js src/{App.jsx,main.jsx,index.css}
root                      Dockerfile render.yaml shops.txt README.md AGENTS.md MASTER_PROMPT.md PROGRESS.md

## Phase 0: Recon & baseline (no behavior change)
Files: docs/DECISIONS.md (NEW), docs/images/title_bug_before.png (NEW)
Tests: uvicorn boot check; pytest (baseline); one local generation; save clipped-title before-image
Commit: docs: add decisions log and baseline recon

## Phase 1: Test scaffolding
Files: pytest.ini (NEW), ruff.toml (NEW), backend/requirements-dev.txt (NEW), tests/conftest.py (NEW), tests/test_scaffold.py (NEW), .github/workflows/ci.yml (NEW)
Tests: pytest, ruff check ., npm ci && npm run build
Commits: test: add pytest scaffolding; ci: add CI workflow

## Phase 2: Title bug fix (priority)
Files: scripts/render_title_preview.py (NEW), backend/assets/fonts/*.ttf + licenses (NEW), backend/services/fonts.py, backend/services/text_layout.py (NEW), backend/services/video_assembler.py, Dockerfile
Tests: tests/test_text_layout.py (NEW), tests/test_video_assembler.py (render marker), before/after PNGs in docs/images/
Commits: fix: title clipped; feat: text_layout; chore(docker): raqm/fonts

## Phase 3: Services hardening
Files: backend/services/retry.py (NEW), backend/services/place_parser.py, backend/services/script_generator.py, backend/services/tts_service.py
Tests: tests/test_retry.py, tests/test_place_parser.py, tests/test_script_generator.py, tests/test_tts_service.py (pytest -m "not network")
Commits: feat: retry; feat: place_parser; feat: script_generator; feat: tts_chain

## Phase 4: Pipeline robustness, progress, cleanup
Files: backend/services/progress.py (NEW), backend/services/cleanup.py (NEW), backend/pipeline.py, backend/database.py (additive migration), backend/main.py (health + status fields), frontend/ (progress UI)
Tests: tests/test_pipeline.py, tests/test_cleanup.py, tests/test_api.py (legacy DB fixture), npm run build
Commits: feat: progress model; refactor: pipeline stages; feat: cleanup; feat: api health/status

## Phase 5: GitHub Actions path & Render delegation
Files: .github/workflows/generate-review.yml, backend/services/github_dispatch.py (NEW), docs/ACTIONS_RENDER.md (NEW), render.yaml, .env.example
Tests: tests/test_github_dispatch.py (mocked HTTP); local draft render of the exact CLI the workflow calls
Commits: ci: harden generate-review.yml; feat: github_dispatch; docs: ACTIONS_RENDER.md

## Phase 6: Docs & final verification
Files: docs/TESTING.md (NEW), docs/COSTS.md (NEW), README.md update
Tests: full clean run (pip install, ruff check ., pytest -m "not network" --cov, pytest -m render, npm ci && npm run build, docker build .); two real full-profile sample videos (EN + TA)
Commits: docs: final testing/costs docs; chore: release prep

Detail lives in MASTER_PROMPT.md; this file is the index only.
