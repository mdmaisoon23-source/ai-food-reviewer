"""Central configuration. Everything is overridable with environment variables."""
import os
from pathlib import Path

try:  # optional: load backend/.env if python-dotenv is installed
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("DATA_DIR", BASE_DIR / "data"))
OUTPUT_DIR = DATA_DIR / "outputs"
WORK_DIR = DATA_DIR / "work"
UPLOAD_DIR = DATA_DIR / "uploads"
DB_PATH = Path(os.getenv("DB_PATH", DATA_DIR / "reviews.db"))

ASSETS_DIR = BASE_DIR / "assets"
BROLL_DIR = ASSETS_DIR / "broll"      # drop your own .mp4 clips here (optional)
MUSIC_DIR = ASSETS_DIR / "music"      # drop royalty-free .mp3 files here (optional)
FRONTEND_DIST = Path(os.getenv("FRONTEND_DIST", BASE_DIR.parent / "frontend" / "dist"))

for _d in (DATA_DIR, OUTPUT_DIR, WORK_DIR, UPLOAD_DIR, BROLL_DIR, MUSIC_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# ---- LLM (Groq is free-tier friendly; any OpenAI-compatible endpoint works) ----
LLM_API_KEY = os.getenv("GROQ_API_KEY") or os.getenv("LLM_API_KEY", "")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "https://api.groq.com/openai/v1")
LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-oss-120b")

# ---- Video ----
VIDEO_WIDTH = int(os.getenv("VIDEO_WIDTH", "720"))
VIDEO_HEIGHT = int(os.getenv("VIDEO_HEIGHT", "1280"))
VIDEO_FPS = int(os.getenv("VIDEO_FPS", "24"))
FFMPEG_PRESET = os.getenv("FFMPEG_PRESET", "veryfast")
AI_WATERMARK = os.getenv("AI_WATERMARK", "true").lower() in ("1", "true", "yes")
MAX_SCRIPT_SECONDS = int(os.getenv("MAX_SCRIPT_SECONDS", "75"))

# Draft (tiny) profile used by tests and available via VIDEO_PROFILE=draft:
# 270x480 at 10 fps with the ultrafast preset so a test render completes in
# seconds on a CI runner. Env vars still override these per-profile defaults.
VIDEO_PROFILE = os.getenv("VIDEO_PROFILE", "full").lower()
if VIDEO_PROFILE == "draft":
    VIDEO_WIDTH = int(os.getenv("VIDEO_WIDTH", "270"))
    VIDEO_HEIGHT = int(os.getenv("VIDEO_HEIGHT", "480"))
    VIDEO_FPS = int(os.getenv("VIDEO_FPS", "10"))
    FFMPEG_PRESET = os.getenv("FFMPEG_PRESET", "ultrafast")

# ---- Optional external talking-head engine (Wav2Lip / SadTalker / ComfyUI wrapper) ----
# Command template run per scene. Placeholders: {image} {audio} {output}
# Example: python /opt/Wav2Lip/inference.py --face {image} --audio {audio} --outfile {output}
TALKING_HEAD_CMD = os.getenv("TALKING_HEAD_CMD", "")
TALKING_HEAD_TIMEOUT = int(os.getenv("TALKING_HEAD_TIMEOUT", "900"))
# Remote free-GPU worker (Google Colab notebook in colab/). Base URL, e.g. https://xxxx.trycloudflare.com
TALKING_HEAD_URL = os.getenv("TALKING_HEAD_URL", "").rstrip("/")
TALKING_HEAD_TOKEN = os.getenv("TALKING_HEAD_TOKEN", "")
# Your own realistic face photo (a licensed/AI-generated fictional person, or yourself). Used instead of the cartoon.
PORTRAIT_PATH = Path(os.getenv("PORTRAIT_PATH", ASSETS_DIR / "characters" / "portrait.png"))

# ---- Realistic human presenter (services/presenter.py, docs/PRESENTER.md) ----
# avatar    = the built-in cartoon (default, always works)
# sadtalker = SadTalker on this machine: minutes per scene on a GPU, ~7.5 min of CPU per
#             second of speech, so only practical for short segments or batch runs
# worker    = a free-GPU worker (colab/head_worker.py) at TALKING_HEAD_URL
PRESENTER_ENGINE = os.getenv("PRESENTER_ENGINE", "avatar").strip().lower()
# Scenes the human presenter appears in; the rest stays on B-roll and captions.
PRESENTER_SCENES = os.getenv("PRESENTER_SCENES", "intro,verdict")
# Photoreal portrait to animate. Falls back to PORTRAIT_PATH, then to the cartoon.
PRESENTER_PORTRAIT = Path(os.getenv("PRESENTER_PORTRAIT", ASSETS_DIR / "characters" / "presenter.png"))
PRESENTER_SIZE = int(os.getenv("PRESENTER_SIZE", "256"))
PRESENTER_ENHANCER = os.getenv("PRESENTER_ENHANCER", "")  # gfpgan or RestoreFormer
# Render on sped-up audio, then slow the clip back down: halves/quarters the compute,
# costs motion frames (PRESENTER_SPEEDUP=2 gives an effective 12.5 fps presenter).
PRESENTER_SPEEDUP = float(os.getenv("PRESENTER_SPEEDUP", "1"))
PRESENTER_TIMEOUT = int(os.getenv("PRESENTER_TIMEOUT", str(6 * 3600)))
PRESENTER_WORK_DIR = Path(os.getenv("PRESENTER_WORK_DIR", DATA_DIR / "presenter"))

# ---- Kaggle free-GPU dispatcher (services/kaggle_dispatch.py, docs/PRESENTER.md) ----
# Credentials come from the user's own kaggle.json (KAGGLE_USERNAME + KAGGLE_KEY), stored in the
# vault / environment. Without them the kaggle engine is simply unavailable and the avatar is used.
KAGGLE_USERNAME = os.getenv("KAGGLE_USERNAME", "")
KAGGLE_KEY = os.getenv("KAGGLE_KEY", "")
# Private Kaggle dataset holding the SadTalker code and checkpoints, e.g. "user/sadtalker-engine".
KAGGLE_ENGINE_DATASET = os.getenv("KAGGLE_ENGINE_DATASET", "")
KAGGLE_POLL_INTERVAL_SEC = int(os.getenv("KAGGLE_POLL_INTERVAL_SEC", "30"))
# A 40 s review needs about 7 minutes of T4; 25 minutes is a generous ceiling before falling back.
KAGGLE_KERNEL_TIMEOUT_SEC = int(os.getenv("KAGGLE_KERNEL_TIMEOUT_SEC", str(25 * 60)))
# A timed-out kernel keeps running (the CLI cannot cancel it) and burns GPU quota, so after this
# many timeouts in a row the dispatcher stops trying until it is reset with KAGGLE_RESET=1.
KAGGLE_MAX_CONSECUTIVE_TIMEOUTS = int(os.getenv("KAGGLE_MAX_CONSECUTIVE_TIMEOUTS", "2"))
KAGGLE_RESET = os.getenv("KAGGLE_RESET", "") == "1"

# ---- Misc ----
HTTP_USER_AGENT = "AIFoodReviewerEngine/1.0"
CORS_ORIGINS = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()]

# ---- Nominatim (OpenStreetMap) place lookup policy ----
# Descriptive User-Agent required by Nominatim's usage policy.
NOMINATIM_USER_AGENT = os.getenv("NOMINATIM_USER_AGENT", "AIFoodReviewerEngine/1.0")
# Nominatim rate limit: max 1 request/second; we space calls by this (default 1.1s).
NOMINATIM_MIN_INTERVAL_SEC = float(os.getenv("NOMINATIM_MIN_INTERVAL_SEC", "1.1"))

# ---- Pipeline retry defaults ----
# Default number of retries (not total attempts) per transient pipeline step.
STEP_MAX_RETRIES = int(os.getenv("STEP_MAX_RETRIES", "2"))

# ---- Pipeline robustness / concurrency ----
# Max concurrent local renders (keeps a free 512 MB instance from being OOM-killed).
MAX_CONCURRENT_RENDERS = int(os.getenv("MAX_CONCURRENT_RENDERS", "1"))

# ---- Cleanup / retention ----
# Delete job output/temp files older than this many hours (never delete running jobs).
JOB_RETENTION_HOURS = int(os.getenv("JOB_RETENTION_HOURS", "24"))
# Background cleanup cadence.
CLEANUP_INTERVAL_MINUTES = int(os.getenv("CLEANUP_INTERVAL_MINUTES", "30"))
# Soft cap on total output directory size (MB); oldest deleted first beyond this.
OUTPUT_MAX_MB = int(os.getenv("OUTPUT_MAX_MB", "400"))

# ---- Render backend ----
# "local" (default) or "github_actions" (optional delegation, Phase 5).
RENDER_BACKEND = os.getenv("RENDER_BACKEND", "local").lower()

# ---- GitHub Actions dispatch (optional, only used when RENDER_BACKEND=github_actions) ----
GITHUB_TOKEN_DISPATCH = os.getenv("GITHUB_TOKEN_DISPATCH", "")
GITHUB_REPO = os.getenv("GITHUB_REPO", "")
GITHUB_WORKFLOW_FILE = os.getenv("GITHUB_WORKFLOW_FILE", "generate-review.yml")
GITHUB_REF = os.getenv("GITHUB_REF", "main")
ACTIONS_POLL_INTERVAL_SEC = int(os.getenv("ACTIONS_POLL_INTERVAL_SEC", "10"))
ACTIONS_TIMEOUT_SEC = int(os.getenv("ACTIONS_TIMEOUT_SEC", "900"))
ACTIONS_FALLBACK_LOCAL = os.getenv("ACTIONS_FALLBACK_LOCAL", "1") == "1"

# ---- Testing ----
TEST_LIVE_NETWORK = os.getenv("TEST_LIVE_NETWORK", "0") == "1"
