# Decisions and baseline recon

Phase 0 recon for the AI Food Reviewer Engine. This file records the current system as found,
the baseline verification performed, and the assumptions that later phases must preserve.
No application behavior was changed in Phase 0.

## Recon context

- Date: 2026-12-08
- Base commit: `6e8724c docs: technical plan`
- Branch: `main` (remote `origin/main`, no `feat/hardening` branch was created; see Assumptions)
- Local runtime: Python 3.10.12, Node 22.23.5, FFmpeg 8.1.3, Pillow 12.3.0 with Raqm available,
  FastAPI 0.162.5, Uvicorn 0.54.0
- Local binaries: `ffmpeg`/`ffprobe` present; `espeak-ng`/`espeak` absent
- Local fonts: `Noto Sans Tamil` and `Noto Sans` resolvable through fontconfig

## Current API routes

Routes are registered twice: once under `/api` and once at the root (the second copy is hidden
from the OpenAPI schema). Both spellings are part of the current contract.

| Method | Path | Behavior |
|---|---|---|
| POST | `/api/generate-review`, `/generate-review` | Creates a job and returns `202`. Body: `shop` (2-300 chars), `dishes` (max 300, default `""`), `language` (`tamil`/`english`, default `tamil`), `character` (default `arun`). Response: `{"id", "status": "queued", "status_url"}`. Unknown character -> `400`. |
| GET | `/api/status/{rid}`, `/status/{rid}` | Returns `id`, `status`, `stage`, `progress`, `error`, `shop_name`, `shop_area`, `language`, `character`, `script`, and nullable `video_url`/`audio_url`/`subtitles_url`/`poster_url` when status is `done`. Unknown id -> `404`. |
| GET | `/api/reviews`, `/reviews` | Recent jobs, newest first. `limit` defaults to 12 and is clamped to 1-50. Returns `id`, `shop_name` (falls back to `shop_input`), `status`, `character`, `language`, `created_at`, `poster_url`. |
| GET | `/api/characters`, `/characters` | Returns the three avatar choices (`arun`, `meena`, `karthi`) with id, name, tagline, gender, and color. |
| GET | `/api/health`, `/health` | Current shape is `{"ok": true, "llm_configured": bool}`. The richer MASTER_PROMPT health shape is a later addition. |
| GET | `/media/...` | Static files from `OUTPUT_DIR` (generated `review.mp4`, `.mp3`, `.srt`, `.jpg`). |
| GET | `/assets/...` and SPA catch-all | Mounted only when `frontend/dist/index.html` exists; serves the built React app. |

CORS: `allow_origins=CORS_ORIGINS`, all methods and headers. There is no dedicated download
endpoint; the status payload builds media URLs.

## Current environment variables (as found)

Read through `backend/config.py` unless noted:

| Variable | Current default / behavior |
|---|---|
| `DATA_DIR` | `backend/data`; also creates `outputs/`, `work/`, `uploads/`, plus asset subdirectories at import time |
| `DB_PATH` | `DATA_DIR/reviews.db` |
| `FRONTEND_DIST` | `<repo>/frontend/dist` |
| `GROQ_API_KEY` | unset; if unset, template scripts are used |
| `LLM_API_KEY` | unset; fallback alias for `GROQ_API_KEY` |
| `LLM_BASE_URL` | `https://api.groq.com/openai/v1` |
| `LLM_MODEL` | `openai/gpt-oss-120b` |
| `VIDEO_WIDTH` | `720` |
| `VIDEO_HEIGHT` | `1280` |
| `VIDEO_FPS` | `24` |
| `FFMPEG_PRESET` | `veryfast` |
| `AI_WATERMARK` | `true` (truthy values `1`, `true`, `yes`) |
| `MAX_SCRIPT_SECONDS` | `75` |
| `TALKING_HEAD_CMD` | unset (optional local talking-head command) |
| `TALKING_HEAD_TIMEOUT` | `900` |
| `TALKING_HEAD_URL` | unset (optional Colab/remote worker) |
| `TALKING_HEAD_TOKEN` | unset |
| `PORTRAIT_PATH` | `backend/assets/characters/portrait.png` |
| `CORS_ORIGINS` | `*` (comma-separated list) |
| `FONT_TAMIL` / `FONT_LATIN` | optional; read in `backend/services/fonts.py`, not in `config.py` |

`backend/.env.example` currently documents only `GROQ_API_KEY`, `LLM_MODEL`, the three video
settings, `AI_WATERMARK`, and commented talking-head settings. `render.yaml` sets
`VIDEO_WIDTH=540`, `VIDEO_HEIGHT=960`, `VIDEO_FPS=20`; the GitHub workflow sets 720x1280 at 24 fps.
The newer variables required by MASTER_PROMPT (`RENDER_BACKEND`, GitHub dispatch settings,
retention/cleanup, retry, Nominatim policy, font overrides, `TEST_LIVE_NETWORK`, `VIDEO_PROFILE`)
do not exist yet and will be added in later phases without renaming the existing variables.

## Current SQLite schema

`backend/database.py` creates one table; there is no schema version table and no migration layer.

```sql
CREATE TABLE IF NOT EXISTS reviews (
    id           TEXT PRIMARY KEY,
    shop_input   TEXT NOT NULL,
    shop_name    TEXT,
    shop_area    TEXT,
    dishes       TEXT,
    language     TEXT NOT NULL,
    character    TEXT NOT NULL,
    status       TEXT NOT NULL,      -- queued | running | done | failed
    stage        TEXT,
    progress     INTEGER DEFAULT 0,
    script_json  TEXT,
    audio_path   TEXT,
    video_path   TEXT,
    error        TEXT,
    created_at   REAL NOT NULL,
    updated_at   REAL NOT NULL
);
```

`init_db()` also marks any `queued`/`running` rows as `failed` on startup ("Server restarted
during generation"). Note that `stage` and `progress` already exist; later additive migrations must
not duplicate them. `script_json` is decoded into `script` when read; the raw column is removed from
the returned dict.

## Current video and FFmpeg behavior

- Frame size comes from `VIDEO_WIDTH` x `VIDEO_HEIGHT`, rounded down to even numbers. Default is
  720x1280. The renderer's base coordinate system is `BASE_W, BASE_H = 720, 1280` and scales by
  `k = W / BASE_W`. Render uses 540x960 at 20 fps; Actions uses 720x1280 at 24 fps.
- FPS comes from `VIDEO_FPS` (default 24).
- Frames are composed with Pillow as RGBA, flattened to RGB, and streamed as `rawvideo rgb24`
  into FFmpeg. Silent video command: `libx264`, `-preset FFMPEG_PRESET` (default `veryfast`),
  `-crf 23`, `-pix_fmt yuv420p`.
- Audio mux uses the voiceover plus a looped music track, a `sidechaincompress` ducking graph,
  `amix`, and `alimiter`; output is H.264 copy + AAC 160k, `-t <duration>`, `-movflags +faststart`.
- The pipeline also writes an SRT file, a JPG poster, and an MP3 copy of the voiceover.
- Audio envelope for lip-sync: FFmpeg decodes to mono 16 kHz `s16le`; if the voice is silent, a
  synthetic rhythm is used. Background music is generated procedurally when `assets/music/` is empty.
- Captions: max 3 wrapped lines, drawn at `y = S(1010)` in a translucent rounded box.

### Layout zones and title behavior as found

There are no safe-area constants yet. Current approximate zones are:

- Header pill: top of frame through `S(150)`.
- Intro title: starts at `y = S(210)`, font `S(44)`, line step `S(58)`, stroke width 3,
  **only the first 2 wrapped lines** (`wrap_text(...)[:2]`). Titles longer than two lines are
  silently truncated.
- Entering-scene shop name: drawn inside the procedural background at about `y = 268` with
  `wrap_text(..., 42, W - 220)[:2]`.
- Rating: around `S(250)`.
- Avatar: anchored near `S(1000)`.
- Captions: `y = S(1010)`, max 3 lines, width `W - S(90)`.

`wrap_text` in `fonts.py` only wraps on whitespace. A single long token is never broken and can be
drawn past the left and right frame edges. `draw_text` centers horizontally by summing per-run
`getlength`; it does not use bounding boxes, does not vertically center by bbox, and does not include
stroke in its width calculation. There is no fit-to-box or final safe-area guard yet. These are the
observed causes of the baseline title defect and will be addressed in Phase 2.

## Current font handling

- `fonts.py` uses fontconfig (`fc-match`) candidates and hard-coded fallback paths.
- Tamil detection is a per-character regex over `[஀-௿]` (Unicode U+0B80-U+0BFF).
- Mixed-script text is split into runs; whitespace attaches to the previous run. Each run is drawn
  with its own font. Emoji and unsupported glyphs are not detected or reported.
- No fonts are bundled in the repository. No Raqm/shaping feature check or startup log exists.
- `TITLE_FONT_PATH` and `TAMIL_FONT_PATH` from MASTER_PROMPT do not exist yet; the current optional
  overrides are `FONT_LATIN` and `FONT_TAMIL`.
- Local recon found Raqm available and Noto Sans Tamil / Noto Sans installed, so Tamil shaping can be
  tested in this sandbox. That does not guarantee the Docker/Render environment has Raqm until the
  Dockerfile is updated in Phase 2.

## Baseline verification performed

1. **App boot:** started `python3 -m uvicorn main:app` from `backend/` with a temporary
   `DATA_DIR`. Startup completed, and these returned HTTP 200:
   - `/api/health` -> `{"ok":true,"llm_configured":false}`
   - `/health` -> `{"ok":true,"llm_configured":false}`
   - `/api/characters` -> three characters
   - `/api/reviews` -> `[]`
2. **One local generation:** ran `python3 cli.py` with no LLM key, `VIDEO_WIDTH=270`,
   `VIDEO_HEIGHT=480`, `VIDEO_FPS=10`, English, shop "Ambur Star Biryani, Anna Nagar".
   - Exit code 0.
   - Template script used, with the expected warning in `script.json`.
   - No TTS fallback warning was recorded, so Edge-TTS was reachable and used.
   - Output files created: `review.mp4`, `review.mp3`, `review.srt`, `review.jpg`, `script.json`.
   - `ffprobe`: H.264 video 270x480 `yuv420p` at 10 fps plus AAC audio, duration 66.7 s.
     (`MAX_SCRIPT_SECONDS=30` does not shorten the fixed template script.)
3. **Pytest baseline:** the repo has no `tests/` directory and no pytest config yet. Pytest was
   installed only into `/tmp/afr_pytest` for this check; it collected 0 tests and exited 5
   ("no tests ran"). Phase 1 will add the real test scaffolding.
4. **Baseline title-bug frame:** generated `docs/images/title_bug_before.png` (720x1280) with the
   current `FrameRenderer` and a long single-token title. The title is drawn beyond both side edges,
   demonstrating the pre-fix clipping behavior. This was produced by an inline recon command; the
   committed preview script is a Phase 2 deliverable.

## Assumptions and constraints for later phases

- Work stays on `main` with small commits and pushes, matching AGENTS.md and the existing remote.
  No feature branch was created because the owner workflow and harness explicitly push to `main`.
- All existing routes, both `/api/...` and root spellings, and all existing response fields are
  preserved. New fields are additive only.
- Existing environment variable names are kept. New variables will have safe defaults and will be
  documented in `backend/.env.example` and `README.md` later.
- The current database has no migration mechanism. Future schema changes must use additive
  `ALTER TABLE ... ADD COLUMN` guarded by `PRAGMA table_info`, and must preserve existing rows.
- Backend modules use top-level imports (`import database`, `import config`). Tests and CI must run
  with `backend/` on `sys.path` (or from that working directory); this will be handled by the
  Phase 1 test scaffolding rather than by changing application imports.
- Local Python is 3.10 while MASTER_PROMPT targets 3.11+; CI will use 3.11. Nothing in Phase 0
  depends on a 3.11-only feature.
- `espeak-ng` is absent in this sandbox. The espeak branch of the TTS chain therefore cannot be
  executed here yet; that limitation will be reported honestly when the TTS tests are written.
- No fonts are bundled yet. Noto fonts happen to exist in this sandbox, which is enough for Phase 0
  recon but not a deployment guarantee.
- `backend/requirements.txt` contains runtime dependencies only; pytest and lint/coverage tooling
  belong in the Phase 1 dev requirements.
- `docs/progress.md` is the append-only build log required by AGENTS.md. The older root
  `PROGRESS.md` is left in place for history.
- Phase 0 changes only documentation and the baseline image. No source, config, migration, contract,
  or runtime behavior changes were made.

## Phase 2: Title bug fix (MASTER_PROMPT 5.1)

### Confirmed root cause of the clipped title
The intro title was drawn in `video_assembler.py.FrameRenderer.render` with:
- `wrap_text(title, S(44), W - S(100))[:2]` — whitespace-only wrapping, silently truncated to 2 lines,
  and a single long token was never broken (drawn past both side edges).
- Fixed font `S(44)` not scaled to title length or frame size.
- Horizontal centering via per-run `getlength` (no bounding box, no stroke, no vertical center by bbox).
- No safe-area box, no fit-to-box, and no final guard.
Tamil text compounded this: the fontconfig path could resolve a Tamil font locally but no shaping/raqm
check existed, and bundled fonts were absent, so Docker/Render could not guarantee Tamil glyph coverage.

### Fix
- New `backend/services/text_layout.py`: `measure_text` (true bbox incl. stroke via `textbbox`,
  shaping-aware with raqm), `wrap_text` (greedy + grapheme-cluster breaking so Tamil conjuncts are never
  split mid-cluster), `fit_text_to_box` (binary-searches largest size; run-aware measurement consistent
  with drawing; ellipsis truncation on a grapheme boundary as last resort; **guaranteed to never overflow**),
  and `render_fit` (clip-free per-run drawing centered by measured bbox).
- `backend/services/fonts.py`: bundled OFL fonts as primary source, `TITLE_FONT_PATH`/`TAMIL_FONT_PATH`/`FONT_LATIN`/`FONT_TAMIL` overrides, Tamil detection `[\u0B80-\u0BFF]`, per-run fallback, raqm detection logged at startup via `font_info()` / `LAYOUT_ENGINE`.
- Bundled fonts committed under `backend/assets/fonts/` (~1.8 MB): `NotoSans-Bold/Regular.ttf` (Latin), `NotoSansTamil-Bold/Regular.ttf` (Tamil), `DejaVuSans-Bold.ttf` (fallback), with `OFL.txt` and `LICENSE-dejavu.txt`.
- `video_assembler.py`: title drawn exclusively via `fit_text_to_box` + `render_fit` inside a title safe box
  (top inset >= 220px, side margin >= 64px, height ~360px at 1080x1920, expressed as frame fractions so
  draft/full renders are geometrically consistent). A final guard logs a warning if the block ever leaves
  the box. `VIDEO_PROFILE=draft` added to `config.py` (270x480 @ 10 fps, ultrafast).
- `Dockerfile`: installs `libraqm0`, `libharfbuzz0b`, `libfribidi0`, `fonts-noto-core` so Pillow can shape
  Tamil in Docker/Render/CI.
- `scripts/render_title_preview.py`: renders before/after title frames for all sample titles.

### Safe-area constants (frame fractions, scale with VIDEO_WIDTH/VIDEO_HEIGHT)
- `TITLE_TOP_FRAC = 0.115` (>= 220/1920 top inset)
- `TITLE_SIDE_FRAC = 0.06` (>= 64/1080 side margin)
- `TITLE_HEIGHT_FRAC = 0.19` (~360/1920 title box height)

### Verification
- `tests/test_text_layout.py` (17 tests): every sample title's fit bbox inside the box, huge-token fits,
  empty/whitespace safe, Tamil lines never start with a combining mark, shaping test (skips without raqm),
  property loop over 60 random scripts/lengths asserting never overflows.
- `tests/test_video_assembler.py` (render marker): draft renders for English/Tamil/long titles verified via
  ffprobe (H.264, dimensions, duration), title side-margin pixels stay background on extracted frames,
  FFmpeg failure raises.
- Before/after PNGs saved to `docs/images/title_*_before.png` and `title_*_after.png`.

### Backward compatibility
Existing `fonts.py` API (`get_font`, `text_width`, `draw_text`, `wrap_text`) preserved. Existing routes,
env vars, and DB schema unchanged. No new required env vars.

