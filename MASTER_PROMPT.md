# MASTER PROMPT: AI Food Reviewer Engine

> **Binding specification for the OpenCode autonomous coding agent.**
> Read this entire document before touching any file. Where this document and your own preferences conflict, this document wins. Where this document is silent, choose the simplest free, dependency-light option and record the decision in `docs/DECISIONS.md`.

---

## 0. NON-NEGOTIABLE OPERATING RULES

1. **Write every file in full.** No placeholders, no `...`, no `# rest of the code here`, no `TODO`, no `FIXME`, no `pass`-only stubs, no "left as an exercise". If you edit an existing file, output the complete final content or apply a precise edit that leaves the file fully working.
2. **Never break the deployed app.** This is an existing, deployed project. Every change must be backward compatible with the current API contract, current env vars, and current database file unless this document explicitly says otherwise. Database changes must be additive migrations, never destructive.
3. **Run the tests and fix every error before finishing.** After each phase, run the full test suite. A phase is not done until `pytest` exits 0 and the frontend build (`npm run build`) succeeds. If something fails, debug and fix it; never skip, xfail, or delete a test to get green (except tests that need a network or a binary, which must use the markers defined in section 9, with a clear skip reason).
4. **Commit and push after every small step.** One logical change = one commit. Use Conventional Commits (`fix:`, `feat:`, `test:`, `ci:`, `docs:`, `refactor:`, `chore:`). Run `git push` after every commit. Never batch a whole phase into one commit. If a push fails, resolve it (pull --rebase) and push again.
5. **100% free by default.** No paid API, paid service, credit card, or paid tier may be required for the default path. Optional paid or extra-quota integrations may exist only behind explicit env vars and must default to off.
6. **No secrets in the repo.** Never commit keys, tokens, or `.env` files. Read secrets from environment variables only. Never log secret values.
7. **Inspect before you change.** Before editing any file, read it. Before assuming a function signature, open the definition. Before adding a dependency, check whether `requirements.txt` already has an equivalent.
8. **Keep it runnable on Render free tier** (512 MB RAM, ephemeral disk, cold starts, request timeouts) and on GitHub-hosted `ubuntu-latest` runners.
9. **Final report.** When done, print a summary: what changed per phase, test results (counts passed/skipped), the commit list, and any manual steps the owner must do (for example setting GitHub secrets). Be honest about anything not verified.

---

## 1. BUSINESS CONTEXT

**Product:** AI Food Reviewer Engine, a tool for food bloggers and small content creators (including Tamil-language creators in India) that turns a shop name, area, or Google Maps link into a short, vlog-style food-review video ready for Instagram Reels, YouTube Shorts, and TikTok.

**Core flow:**

```
Shop name/area OR Google Maps link
   -> place lookup (Nominatim / link parsing)
   -> LLM script (Groq) with template fallback
   -> TTS voiceover (Edge-TTS -> gTTS -> espeak fallback chain)
   -> Pillow frames + FFmpeg assembly
   -> captioned 9:16 MP4 with an animated avatar character
```

**Business constraints:**
- Operating cost must stay at zero. The owner runs on free tiers only.
- Output quality is the product: titles, captions, and avatar must look professional on a phone screen. A cut-off title is a visible defect that makes videos unusable.
- Tamil text support is a core differentiator. Tamil glyphs must render correctly (complex-script shaping), not as boxes or broken conjuncts.
- Reliability matters more than features. Creators batch-generate videos from `shops.txt`; one failure must not kill the batch.

**Success criteria for this engagement:**
1. Titles are never clipped, for any length or script.
2. A real pytest suite exists and runs green locally and in CI, all free.
3. The GitHub Actions render path is verified and documented, and the Render app can optionally delegate renders to it.
4. Pipeline is robust: retries, clear errors, progress reporting, automatic cleanup.
5. Default path needs zero paid APIs.

---

## 2. CURRENT TECH STACK (DO NOT REPLACE)

| Layer | Technology |
|---|---|
| Frontend | React + Vite + Tailwind CSS (`frontend/`, entry `App.jsx`) |
| Backend | FastAPI (Python 3.11+), Uvicorn |
| Database | SQLite (file-based) |
| LLM | Groq API, model `openai/gpt-oss-120b`, with template-script fallback when no key or on failure |
| TTS | Edge-TTS (primary) -> gTTS (fallback) -> espeak/espeak-ng (last resort) |
| Video | Pillow for frames/text rendering + FFmpeg for assembly |
| Place lookup | Google Maps link parsing + OpenStreetMap Nominatim |
| Deploy | Docker on Render free tier (`render.yaml`, `Dockerfile`) |
| CI render | GitHub Actions `.github/workflows/generate-review.yml` |
| Optional GPU | Colab talking-head worker (`colab/`) |

Allowed new dev dependencies (all free/OSS): `pytest`, `pytest-asyncio` (only if needed), `httpx` (FastAPI TestClient dependency), `respx` or `pytest-httpx` (HTTP mocking), `pytest-timeout`, `pytest-cov`, `ruff` (lint), `fonttools` (font verification), `uharfbuzz` + `raqm`-capable Pillow OR an alternative described in Phase 1. Do not add any dependency that needs a paid license or API key.

---

## 3. PROJECT STRUCTURE

Existing files (inspect each before editing):

```
.
├── backend/
│   ├── main.py                  # FastAPI app, routes
│   ├── pipeline.py              # orchestration: place -> script -> tts -> video
│   ├── config.py                # env/config loading
│   ├── database.py              # SQLite access
│   ├── cli.py                   # CLI entry (batch from shops.txt)
│   └── services/
│       ├── script_generator.py  # Groq + template fallback
│       ├── tts_service.py       # Edge-TTS / gTTS / espeak chain
│       ├── video_assembler.py   # Pillow frames + FFmpeg
│       ├── characters.py        # avatar character drawing/animation
│       ├── fonts.py             # font discovery/selection
│       └── place_parser.py      # link parsing + Nominatim
├── frontend/                    # React/Vite/Tailwind app (App.jsx)
├── colab/                       # Colab worker + notebook
├── .github/workflows/generate-review.yml
├── Dockerfile
├── render.yaml
├── shops.txt
└── README.md
```

Target structure after this engagement (new items marked `NEW`):

```
.
├── backend/
│   ├── main.py
│   ├── pipeline.py
│   ├── config.py
│   ├── database.py
│   ├── cli.py
│   ├── services/
│   │   ├── script_generator.py
│   │   ├── tts_service.py
│   │   ├── video_assembler.py
│   │   ├── characters.py
│   │   ├── fonts.py
│   │   ├── place_parser.py
│   │   ├── text_layout.py          # NEW: shaping-aware text measuring, wrapping, fit-to-box
│   │   ├── progress.py             # NEW: job stage/progress model
│   │   ├── retry.py                # NEW: retry/backoff helper
│   │   ├── cleanup.py              # NEW: old-job-file cleanup
│   │   └── github_dispatch.py      # NEW: Actions dispatch + poll + artifact download
│   ├── assets/fonts/               # NEW: bundled OFL fonts (see Phase 1)
│   ├── requirements.txt            # existing; keep runtime deps only
│   └── requirements-dev.txt        # NEW: pytest and friends
├── tests/                          # NEW
│   ├── conftest.py
│   ├── fixtures/                   # NEW: small static fixtures (html/json samples)
│   ├── test_place_parser.py
│   ├── test_script_generator.py
│   ├── test_tts_service.py
│   ├── test_text_layout.py
│   ├── test_video_assembler.py
│   ├── test_pipeline.py
│   ├── test_cleanup.py
│   ├── test_retry.py
│   ├── test_github_dispatch.py
│   └── test_api.py
├── scripts/                        # NEW
│   ├── render_title_preview.py     # renders title-safe-area debug PNGs
│   └── fetch_fonts.sh              # NEW: documented font fetch (only if fonts not committed)
├── docs/                           # NEW
│   ├── DECISIONS.md
│   ├── ACTIONS_RENDER.md
│   └── TESTING.md
├── .github/workflows/
│   ├── generate-review.yml         # verified + hardened
│   └── ci.yml                      # NEW: tests + lint + frontend build
├── pytest.ini                      # NEW
├── ruff.toml                       # NEW
├── Dockerfile
├── render.yaml
├── shops.txt
└── README.md
```

If a path above conflicts with a path that already exists in a different form, keep the existing convention and note it in `docs/DECISIONS.md`.

---

## 4. ENVIRONMENT VARIABLES

Every variable must be read through `backend/config.py` (single source of truth), have a safe default, and be documented in `README.md`. **Do not rename existing variables.** Inspect `config.py` first and reconcile: keep whatever names already exist, and add only the new ones below.

### Existing (keep, verify, document; names may differ, so inspect `config.py`)
| Variable | Purpose | Default |
|---|---|---|
| `GROQ_API_KEY` | Groq free-tier key. If unset, use template script. | unset |
| `GROQ_MODEL` | Groq model id | `openai/gpt-oss-120b` |
| `DATABASE_URL` / DB path | SQLite file location | existing default |
| Output/data directory var | Where videos and temp files live | existing default |
| CORS/frontend origin var(s) | Allowed origins | existing default |
| Colab worker URL var(s) | Optional talking-head worker | unset (off) |

### New
| Variable | Purpose | Default |
|---|---|---|
| `RENDER_BACKEND` | `local` or `github_actions` | `local` |
| `GITHUB_TOKEN_DISPATCH` | Fine-grained PAT (Actions: read/write, Contents: read on the repo only) used to dispatch and poll workflow runs. Never required for the default path. | unset |
| `GITHUB_REPO` | `owner/name` of the public repo hosting the workflow | unset |
| `GITHUB_WORKFLOW_FILE` | Workflow filename | `generate-review.yml` |
| `GITHUB_REF` | Branch/ref to dispatch against | `main` |
| `ACTIONS_POLL_INTERVAL_SEC` | Poll interval | `10` |
| `ACTIONS_TIMEOUT_SEC` | Max wait for a dispatched render | `900` |
| `JOB_RETENTION_HOURS` | Delete job files older than this | `24` |
| `CLEANUP_INTERVAL_MINUTES` | Background cleanup cadence | `30` |
| `MAX_CONCURRENT_RENDERS` | Concurrency limit for local renders | `1` |
| `STEP_MAX_RETRIES` | Default retries per pipeline step | `2` |
| `NOMINATIM_USER_AGENT` | Required by Nominatim usage policy; descriptive UA with contact | sensible default, documented |
| `NOMINATIM_MIN_INTERVAL_SEC` | Rate-limit spacing (policy: max 1 req/sec) | `1.1` |
| `TITLE_FONT_PATH` / `TAMIL_FONT_PATH` (optional overrides) | Explicit font file overrides | unset (use bundled) |
| `TEST_LIVE_NETWORK` | `1` enables live-network tests | unset (off) |

Provide a complete `.env.example` listing all variables with comments and **no real values**. Add `.env` to `.gitignore` if not already there.

---

## 5. DETAILED FUNCTIONAL REQUIREMENTS

### 5.1 BUG FIX: Title text cut off at top of video (HIGHEST PRIORITY)

**Symptom:** The title drawn at the top of the 9:16 frame is clipped (cut off at an edge or extends beyond the frame), especially for long titles and for Tamil text.

**Frame spec:** 1080x1920 (9:16). Verify the actual resolution in `video_assembler.py` and keep it. Define constants for **safe areas** that respect social-app UI overlays: top safe inset >= 220 px (platform UI covers the top), side margins >= 64 px, and a defined title box (for example y from the top inset to a max height of ~360 px). Put these constants in one place and document them.

**Root-cause investigation (do this first, do not guess):**
1. Read `video_assembler.py`, `fonts.py`, `characters.py`. Find every place the title is drawn.
2. Reproduce with a script (`scripts/render_title_preview.py`) that renders title-only frames for these cases and saves PNGs to a temp folder:
   - short English ("Hot Chai Corner")
   - long English (80+ chars, multiple words, no natural short break)
   - one very long single word / URL-like string with no spaces
   - Tamil short and Tamil long (for example `சுவையான பிரியாணி கடை - அண்ணா நகர் சிறப்பு விமர்சனம்`)
   - mixed Tamil + English + emoji
3. Identify the actual cause(s). Likely candidates: single-line draw with no wrapping; anchor/baseline math that uses `text` coordinates instead of bounding boxes; font fallback lacking Tamil glyphs (tofu boxes, wrong metrics); missing complex-script shaping so Tamil measures narrower than it renders; fixed font size not scaled to length; text drawn before/under an overlay; stroke/outline not included in measured size. Record the confirmed root cause in `docs/DECISIONS.md`.

**Required behavior:**
- New module `backend/services/text_layout.py` providing:
  - `measure_text(text, font, stroke_width) -> (w, h)` using true bounding boxes **including stroke**, via `ImageDraw.textbbox` (and shaping-aware measurement when Raqm is available).
  - `wrap_text(text, font, max_width, stroke_width) -> list[str]` doing greedy word wrapping; **if a single token is wider than the box, break it by grapheme cluster** (not by code point, to avoid splitting Tamil conjuncts and combining marks incorrectly; use a regex `\X`-style grapheme split via the `regex` package, or implement cluster splitting that keeps combining marks (Unicode categories Mn/Mc/Me) attached to their base).
  - `fit_text_to_box(text, font_path, box_w, box_h, max_size, min_size, max_lines, stroke_width, line_spacing) -> FitResult` that binary-searches the largest font size whose wrapped, measured block fits the box. If even `min_size` does not fit at `max_lines`, truncate on a grapheme boundary and append an ellipsis `…`, and guarantee the result fits. **The function must never return something that overflows the box.**
  - Vertical and horizontal centering inside the box using measured bbox offsets, so glyph ascenders/descenders and stroke are never clipped.
- Title rendering in `video_assembler.py` must use `fit_text_to_box` exclusively, drawing on the safe-area box. A final **assertion/guard** (log a warning and re-fit smaller if violated) verifies the final rendered text bbox lies inside the frame minus margins.
- Add a text shadow/outline that is included in measurements.
- The same layout helper should be used for captions where it applies, keeping captions inside their own safe box (bottom area above the platform UI), but the title fix is the priority; do not regress existing caption behavior.

**Fonts and Tamil support:**
- Inspect `fonts.py`. Bundle open-license fonts in `backend/assets/fonts/` (SIL OFL only, so redistribution is free): a Latin display font and **Noto Sans Tamil** (or Noto Serif Tamil), plus a fallback with broad coverage. Keep total bundled font size small (a few MB). Commit the font files and their license texts. If committing binaries is undesirable, provide `scripts/fetch_fonts.sh` that downloads them in Docker build and CI, and make tests fail loudly with a helpful message if fonts are absent. Prefer committing the fonts so Docker/Render and Actions need no extra network step.
- `fonts.py` must: detect whether text contains Tamil (Unicode block U+0B80-U+0BFF), pick the Tamil font for those runs, and support **per-run font fallback** for mixed-script strings (Latin run -> Latin font, Tamil run -> Tamil font, emoji -> either drop with a warning or render with a color-emoji font if available; never render tofu boxes silently).
- Complex-script shaping: Tamil requires shaping (vowel signs reorder around consonants). Pillow only shapes correctly when built with **libraqm** (`ImageFont.Layout.RAQM`). Check `features.check("raqm")` at startup and log which layout engine is active. In the `Dockerfile` and CI, install `libraqm0`, `libharfbuzz0b`, `libfribidi0` (apt) and use a Pillow wheel that bundles raqm, or verify it is available. If RAQM is unavailable, fall back to basic layout but log a clear warning and surface it in the `/health` endpoint. Add a test that asserts shaped Tamil text measures differently from or consistently with the expectation, and that skips with a clear reason if raqm is unavailable in the environment.
- Dockerfile must install required fonts/libs for Pillow+raqm and FFmpeg. Verify the Docker image still builds within Render free-tier limits.

**Acceptance tests for the title fix** (automated, in `tests/test_text_layout.py` and `tests/test_video_assembler.py`):
- For each sample title above, `fit_text_to_box` result bbox is fully inside the title box (assert `left >= box.left`, `right <= box.right`, `top >= box.top`, `bottom <= box.bottom`).
- A rendered frame has **no non-background pixels** outside the allowed safe area for the title (render title on a known solid background, scan the edge margin strip, and assert all margin pixels equal the background).
- Single huge token (200 chars, no spaces) still fits (truncated with ellipsis or grapheme-broken).
- Empty string and whitespace-only title do not crash.
- Tamil title with combining vowel signs is not split mid-cluster (assert no wrapped line starts with a combining mark).

### 5.2 Place parsing and lookup (`place_parser.py`)

Inspect the existing behavior and keep it. Ensure and test:
- Accepts: plain shop name, "shop name, area", full `google.com/maps/place/...` URLs, `maps.app.goo.gl` and `goo.gl/maps` short links, URLs with `@lat,lng`, and `!3d..!4d..` data params.
- Short links: resolve by following redirects with a timeout (`httpx`, `follow_redirects=True`, max 5 hops, 8 s timeout). Handle failure gracefully by returning a typed error, not an exception leak.
- Name extraction from `/place/<Name>/` with URL-decoding (`%20`, `+`, Tamil percent-encoded UTF-8).
- Nominatim usage per policy: send `NOMINATIM_USER_AGENT`, enforce `NOMINATIM_MIN_INTERVAL_SEC` between calls (process-wide throttle), cache results in SQLite or an in-memory LRU for the process lifetime to avoid repeated calls, set a timeout and retry via `retry.py` on 429/5xx with backoff, and **never fail the whole pipeline if lookup fails**: return a minimal `Place(name=..., area=None, lat=None, lng=None, source="fallback")` so the script can still be generated from the user's text.
- Return a typed result (dataclass or Pydantic model) with `name`, `area`, `city`, `lat`, `lng`, `cuisine_hint` (if available from OSM tags), `source`.

### 5.3 Script generation (`script_generator.py`)

- Keep Groq as the primary path with the existing model. Add: request timeout, `retry.py` with exponential backoff and jitter on 429/5xx/timeouts (honor `Retry-After` when present), JSON-or-text output validation, and a clear exception type when exhausted.
- **Template fallback** must activate when: no key, Groq error after retries, malformed/empty output, or output failing validation. The fallback must produce a deterministic-enough, well-formed script (title, hook, 3-5 body lines, closing line) in English and in Tamil when requested, without any network.
- Validate every script (from either path) with one function: required fields present, title length bounded (truncate sensibly, since the layout fitter is the last line of defense, not the first), total spoken length within the target duration (for example 20-45 seconds at a speaking rate constant), no empty segments, no raw markdown/control characters that would break TTS or captions. Strip emojis from the TTS text but allow in captions only if the font path can render them (otherwise strip).
- Never log or leak the API key.

### 5.4 TTS service (`tts_service.py`)

- Fallback chain: **Edge-TTS -> gTTS -> espeak/espeak-ng**. Each step has its own timeout and uses `retry.py` where transient errors are plausible (not for espeak). The service returns an object with `audio_path`, `engine_used`, `duration_sec`, and `attempts` (list of engine -> error string).
- Voice selection by language (English / Tamil). Defaults: Edge-TTS Tamil voice such as `ta-IN-PallaviNeural`/`ta-IN-ValluvarNeural`, English Indian voice such as `en-IN-NeerjaNeural`; gTTS `lang="ta"` / `"en"`. espeak-ng supports `ta`; handle the case where espeak is not installed (clear error, not a crash during import).
- Output normalization: convert to a consistent format (for example 44.1 kHz mono wav/mp3) via FFmpeg and measure duration with `ffprobe`. Fail clearly if the resulting file is empty or shorter than a minimal threshold.
- Everything async/blocking is handled consistently with the rest of the pipeline (do not call `asyncio.run` inside a running event loop; inspect how Edge-TTS is currently invoked and keep that correct).

### 5.5 Video assembly (`video_assembler.py`, `characters.py`)

- Keep output: 1080x1920 H.264 MP4 with AAC audio, `yuv420p`, `+faststart`, constant frame rate (for example 30 fps; keep the existing value).
- Add a **fast/tiny mode** used by tests and available via config (`VIDEO_PROFILE=draft`): for example 270x480, 10 fps, `ultrafast` preset, so the test render completes in a few seconds on a CI runner. All layout math must scale from the frame size (use fractions or a scale factor), so draft and full render are geometrically consistent. This also verifies that the title safe-area logic is resolution-independent.
- FFmpeg invocation: build argument lists (never shell strings), capture stderr, enforce a timeout, and raise a typed `VideoAssemblyError` including the last N lines of stderr. Verify the output with `ffprobe` (has video + audio stream, duration approximately equals the audio duration within tolerance).
- Captions: time-aligned to the script segments/word timing already in use; stay in the caption safe box; use the same `text_layout` helper.
- Avatar: keep existing animation; make sure it never overlaps the title box or caption box (document the layout zones: title zone top, avatar middle, captions lower).
- Temp frames: written to a per-job temp directory and removed in a `finally` block even on error.

### 5.6 Pipeline robustness (`pipeline.py`, `retry.py`, `progress.py`, `cleanup.py`)

**Retry/error handling**
- `retry.py`: a small, well-tested helper `retry(callable, attempts, base_delay, max_delay, jitter, retry_on=(...), on_retry=callback)`, with a decorator form for sync, plus an async variant if the code base is async. Deterministic when jitter is disabled (tests inject a fake sleep).
- Define a typed error hierarchy: `PipelineError` -> `PlaceLookupError`, `ScriptError`, `TTSError`, `VideoAssemblyError`, `RemoteRenderError`. Each carries `stage`, a **user-safe message**, and a **developer detail** (not shown to end users in API responses).
- Each pipeline stage is wrapped: transient failures retry up to `STEP_MAX_RETRIES`; non-transient failures fail fast. Degradation is preferred over failure: place lookup failure -> use raw text; Groq failure -> template; Edge-TTS failure -> gTTS -> espeak; Colab talking-head unavailable -> standard avatar render. Record every degradation in the job record (`warnings` list) so the UI can show "used fallback voice".
- Batch/CLI: a failure for one shop is recorded and the batch continues; the CLI exit code is non-zero if any item failed, and prints a final summary table.

**Progress reporting**
- `progress.py`: a stage enum/ordered list: `queued -> place -> script -> voice -> frames -> encode -> finalize -> done | failed`, each with a weight so overall percent is monotonic and meaningful (for example place 5, script 15, voice 20, frames 35, encode 20, finalize 5).
- The pipeline updates the job row in SQLite on each stage and on sub-progress within frames/encode (throttle DB writes to avoid hammering SQLite; for example at most 2/sec).
- Additive DB migration: columns `stage`, `progress_pct`, `message`, `warnings` (JSON text), `error_code`, `error_message`, `started_at`, `finished_at`, `render_backend`, `remote_run_id`. Migrate at startup with `ALTER TABLE ... ADD COLUMN` guarded by `PRAGMA table_info` checks, so existing deployed databases upgrade in place without data loss.
- API: the existing job-status endpoint(s) must keep their current fields and additionally return `stage`, `progress_pct`, `message`, `warnings`, `error`. The frontend shows a progress bar with the stage label and warnings (Tailwind, no new UI libs), and polls at a sensible interval with backoff. Do not break the existing UI flow.

**Cleanup**
- `cleanup.py`: delete job output/temp files older than `JOB_RETENTION_HOURS`, **but never delete files for jobs currently running** (check DB status), never delete outside the configured data directory (resolve and verify path containment, so no path traversal through DB-stored paths), and handle missing files without errors. Optionally keep DB rows but mark `files_purged=1`, and make download endpoints return a clear `410 Gone` for purged jobs instead of a 500.
- Run cleanup at startup and on a background interval (`CLEANUP_INTERVAL_MINUTES`) using a lightweight asyncio task in the FastAPI lifespan handler, with clean shutdown. Also expose a CLI command `python -m backend.cli cleanup`.
- Disk guard: on Render free tier the disk is small and ephemeral; also enforce a soft cap on total output directory size (delete oldest first beyond a configured MB cap, `OUTPUT_MAX_MB`, default 400).

**Concurrency**
- Limit concurrent local renders with a semaphore (`MAX_CONCURRENT_RENDERS`, default 1) so a free 512 MB instance is not OOM-killed. Excess jobs stay `queued` with a visible queue position.

### 5.7 GitHub Actions render path and Render delegation

**Part A: verify and harden the existing workflow** (`generate-review.yml`)
- Read the workflow. Make it triggerable via `workflow_dispatch` with typed inputs: `shop` (string, required), `language` (choice: en/ta), `job_id` (string, a correlation id), `profile` (choice: full/draft), `use_colab` (boolean, default false). Keep any existing triggers (for example a `shops.txt` push/schedule trigger) working.
- Steps: checkout -> setup Python (pip cache) -> `apt-get install` ffmpeg, espeak-ng, libraqm0, libharfbuzz0b, libfribidi0, fonts -> install `requirements.txt` -> run the CLI/pipeline for the input -> upload the MP4 (and a small `result.json` with metadata and warnings) as an artifact with `retention-days: 3` named `review-<job_id>` -> write a job summary (`$GITHUB_STEP_SUMMARY`) with stage timings and warnings.
- Use `concurrency` groups to avoid pile-ups, set `timeout-minutes` (for example 20), and use `permissions: contents: read` (least privilege).
- The `job_id` must be echoed in the **run name** (`run-name: render ${{ inputs.job_id }}`) so the backend can find the matching run reliably (see below).
- Pass `GROQ_API_KEY` from repository secrets (optional; template fallback works without it). No other secrets required.
- Verify YAML validity locally (use `actionlint` if installable via pip/go, otherwise a YAML parse plus careful review), and document how to dry-run. Note honestly in `docs/ACTIONS_RENDER.md` which parts were verified only statically versus actually executed, since the agent cannot trigger real Actions runs without credentials.
- Free-tier facts to document (verify against current GitHub docs before writing; do not state unverified numbers as fact): public repositories get free Actions minutes on standard hosted runners; artifacts have size/retention limits; `workflow_dispatch` via REST requires a token with the right scope.

**Part B: optional delegation from the Render app** (`backend/services/github_dispatch.py`)
- Enabled only when `RENDER_BACKEND=github_actions` **and** `GITHUB_TOKEN_DISPATCH` and `GITHUB_REPO` are set. Otherwise the local pipeline runs exactly as today. If delegation is requested but misconfigured, log a clear warning and fall back to local rendering (and record a warning in the job).
- Flow:
  1. **Dispatch:** `POST /repos/{owner}/{repo}/actions/workflows/{file}/dispatches` with `ref` and `inputs` (including `job_id`). Expect `204`. Use headers `Authorization: Bearer <token>`, `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`. (Verify the current API version header and endpoint shapes against GitHub's REST docs while implementing.)
  2. **Locate the run:** the dispatch endpoint returns no run id, so poll `GET /repos/{owner}/{repo}/actions/workflows/{file}/runs?event=workflow_dispatch&created=>=<dispatch_time-minus-skew>` and match the run by `display_title`/name containing the `job_id`. Handle eventual consistency (run may take seconds to appear), with a bounded wait.
  3. **Poll status** every `ACTIONS_POLL_INTERVAL_SEC` until `status == completed` or `ACTIONS_TIMEOUT_SEC` elapses; map `queued`/`in_progress` into pipeline progress (remote stages map to a coarse progress, indicated by `message`). Respect rate limit headers (`x-ratelimit-remaining`); back off on 403/429 using `retry-after`/reset time.
  4. **Download artifact:** `GET /repos/{owner}/{repo}/actions/runs/{run_id}/artifacts`, pick `review-<job_id>`, download the zip (`archive_download_url` redirects; follow redirects and keep the auth header only for the GitHub host), extract the MP4 and `result.json` safely (guard against zip-slip: validate member paths), and move into the normal output directory so the rest of the app (download endpoint, UI) works unchanged.
  5. **Failure handling:** conclusion other than `success` -> `RemoteRenderError` with the run URL in the developer detail; optionally **fall back to local render** if `ACTIONS_FALLBACK_LOCAL=1` (default 1, but skip the fallback when the instance is memory-constrained; document the tradeoff).
- Store `render_backend` and `remote_run_id` on the job row; expose the run URL in the job status payload when available.
- All HTTP interactions are unit-tested with mocked HTTP (no real GitHub calls in tests): happy path, run-not-found timeout, run failed, artifact missing, rate limited with retry, zip-slip attempt rejected, misconfiguration fallback.
- Token hygiene: never log the token; redact in error messages; document the minimal fine-grained PAT permissions and that it is stored only as a Render environment variable.

**Part C: documentation** (`docs/ACTIONS_RENDER.md`, linked from README)
- Architecture diagram (ASCII), step-by-step setup (create fine-grained PAT, set Render env vars, set repo secret), expected latencies (cold queue plus render), troubleshooting table (404 on dispatch = wrong file/ref; 403 = token scope; run never appears = ref/branch mismatch; artifact expired = retention), quota notes, and how to test the path manually using `curl`.

### 5.8 Free-only guarantee

- Default path: Groq free tier (optional key; works without), Edge-TTS (no key), gTTS (no key), espeak-ng, Nominatim (no key, with policy-compliant throttling and UA), Render free web service, GitHub Actions on a public repo, SQLite.
- Add a `docs/COSTS.md` (short): table of each external dependency, whether a key is needed, free-tier limits that are **known** (state "verify current limits" instead of guessing numbers), and what degrades if the limit is hit.
- Add a startup log line summarizing the active path: `LLM=groq|template TTS=edge|gtts|espeak RENDER=local|github_actions`.
- A CI test asserts that with **all** optional env vars unset the app boots and the pipeline completes end-to-end via template script + offline-capable TTS stub (see testing section). No test may require a paid key.
- Render free tier spins down after inactivity; document the cold-start behavior, and make sure the frontend handles a slow first request (loading state, retry) instead of showing a hard error.

---

## 6. API CONTRACT (BACKWARD COMPATIBLE)

Inspect `main.py` and list the current routes into `docs/DECISIONS.md` before changing anything. Preserve all existing routes, methods, request bodies, and response fields. Additions only:

- `GET /health` -> `{"status":"ok","version":..., "raqm": bool, "ffmpeg": bool, "espeak": bool, "llm": "groq|template", "render_backend": "...", "tts_engines": [...]}` (no secrets, no filesystem paths).
- Job status responses gain: `stage`, `progress_pct`, `message`, `warnings`, `error` (`{code, message}` user-safe), `render_backend`, `remote_run_url` (nullable), `queue_position` (nullable).
- Download of purged/expired job -> `410` with JSON message; unknown job -> `404`.
- Input validation (Pydantic): shop text length bounds (for example 2-200 chars), language enum, reject control characters; URL inputs restricted to `http/https`; return `422` with clear messages. No SSRF: when resolving short links, only follow to hosts that are Google Maps domains and refuse private/loopback IP targets.
- Consistent JSON error shape for failures; never leak stack traces to clients.

---

## 7. FRONTEND CHANGES (`frontend/`)

Minimal and safe:
- Show a progress bar with stage label, percent, and any `warnings` (for example "Using backup voice") using existing Tailwind styling.
- Show friendly error messages from `error.message`; show a "Retry" button on failure.
- Handle `410 Gone` ("This video has expired, please generate again").
- Handle cold start: first request failing/timeouts shows "Waking up the server, this can take ~30-60 seconds on the free plan" with automatic retry.
- Keep the Vite build green. Do not introduce new heavy dependencies. No frontend test framework is required, but `npm run build` must pass in CI.

---

## 8. DOCKER / RENDER

- `Dockerfile`: pin Python slim base; install `ffmpeg`, `espeak-ng`, `libraqm0`, `libharfbuzz0b`, `libfribidi0`, `fonts-noto-core` (and Tamil support if separate; bundled fonts remain the primary source); use `--no-install-recommends`, clean apt lists; install requirements with `--no-cache-dir`; run as a non-root user if feasible; healthcheck calls `/health`. Keep the image reasonably small; builds must succeed on Render free.
- `render.yaml`: keep free plan, add the new optional env vars with `sync: false` for secrets, set the health check path to `/health`.
- Do not add a persistent disk (paid on Render); rely on the cleanup and soft cap because storage is ephemeral. Document that videos are temporary and users should download promptly.

---

## 9. TESTING REQUIREMENTS

**Framework:** `pytest`, with config in `pytest.ini` (testpaths = `tests`, `-ra`, `--strict-markers`, default timeout via `pytest-timeout`, e.g. 120 s per test). Dev deps in `backend/requirements-dev.txt` (or root `requirements-dev.txt`; keep one convention and document it).

**Markers:** `unit` (default, offline, fast), `render` (invokes FFmpeg, tiny draft video, a few seconds), `network` (live external calls; skipped unless `TEST_LIVE_NETWORK=1`), `slow`. Register all markers.

**Global rules:** tests are **offline and deterministic by default**. No live calls to Groq, Edge-TTS, gTTS, Nominatim, GitHub, or Google. Use `respx`/`pytest-httpx`/monkeypatch. Use `tmp_path` and an isolated SQLite database per test. Provide a `conftest.py` with fixtures: temp data dir, temp DB, a settings override, a fake clock/sleep, a **stub TTS** that synthesizes a short valid WAV via FFmpeg `anullsrc`/`sine` or Python's `wave` module (so render tests do not depend on network TTS), and a FastAPI `TestClient`.

**Required test coverage (minimum):**

1. **`test_place_parser.py`**: plain names; "name, area"; full Maps URL with `/place/` and percent-encoded Tamil; `@lat,lng`; `!3d!4d`; short-link redirect resolution (mocked) including redirect loop/limit and timeout; non-Maps URL rejected; Nominatim success, empty result, 429 then success (retry), 5xx exhaustion -> fallback `Place`; throttle spacing honored (fake clock); cache hit avoids second HTTP call; User-Agent header present.
2. **`test_script_generator.py`** (template path primary): no key -> template; template output structure and validation for English and Tamil; deterministic seed behavior if applicable; Groq mocked success parsed; Groq 429 -> retried -> success; Groq exhausted -> template with warning recorded; malformed Groq output -> template; over-long script trimmed to duration target; control chars/markdown stripped; API key never appears in logs/exception text.
3. **`test_tts_service.py`**: chain order with mocks: Edge OK -> used; Edge fails -> gTTS used; both fail -> espeak used (skip if espeak-ng absent, otherwise mock the subprocess); all fail -> `TTSError` with `attempts` details; empty/too-short audio rejected; language -> voice mapping; duration measured via ffprobe (marker `render`) or via the stub.
4. **`test_text_layout.py`**: all title-fit acceptance tests from 5.1; wrap behavior; grapheme-safe breaking; ellipsis truncation guarantee; stroke included in measurement; Tamil shaping test (skip with reason if raqm missing); property-style loop over many random lengths/scripts asserting "never overflows".
5. **`test_video_assembler.py`** (`render` marker): draft-profile render of a tiny video with stub audio and an English title, a long title, and a Tamil title; verify with `ffprobe` that it has H.264 video + audio, correct dimensions for the profile, duration near the audio length; extract a frame (`ffmpeg -ss 0.5 -vframes 1`) and assert the title margin strip is clean (no clipped pixels) using Pillow; verify temp-dir cleanup after success **and** after forced failure; FFmpeg failure -> `VideoAssemblyError` with stderr tail.
6. **`test_pipeline.py`**: end-to-end with everything mocked except Pillow/FFmpeg (draft profile): stages progress monotonically 0 -> 100; warnings recorded for each degradation; a failing stage sets `failed` with user-safe error; batch continues past a failed item; semaphore limits concurrency; retries invoked the configured number of times.
7. **`test_cleanup.py`**: old files deleted, fresh kept, running-job files kept, path-traversal DB value ignored, missing file tolerated, soft size cap deletes oldest first, purged job download returns 410.
8. **`test_retry.py`**: backoff schedule (fake sleep), jitter bounds, non-retryable exceptions not retried, `Retry-After` honored, async variant if present.
9. **`test_github_dispatch.py`**: all scenarios listed in 5.7 Part B with mocked HTTP, including zip-slip rejection and token redaction in errors.
10. **`test_api.py`**: `/health`; create job (valid, invalid 422); job status shape includes new fields and keeps old fields; download 200 for ready job, 404 unknown, 410 purged; CORS headers; no stack trace leakage on forced internal error; DB migration test: start from a **legacy-schema database fixture** (old columns only), run startup migration, assert old rows intact and new columns present.

**Coverage target:** at least 80% line coverage on `backend/services/*` and `backend/pipeline.py`, measured with `pytest-cov`; report it, don't fake it. Do not pad coverage with meaningless tests.

**Local run commands** (document in `docs/TESTING.md` and README):
```
pip install -r backend/requirements.txt -r backend/requirements-dev.txt
pytest -m "not network"                # default offline run
pytest -m render                       # only tiny-render tests
TEST_LIVE_NETWORK=1 pytest -m network  # optional live checks
ruff check .
```

**CI (`.github/workflows/ci.yml`):**
- Triggers: `push`, `pull_request`.
- Jobs: `backend` (Python 3.11, apt install ffmpeg espeak-ng libraqm0 libharfbuzz0b libfribidi0, pip cache, `ruff check`, `pytest -m "not network" --cov`), `frontend` (Node LTS, `npm ci`, `npm run build`), optional `docker-build` job that builds the image without pushing (free, only if it fits in time).
- `permissions: contents: read`, `concurrency` with cancel-in-progress, `timeout-minutes` set on every job.
- Upload coverage and any failing-render debug PNGs as artifacts on failure.
- Must be green on a fresh clone using only free runners.

---

## 10. STEP-BY-STEP BUILD PHASES

Execute strictly in order. After each phase: run `pytest` (and `npm run build` where the frontend changed), fix all failures, commit in small steps, push after every commit.

### Phase 0: Recon and baseline (no behavior changes)
1. `git status`, `git log -5`, ensure you are on the correct branch (create `feat/hardening` from `main` if the owner's workflow allows; otherwise work on `main` with small commits). Pull latest.
2. Read every file listed in the structure. Write `docs/DECISIONS.md` with: current API routes, current env vars (as found in `config.py`), DB schema (as found in `database.py`), frame size/fps/FFmpeg args, font handling, and the list of assumptions.
3. Verify the app starts locally (`uvicorn`), run one local generation if tools exist, and record the baseline behavior including a screenshot/frame of the clipped-title bug saved to `docs/images/title_bug_before.png`.
4. Commit: `docs: add decisions log and baseline recon`.

### Phase 1: Test scaffolding
1. Add `pytest.ini`, `ruff.toml`, `backend/requirements-dev.txt`, `tests/conftest.py` with the fixtures from section 9 (temp dirs, isolated DB, stub TTS, fake clock, TestClient).
2. Add a first trivial passing test and make sure `pytest` runs from a fresh checkout.
3. Add `.github/workflows/ci.yml` (backend + frontend jobs). Push and confirm the workflow file is valid YAML; if you cannot observe the run, say so in the final report.
4. Commits per file group: `test: add pytest scaffolding`, `ci: add CI workflow`.

### Phase 2: Title bug fix (priority)
1. Add the title preview script and reproduce the bug on all sample titles; save before-images.
2. Add bundled fonts and licenses; update `fonts.py` (script detection, per-run fallback, raqm detection and logging).
3. Implement `text_layout.py` with full unit tests (write tests first where practical).
4. Integrate into `video_assembler.py` (title and captions), parameterize by frame size/profile, add the draft profile.
5. Add the draft-render tests with edge-pixel assertions; run `scripts/render_title_preview.py` for after-images saved to `docs/images/`.
6. Update `Dockerfile` for raqm/fonts. Commit steps: `fix: ...`, `feat: add text_layout`, `test: ...`, `chore(docker): ...`.

### Phase 3: Services tests and hardening
1. `retry.py` + `test_retry.py`.
2. `place_parser.py` improvements (throttle, cache, SSRF guard, typed result) + `test_place_parser.py`.
3. `script_generator.py` validation/retry + `test_script_generator.py`.
4. `tts_service.py` chain result object + `test_tts_service.py`.
5. Fix real bugs the tests uncover; do not weaken tests to hide them.

### Phase 4: Pipeline robustness, progress, cleanup
1. Error hierarchy, stage/progress model, additive DB migration (+ legacy DB fixture test).
2. Refactor `pipeline.py` to use stages, retries, degradations/warnings, semaphore.
3. `cleanup.py`, startup/background task, `410` handling, CLI `cleanup` command, batch summary and exit code.
4. API field additions and `/health`; `test_pipeline.py`, `test_cleanup.py`, `test_api.py`.
5. Frontend progress UI, 410 and cold-start handling; `npm run build` green.

### Phase 5: GitHub Actions path and Render delegation
1. Rework `generate-review.yml` per 5.7 Part A; validate YAML; test the CLI path it invokes locally with draft profile to make sure the exact commands work.
2. Implement `github_dispatch.py` and the pipeline integration with fallback; `test_github_dispatch.py` with mocked HTTP.
3. Write `docs/ACTIONS_RENDER.md`, update `render.yaml` and `.env.example`.
4. Be explicit in docs about what was statically verified versus executed.

### Phase 6: Docs and final verification
1. `docs/TESTING.md`, `docs/COSTS.md`, README overhaul (setup, env vars table, architecture, free-tier notes, Actions delegation, troubleshooting, tamil font notes).
2. Full clean run: fresh virtualenv, `pip install`, `ruff check .`, `pytest -m "not network" --cov`, `pytest -m render`, `npm ci && npm run build`, `docker build .` if Docker is available.
3. Generate one real full-profile sample video locally for an English title and one Tamil title, inspect extracted frames, and confirm the title is fully visible. Save frames in `docs/images/`.
4. Final push and the final report (section 0, rule 9).

---

## 11. DEFINITION OF DONE (CHECKLIST)

The work is complete only when **all** are true. Check each one explicitly in the final report:

- [ ] Title is fully visible for short, long, single-huge-token, Tamil, and mixed-script inputs, proven by automated pixel-margin tests and before/after images.
- [ ] Tamil renders with correct shaping (raqm active) or the environment clearly reports and documents the degraded mode; bundled OFL fonts committed with licenses.
- [ ] `pytest -m "not network"` passes with zero failures; skips are only for missing optional binaries/features and each has a reason; coverage >= 80% on services and pipeline.
- [ ] Tiny draft video render test passes and verifies streams/dimensions/duration via ffprobe.
- [ ] `.github/workflows/ci.yml` exists, valid, runs backend tests, lint, and frontend build on free runners.
- [ ] `generate-review.yml` is `workflow_dispatch`-ready with typed inputs, run-name containing `job_id`, artifact upload, timeouts, concurrency, least-privilege permissions; verification status honestly documented.
- [ ] Render-to-Actions delegation implemented behind `RENDER_BACKEND=github_actions`, fully mocked-tested, documented, falls back safely, and is **off by default**.
- [ ] Retry helper, typed errors, degradation warnings, monotonic progress, additive DB migration, cleanup (time-based + size cap + running-job protection), 410 handling, and concurrency limit all implemented and tested.
- [ ] `/health` endpoint present; existing API contract unchanged; frontend shows progress, warnings, errors, 410, and cold-start states; `npm run build` passes.
- [ ] No paid API is required anywhere in the default path; `docs/COSTS.md` written; `.env.example` complete; no secrets committed.
- [ ] `Dockerfile` and `render.yaml` updated and valid; image builds (or the inability to build locally is stated honestly).
- [ ] README, `docs/DECISIONS.md`, `docs/TESTING.md`, `docs/ACTIONS_RENDER.md`, `docs/COSTS.md` all written, with no placeholders or TODOs anywhere in the repo (`grep -rniE "TODO|FIXME|XXX|\.\.\.$" backend tests scripts` reviewed and clean, excluding legitimate string ellipses).
- [ ] Every step committed in small Conventional Commits and pushed; `git status` clean at the end.

---

## 12. FAILURE PROTOCOL

- If a tool, binary, or network resource is unavailable in your sandbox (FFmpeg, espeak-ng, Docker, raqm, GitHub access), do **not** fake results. Implement the code, add tests that skip with an explicit reason, document the gap in the final report, and continue.
- If a requirement here conflicts with the actual code in a way that cannot be reconciled without breaking the deployed app, choose the backward-compatible option, record it in `docs/DECISIONS.md`, and flag it in the final report.
- If you get stuck on one error for more than a few attempts, write down what you tried, simplify (smaller reproduction, one variable at a time), and fix the root cause rather than suppressing the symptom.
- Never mark the task finished while any test is failing, any file contains a placeholder, or any step is unpushed.

**Begin with Phase 0 now. Print a one-paragraph plan, then start executing.**
