"""Render the presenter on a free Kaggle GPU.

Kaggle gives every free account 30 GPU-hours a week and keeps a "Save & Run All" kernel running
after the browser closes, which makes it the only free GPU that needs nothing left open on
Mohammed's side. This module is the dispatcher: it builds a kernel from a job payload, pushes it,
polls until it finishes, pulls the clips back, and returns them to the assembler.

Nothing here is required for a video to render. Every failure path returns ``None`` so
``services.presenter`` falls back to the cartoon avatar, exactly like the CPU path.

Design notes (docs/PRESENTER.md has the prose version):

* One kernel per render, not one per scene: pushing a kernel costs about a minute of quota-free
  setup, so batching the presenter scenes into a single job is worth it.
* The job payload (portrait + scene audio, base64) is inlined into the generated kernel, so the
  only thing that has to be attached is the private ``sadtalker-engine`` dataset with the code and
  the checkpoints.
* We talk to Kaggle through its CLI, which is the documented interface: ``kaggle kernels push``,
  ``kaggle kernels status``, ``kaggle kernels output``. Tests mock the subprocess boundary.
"""
from __future__ import annotations

import base64
import json
import logging
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Callable, Optional

import config as cfg

logger = logging.getLogger(__name__)

ProgressCb = Callable[[int, str], None]

_STATUS_RE = re.compile(r'has status "([^"]+)"', re.IGNORECASE)
_QUOTA_HINTS = ("gpu quota", "quota exceeded", "accelerator quota", "exceeded your gpu")


# --------------------------------------------------------------------------- configuration
def is_configured() -> bool:
    return bool(cfg.KAGGLE_USERNAME and cfg.KAGGLE_KEY)


def kernel_slug(job_id: str) -> str:
    """Kaggle kernel slug: lowercase letters, digits and dashes only."""
    slug = re.sub(r"[^a-z0-9-]+", "-", job_id.lower()).strip("-")
    return f"presenter-{slug or 'job'}"


def _env() -> dict:
    import os

    env = dict(os.environ)
    env["KAGGLE_USERNAME"] = cfg.KAGGLE_USERNAME
    env["KAGGLE_KEY"] = cfg.KAGGLE_KEY
    return env


def _kaggle(args: list[str], timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(["kaggle", *args], capture_output=True, text=True, timeout=timeout, env=_env())


# --------------------------------------------------------------------------- job building
# --------------------------------------------------------------------------- quota guard
def _state_path() -> Path:
    return Path(cfg.PRESENTER_WORK_DIR) / "kaggle_state.json"


def _load_state() -> dict:
    try:
        return json.loads(_state_path().read_text())
    except Exception:  # noqa: BLE001 - a missing or corrupt state file just means "no history"
        return {}


def _save_state(state: dict) -> None:
    try:
        path = _state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, indent=2))
    except Exception as exc:  # noqa: BLE001 - never let bookkeeping break a render
        logger.warning("[kaggle] could not write the quota state: %r", exc)


def record_outcome(kind: str, elapsed_sec: float, reason: str = "") -> dict:
    """Remember how the last kernel went. ``kind`` is complete, error or timeout."""
    state = _load_state()
    if kind == "complete":
        state["consecutive_timeouts"] = 0
        state["last_reason"] = ""
    elif kind == "timeout":
        state["consecutive_timeouts"] = int(state.get("consecutive_timeouts", 0)) + 1
        state["last_reason"] = reason or "kernel did not finish in time"
        # A timed-out kernel keeps running, so the quota it burned is the time we waited.
        state["quota_hours_burned"] = round(float(state.get("quota_hours_burned", 0.0)) + elapsed_sec / 3600.0, 3)
    state["last_kind"] = kind
    state["last_elapsed_sec"] = round(float(elapsed_sec), 1)
    _save_state(state)
    return state


def quota_guard() -> Optional[str]:
    """A reason to stop dispatching, or None when it is fine to try again."""
    state = _load_state()
    limit = int(cfg.KAGGLE_MAX_CONSECUTIVE_TIMEOUTS or 0)
    streak = int(state.get("consecutive_timeouts", 0))
    if limit and streak >= limit:
        return (
            f"{streak} Kaggle kernels in a row timed out; the last one burned about "
            f"{state.get('quota_hours_burned', 0)} GPU-hours of the weekly allowance. "
            "Not dispatching again until KAGGLE_RESET=1."
        )
    return None


def reset_guard() -> None:
    state = _load_state()
    state["consecutive_timeouts"] = 0
    state["last_reason"] = ""
    _save_state(state)


# --------------------------------------------------------------------------- engine dataset
# Kaggle's licence enum differs between CLI versions, so "other" with an explicit description is
# the value that is accepted everywhere. It is also the honest answer: this dataset is not one
# licence, and stamping a permissive one on it would be a relicensing of files we do not own.
DATASET_LICENCE = {
    "name": "other",
    "details": (
        "SadTalker code and its own model release are Apache-2.0 "
        "(https://github.com/OpenTalker/SadTalker, LICENSE included in this dataset). "
        "Bundled third-party components are not covered by that licence; see NOTICE.md."
    ),
}

# Weight files that come from other projects and whose terms are not established by SadTalker's
# Apache-2.0 claim. The 3DMM library is the Basel Face Model (academic, non-commercial upstream),
# and the detector weights under checkpoints/hub come from face-alignment. Uploading them into a
# dataset redistributes them, which is a different question from using them locally.
UNCLEAR_WEIGHTS = (
    ("checkpoints/BFM", "Basel Face Model (3DMM): academic / non-commercial upstream terms"),
    ("checkpoints/hub", "face-alignment (S3FD) face detector weights: upstream terms not stated"),
    ("gfpgan/weights", "GFPGAN / facexlib weights: upstream terms not stated by SadTalker"),
)

# What a render actually loads: the repository code, the 256 model, and the mapping net that
# --still selects. A dataset missing any of these fails only after it has burned a run, so the
# preflight checks them up front.
REQUIRED_FILES = (
    "inference.py",
    "src/utils/init_path.py",
    "checkpoints/SadTalker_V0.0.2_256.safetensors",
    "checkpoints/mapping_00109-model.pth.tar",
)


def dataset_metadata(owner: str, name: str) -> dict:
    # Kaggle datasets are private unless created with --public, and create_engine_dataset never
    # passes it. "isPrivate" is stated here as well so the intent is in the file, not a default.
    return {
        "title": name,
        "id": f"{owner}/{name}",
        "isPrivate": True,
        "licenses": [dict(DATASET_LICENCE)],
    }


def preflight_engine_dir(engine_dir: Path) -> dict:
    """What is missing, and which files make the licence unclear.

    ``ok`` is False when the dataset should not be uploaded: either the engine is incomplete or it
    carries third-party weights whose terms SadTalker's licence does not settle.
    """
    engine_dir = Path(engine_dir)
    missing = [rel for rel in REQUIRED_FILES if not (engine_dir / rel).exists()]
    unclear = [reason for rel, reason in UNCLEAR_WEIGHTS if (engine_dir / rel).exists()]
    return {"ok": not missing and not unclear, "missing": missing, "unclear": unclear}


def write_notice(engine_dir: Path, *, source: str = "https://github.com/OpenTalker/SadTalker") -> Path:
    """Write NOTICE.md describing what is in the dataset and what its terms are."""
    engine_dir = Path(engine_dir)
    lines = [
        "# Engine dataset for the AI food reviewer",
        "",
        f"Source: {source}",
        "",
        "SadTalker is licensed under Apache-2.0. Its LICENSE file is included here unchanged, and",
        "the project states that it removed the non-commercial restriction it carried earlier.",
        "",
        "This dataset is uploaded with the Kaggle licence \"other\" and this description, not a",
        "permissive licence, because it is not all one licence.",
        "",
        "Third-party components that SadTalker lists but does not relicense:",
        "",
        "- `checkpoints/BFM` - 3DMM library file (Basel Face Model), academic / non-commercial upstream.",
        "- `checkpoints/hub` - face detection weights used by face-alignment.",
        "- `gfpgan/weights` - face detection and enhancement weights from facexlib and gfpgan.",
        "",
        "The renderer used here needs none of those three directories. It runs on this repository's",
        "code plus `checkpoints/SadTalker_V0.0.2_256.safetensors` and",
        "`checkpoints/mapping_00109-model.pth.tar`; on the first run facexlib downloads its own",
        "detector weights from its own release URLs, as the probe run did. Those weights are",
        "therefore not redistributed here.",
        "",
        "Nothing of the app owner's is in this dataset: no portraits, no audio, no review videos.",
        "",
    ]
    path = engine_dir / "NOTICE.md"
    path.write_text("\n".join(lines))
    return path


def create_engine_dataset(engine_dir: Path, *, owner: str = "", name: str = "sadtalker-engine",
                          version_message: str = "SadTalker engine refresh") -> str:
    """Create (or version) the private dataset holding the SadTalker code and checkpoints.

    Uses the Kaggle CLI, which is the only route that needs nothing but the API token: no browser
    sign-in, no password. Returns the dataset id, e.g. ``maisoon/sadtalker-engine``.
    """
    owner = owner or cfg.KAGGLE_USERNAME
    if not owner:
        raise RuntimeError("KAGGLE_USERNAME is required to create the engine dataset")
    engine_dir = Path(engine_dir)
    check = preflight_engine_dir(engine_dir)
    if check["missing"]:
        raise RuntimeError(f"engine directory is incomplete, missing: {', '.join(check['missing'])}")
    if check["unclear"]:
        raise RuntimeError(
            "refusing to upload third-party weights whose terms are unclear: " + "; ".join(check["unclear"])
        )
    write_notice(engine_dir)
    meta_path = engine_dir / "dataset-metadata.json"
    meta_path.write_text(json.dumps(dataset_metadata(owner, name), indent=2))
    dataset_id = f"{owner}/{name}"
    existing = _kaggle(["datasets", "status", dataset_id])
    if existing.returncode == 0:
        res = _kaggle(["datasets", "version", "-p", str(engine_dir), "-m", version_message], timeout=1800)
    else:
        res = _kaggle(["datasets", "create", "-p", str(engine_dir)], timeout=1800)
    if res.returncode != 0:
        raise RuntimeError(f"kaggle datasets create/version failed: {(res.stderr or res.stdout).strip()[:400]}")
    return dataset_id


# --------------------------------------------------------------------------- job building
def _kernel_source(payload: dict) -> str:
    """The kernel script: decode the payload, run SadTalker per scene, leave clips in /kaggle/working."""
    blob = base64.b64encode(json.dumps(payload).encode()).decode()
    return f'''"""Generated by backend/services/kaggle_dispatch.py - do not edit by hand."""
import base64
import json
import os
import shutil
import subprocess
import sys

PAYLOAD = json.loads(base64.b64decode({blob!r}).decode())
ENGINE = "/kaggle/input/sadtalker-engine/SadTalker"
OUT = "/kaggle/working"
os.makedirs(OUT, exist_ok=True)

portrait = os.path.join(OUT, "portrait.png")
with open(portrait, "wb") as fh:
    fh.write(base64.b64decode(PAYLOAD["portrait"]))

for scene_id, audio_b64 in PAYLOAD["scenes"].items():
    audio = os.path.join(OUT, f"{{scene_id}}.mp3")
    with open(audio, "wb") as fh:
        fh.write(base64.b64decode(audio_b64))
    result_dir = os.path.join(OUT, f"raw_{{scene_id}}")
    os.makedirs(result_dir, exist_ok=True)
    cmd = [
        sys.executable, "inference.py",
        "--driven_audio", audio,
        "--source_image", portrait,
        "--result_dir", result_dir,
        "--checkpoint_dir", os.path.join(ENGINE, "checkpoints"),
        "--size", str(PAYLOAD.get("size", 256)),
        "--preprocess", PAYLOAD.get("preprocess", "crop"),
        "--still",
    ]
    print("running", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=ENGINE, check=True)
    found = []
    for root, _dirs, files in os.walk(result_dir):
        found += [os.path.join(root, f) for f in files if f.endswith(".mp4")]
    if not found:
        raise SystemExit(f"no clip produced for scene {{scene_id}}")
    shutil.copyfile(sorted(found, key=os.path.getmtime)[-1], os.path.join(OUT, f"clip_{{scene_id}}.mp4"))
    shutil.rmtree(result_dir, ignore_errors=True)

print("done", flush=True)
'''


def build_job(portrait: Path, scenes: list[tuple[str, Path]], job_dir: Path, *, job_id: str,
              size: int = 0, preprocess: str = "crop") -> Path:
    """Write the kernel directory (kernel.py + kernel-metadata.json). Returns the directory."""
    job_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "portrait": base64.b64encode(Path(portrait).read_bytes()).decode(),
        "scenes": {sid: base64.b64encode(Path(audio).read_bytes()).decode() for sid, audio in scenes},
        "size": size or cfg.PRESENTER_SIZE,
        "preprocess": preprocess,
    }
    (job_dir / "kernel.py").write_text(_kernel_source(payload))
    slug = kernel_slug(job_id)
    meta = {
        "id": f"{cfg.KAGGLE_USERNAME}/{slug}",
        "title": slug,
        "code_file": "kernel.py",
        "language": "python",
        "kernel_type": "script",
        # The generated kernel embeds the portrait and the scene audio, so it must never be
        # public. Set explicitly rather than relying on a default; verified on the Kaggle page
        # after the first real push.
        "is_private": "true",
        "enable_gpu": "true",
        "enable_internet": "true",
        "dataset_sources": [cfg.KAGGLE_ENGINE_DATASET] if cfg.KAGGLE_ENGINE_DATASET else [],
        "competition_sources": [],
        "kernel_sources": [],
    }
    (job_dir / "kernel-metadata.json").write_text(json.dumps(meta, indent=2))
    return job_dir


# --------------------------------------------------------------------------- Kaggle operations
def push(job_dir: Path) -> None:
    res = _kaggle(["kernels", "push", "-p", str(job_dir)])
    if res.returncode != 0:
        raise RuntimeError(f"kaggle kernels push failed: {(res.stderr or res.stdout).strip()[:400]}")


def status(slug: str) -> str:
    """queued | running | complete | error | cancelled | unknown."""
    res = _kaggle(["kernels", "status", f"{cfg.KAGGLE_USERNAME}/{slug}"])
    text = f"{res.stdout}\n{res.stderr}"
    match = _STATUS_RE.search(text)
    if not match:
        return "unknown"
    return match.group(1).strip().lower()


def fetch_output(slug: str, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    res = _kaggle(["kernels", "output", f"{cfg.KAGGLE_USERNAME}/{slug}", "-p", str(out_dir)], timeout=600)
    if res.returncode != 0:
        raise RuntimeError(f"kaggle kernels output failed: {(res.stderr or res.stdout).strip()[:400]}")


def collect_clips(out_dir: Path, scene_ids: list[str]) -> Optional[dict[str, Path]]:
    clips: dict[str, Path] = {}
    for sid in scene_ids:
        found = sorted(out_dir.rglob(f"clip_{sid}.mp4"))
        if not found:
            return None
        clip = found[0]
        if clip.stat().st_size < 1000:
            return None
        clips[sid] = clip
    return clips or None


def render(portrait: Path, scenes: list[tuple[str, Path]], work_dir: Path, *, job_id: str = "",
           progress: Optional[ProgressCb] = None, timeout: Optional[int] = None,
           poll_interval: Optional[int] = None) -> Optional[dict[str, Path]]:
    """Render every presenter scene on a free Kaggle GPU. None on any failure."""
    progress = progress or (lambda p, s: None)
    if not is_configured():
        logger.info("[kaggle] not configured (KAGGLE_USERNAME/KAGGLE_KEY missing); using the avatar")
        return None
    if not scenes:
        return None
    if cfg.KAGGLE_RESET:
        reset_guard()
    blocked = quota_guard()
    if blocked:
        logger.warning("[kaggle] %s", blocked)
        return None

    timeout = cfg.KAGGLE_KERNEL_TIMEOUT_SEC if timeout is None else timeout
    poll_interval = cfg.KAGGLE_POLL_INTERVAL_SEC if poll_interval is None else poll_interval
    job_id = job_id or f"job-{int(time.time())}"
    slug = kernel_slug(job_id)
    job_dir = Path(work_dir) / "kaggle_job"
    shutil.rmtree(job_dir, ignore_errors=True)

    started = time.time()
    try:
        build_job(portrait, scenes, job_dir, job_id=job_id)
        progress(67, "Presenter: sending the job to a free Kaggle GPU")
        push(job_dir)
    except Exception as exc:  # noqa: BLE001 - fall back to the avatar
        logger.warning("[kaggle] could not push the presenter job: %r", exc)
        return None

    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        try:
            state = status(slug)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[kaggle] status check failed: %r", exc)
            state = "unknown"
        if state != last:
            progress(68, f"Presenter: Kaggle kernel {state}")
            last = state
        if state == "complete":
            break
        if state in ("error", "cancelled"):
            logger.warning("[kaggle] kernel %s ended as %s; using the avatar", slug, state)
            record_outcome("error", time.time() - started, state)
            return None
        time.sleep(poll_interval)
    else:
        elapsed = time.time() - started
        state = record_outcome("timeout", elapsed, f"kernel did not finish within {timeout}s")
        logger.warning(
            "[kaggle] kernel %s did not finish within %ss; using the avatar (%s consecutive timeouts, "
            "~%.2f GPU-hours burned in total)",
            slug, timeout, state.get("consecutive_timeouts"), state.get("quota_hours_burned", 0.0),
        )
        return None

    try:
        out_dir = Path(work_dir) / "kaggle_out"
        shutil.rmtree(out_dir, ignore_errors=True)
        fetch_output(slug, out_dir)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[kaggle] could not download the kernel output: %r", exc)
        return None

    clips = collect_clips(out_dir, [sid for sid, _ in scenes])
    if clips is None:
        logger.warning("[kaggle] kernel finished but the clips are missing or empty; using the avatar")
        return None
    record_outcome("complete", time.time() - started)
    progress(70, "Presenter: clips received from Kaggle")
    return clips


def describe() -> str:
    if not is_configured():
        return "kaggle presenter (not configured: KAGGLE_USERNAME/KAGGLE_KEY missing)"
    return f"kaggle presenter ({cfg.KAGGLE_USERNAME}, dataset {cfg.KAGGLE_ENGINE_DATASET or 'none'})"
