"""End-to-end orchestration for one review: parse input -> script -> TTS -> video.

Hardening (MASTER_PROMPT 5.6):
- Every stage reports through the Stage/progress model in services.progress with
  monotonic percent and a per-stage message.
- Transient failures retry up to STEP_MAX_RETRIES; non-transient failures fail fast.
- Degradation is preferred over failure: place lookup failure -> use the raw
  shop text; Groq failure -> template script; Edge-TTS failure -> gTTS -> espeak;
  talking-head unavailable -> built-in avatar. Every degradation is recorded in
  the job record (warnings) so the UI can show "used fallback voice".
- A process-wide semaphore (MAX_CONCURRENT_RENDERS) caps concurrent local renders
  so a free 512 MB instance is not OOM-killed. Excess jobs stay queued.
- Failures are wrapped in the typed PipelineError hierarchy; API clients see a
  user-safe message only (developer detail is kept out of responses).
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import database as db
from config import (
    ACTIONS_FALLBACK_LOCAL,
    MAX_CONCURRENT_RENDERS,
    OUTPUT_DIR,
    RENDER_BACKEND,
    STEP_MAX_RETRIES,
    WORK_DIR,
)
from services.characters import get_character
from services.github_dispatch import (
    is_github_actions_configured,
    run_remote_render_pipeline,
)
from services.place_parser import ShopInfo, parse_shop_input
from services.progress import (
    PipelineError,
    ProgressTracker,
    ScriptError,
    Stage,
    TTSError,
    VideoAssemblyError,
)
from services.retry import RetryExhaustedError, retry
from services.script_generator import generate_script
from services.tts_service import synthesize_voiceover
from services.video_assembler import assemble_video

# One render at a time by default: video encoding is CPU/RAM heavy.
_RENDER_SEMAPHORE = threading.Semaphore(max(1, int(MAX_CONCURRENT_RENDERS)))
_ACTIVE_RENDERS = 0
_RENDER_LOCK = threading.Lock()


def active_renders() -> int:
    with _RENDER_LOCK:
        return _ACTIVE_RENDERS


# --------------------------------------------------------------------------- helpers

def _as_pipeline_error(exc: BaseException, stage: Stage) -> PipelineError:
    """Wrap an unexpected exception into a user-safe PipelineError.

    The developer detail (type + repr) is kept on the exception; API responses
    only ever surface the user-safe message and a stable code.
    """
    if isinstance(exc, PipelineError):
        return exc
    return VideoAssemblyError(
        f"Generation failed at the {stage.value} stage. Please try again.",
        stage=stage,
        detail=f"{type(exc).__name__}: {exc!r}",
        code=f"{stage.value.upper()}_FAILED",
    )


def _is_transient(exc: BaseException) -> bool:
    if isinstance(exc, RetryExhaustedError):
        return False  # already retried inside the service: fail fast here
    return False


def _retry_stage(fn: Callable, *, stage: Stage, attempts: int) -> object:
    """Run a stage function, retrying transient failures with backoff."""
    last: Optional[BaseException] = None
    base_delay = 0.5
    for attempt in range(1, max(1, attempts) + 1):
        try:
            return fn()
        except PipelineError as exc:
            last = exc
            if not _is_transient(exc):
                raise
        except Exception as exc:  # noqa: BLE001 - network/FFmpeg blips are retried
            last = exc
        if attempt == attempts:
            break
        time.sleep(min(base_delay * (2.0 ** (attempt - 1)), 8.0))
    assert last is not None
    raise last


def _persist(tracker: ProgressTracker, rid: str, force: bool = False, status: Optional[str] = None, script_json: Optional[str] = None) -> None:
    tracker.update(force=force)
    s = tracker.state
    if status is None:
        if s.stage == Stage.DONE.value:
            status = "done"
        elif s.stage == Stage.FAILED.value:
            status = "failed"
        elif s.stage == Stage.QUEUED.value:
            status = "queued"
        else:
            status = "running"
    fields: dict = {
        "status": status,
        "stage": s.stage,
        "progress_pct": s.progress_pct,
        "message": s.message,
        "warnings": json.dumps(s.warnings, ensure_ascii=False),
    }
    if script_json is not None:
        fields["script_json"] = script_json
    if s.error_code is not None:
        fields["error_code"] = s.error_code
    if s.error_message is not None:
        fields["error_message"] = s.error_message
    if s.render_backend is not None:
        fields["render_backend"] = s.render_backend
    if s.remote_run_id is not None:
        fields["remote_run_id"] = s.remote_run_id
    if s.started_at is not None:
        fields["started_at"] = s.started_at
    if s.finished_at is not None:
        fields["finished_at"] = s.finished_at
    db.update_review(rid, **fields)


def _queue_position(rid: str) -> int:
    """Number of queued/running jobs created before this one (0-based ahead count)."""
    review = db.get_review(rid)
    if not review:
        return 0
    c = sqlite3.connect(db.DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    try:
        ahead = c.execute(
            "SELECT COUNT(*) AS n FROM reviews "
            "WHERE status IN ('queued','running') AND created_at <= ? AND id != ?",
            (review["created_at"], rid),
        ).fetchone()["n"]
    finally:
        c.close()
    return max(0, ahead - 1)


# --------------------------------------------------------------------------- stage functions

def _stage_place(tracker: ProgressTracker, review: dict) -> ShopInfo:
    def attempt() -> ShopInfo:
        shop = parse_shop_input(review["shop_input"])
        if shop.source == "fallback" or any(
            "lookup" in (n or "").lower() and "unavailable" in (n or "").lower()
            for n in shop.notes
        ):
            tracker.update(warning="Place lookup fell back to the text you entered.")
        return shop

    return retry(
        attempt,
        attempts=STEP_MAX_RETRIES + 1,
        base_delay=0.5,
        max_delay=8.0,
        jitter=True,
        retry_on=(Exception,),
    )


def _stage_script(tracker: ProgressTracker, shop: ShopInfo, language: str, dishes: str):
    def attempt():
        return generate_script(shop, language, dishes)

    return retry(
        attempt,
        attempts=STEP_MAX_RETRIES + 1,
        base_delay=0.5,
        max_delay=8.0,
        jitter=True,
        retry_on=(Exception,),
    )


def _stage_tts(tracker: ProgressTracker, scenes, language: str, gender: str, out_dir: Path):
    def attempt():
        return synthesize_voiceover(scenes, language, gender, out_dir)

    return retry(
        attempt,
        attempts=STEP_MAX_RETRIES + 1,
        base_delay=0.5,
        max_delay=8.0,
        jitter=True,
        retry_on=(Exception,),
    )


def _stage_video(shop: ShopInfo, script, character_id: str, work_dir: Path,
                 out_path: Path, progress_cb: Callable[[int, str], None],
                 scene_audio: Optional[list] = None):
    return assemble_video(
        shop_name=shop.name,
        shop_area=shop.area,
        title=script.title,
        rating=script.rating,
        scenes=script.scenes,
        scene_audio=scene_audio or [],
        character_id=character_id,
        work_dir=work_dir,
        out_path=out_path,
        progress=progress_cb,
    )


# --------------------------------------------------------------------------- public API

def run_pipeline(rid: str) -> None:
    review = db.get_review(rid)
    if not review:
        return

    work = WORK_DIR / rid
    out_dir = OUTPUT_DIR / rid

    def persist(**fields):
        db.update_review(rid, **fields)

    tracker = ProgressTracker(persist)

    global _ACTIVE_RENDERS

    try:
        db.update_review(rid, render_backend=RENDER_BACKEND)
        tracker.update(stage=Stage.QUEUED, message="Queued", started=True)
        _persist(tracker, rid, force=True)

        if RENDER_BACKEND == "github_actions":
            if not is_github_actions_configured():
                warning_msg = "GitHub Actions backend requested but misconfigured (missing GITHUB_TOKEN_DISPATCH or GITHUB_REPO); falling back to local render."
                tracker.update(warning=warning_msg)
                _persist(tracker, rid, force=True)
            else:
                try:
                    tracker.update(stage=Stage.QUEUED, message="Dispatched to GitHub Actions", started=True)
                    _persist(tracker, rid, force=True)

                    def remote_progress(status, conclusion, html_url):
                        msg = f"GitHub Actions run {status}"
                        if conclusion:
                            msg += f" ({conclusion})"
                        tracker.update(stage=Stage.ENCODE, message=msg, sub_pct=50)
                        if html_url:
                            db.update_review(rid, remote_run_url=html_url)
                        _persist(tracker, rid)

                    out_dir.mkdir(parents=True, exist_ok=True)
                    success = run_remote_render_pipeline(rid, review, out_dir, progress_cb=remote_progress)
                    if success:
                        video_path = str(out_dir / "review.mp4")
                        audio_path = str(out_dir / "review.mp3") if (out_dir / "review.mp3").exists() else None
                        script_json_path = out_dir / "script.json"
                        script_data = {}
                        if script_json_path.exists():
                            try:
                                script_data = json.loads(script_json_path.read_text(encoding="utf-8"))
                            except Exception:
                                pass

                        db.update_review(
                            rid,
                            status="done",
                            progress=100,
                            stage=Stage.DONE.value,
                            video_path=video_path,
                            audio_path=audio_path,
                            script_json=json.dumps(script_data, ensure_ascii=False),
                            finished_at=time.time(),
                        )
                        tracker.update(stage=Stage.DONE, message="Done (GitHub Actions)", sub_pct=100, finished=True, force=True)
                        _persist(tracker, rid, force=True)
                        return
                except Exception as remote_exc:
                    if ACTIONS_FALLBACK_LOCAL:
                        fallback_msg = f"Remote render failed: {remote_exc}. Falling back to local render."
                        tracker.update(warning=fallback_msg)
                        _persist(tracker, rid, force=True)
                    else:
                        raise

        # --- concurrency slot -------------------------------------------------
        acquired = _RENDER_SEMAPHORE.acquire(blocking=False)
        if not acquired:
            with _RENDER_LOCK:
                _ACTIVE_RENDERS += 1
            qpos = _queue_position(rid)
            tracker.update(
                stage=Stage.QUEUED,
                message=f"Waiting for a render slot (position {qpos})...",
                sub_pct=0,
                force=True,
            )
            _persist(tracker, rid, force=True)
            _RENDER_SEMAPHORE.acquire()  # block until a slot frees (single worker, short wait)
            with _RENDER_LOCK:
                _ACTIVE_RENDERS -= 1
            tracker.update(stage=Stage.QUEUED, message="Render slot acquired", force=True)
            _persist(tracker, rid, force=True)

        try:
            _execute(tracker, review, rid, work, out_dir, persist)
        finally:
            _RENDER_SEMAPHORE.release()
    except Exception as exc:  # noqa: BLE001
        pipeline_err = _as_pipeline_error(exc, Stage.FAILED)
        tracker.update(stage=Stage.FAILED, error=pipeline_err, finished=True, force=True)
        _persist(tracker, rid, force=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _execute(tracker: ProgressTracker, review: dict, rid: str, work: Path,
             out_dir: Path, persist: Callable) -> None:
    language = review["language"]
    dishes = review["dishes"] or ""
    character_id = review["character"]

    # ---- 1. place ------------------------------------------------------------
    tracker.update(stage=Stage.PLACE, message="Looking up the shop", sub_pct=0)
    _persist(tracker, rid, force=True)
    try:
        shop = _stage_place(tracker, review)
    except Exception:  # noqa: BLE001 - degrade: never fail the pipeline here
        shop = ShopInfo(name=review["shop_input"].strip() or "this local food spot",
                        area="", source="fallback")
        tracker.update(warning="Place lookup unavailable; using the shop name you entered.")
    db.update_review(rid, shop_name=shop.name, shop_area=shop.area)
    tracker.update(stage=Stage.PLACE, message=f"Place: {shop.display}", sub_pct=100)
    _persist(tracker, rid, force=True)

    # ---- 2. script -----------------------------------------------------------
    tracker.update(stage=Stage.SCRIPT, message="Writing the vlog script", sub_pct=0)
    _persist(tracker, rid, force=True)
    try:
        script = _stage_script(tracker, shop, language, dishes)
    except ScriptError:  # template already tried inside generate_script: fail fast
        raise
    except Exception as exc:  # noqa: BLE001
        raise PipelineError("Could not build a script for this shop.", stage=Stage.SCRIPT,
                            detail=f"{type(exc).__name__}: {exc!r}", code="SCRIPT_FAILED") from exc
    used_template = script.generator == "template"
    if used_template:
        tracker.update(warning="Used the built-in template script (no GROQ_API_KEY set or the LLM call failed).")
    tracker.update(
        stage=Stage.SCRIPT, message="Script ready", sub_pct=100,
    )
    _persist(tracker, rid, force=True, script_json=json.dumps({**script.to_dict(), "warnings": list(tracker.state.warnings)}, ensure_ascii=False))

    # ---- 3. voiceover --------------------------------------------------------
    tracker.update(stage=Stage.VOICE, message="Generating voiceover", sub_pct=0)
    _persist(tracker, rid, force=True)
    try:
        char = get_character(character_id)
        tts_result = _stage_tts(tracker, script.scenes, language, char.gender, work / "tts")
    except TTSError:  # every engine already tried: fail with user-safe error
        raise
    except Exception as exc:  # noqa: BLE001
        raise TTSError("Voiceover could not be produced.", stage=Stage.VOICE,
                       detail=f"{type(exc).__name__}: {exc!r}", code="TTS_FAILED") from exc
    engine = getattr(tts_result, "engine_used", "unknown")
    if engine == "silent":
        tracker.update(warning="No TTS engine was reachable; the video has no voiceover.")
    elif engine == "espeak":
        tracker.update(warning="Used the offline espeak voice because Edge-TTS/gTTS were unreachable.")
    elif engine == "gtts":
        tracker.update(warning="Edge-TTS was unavailable; used Google TTS for some or all scenes.")
    tracker.update(stage=Stage.VOICE, message="Voiceover ready", sub_pct=100)
    _persist(tracker, rid, force=True)

    # ---- 4. frames + encode --------------------------------------------------
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "review.mp4"

    def progress(pct: int, stage_label: str) -> None:
        stage = Stage.FRAMES if pct < 93 else Stage.ENCODE
        tracker.update(stage=stage, message=stage_label, sub_pct=max(0, min(100, pct)))
        _persist(tracker, rid)

    tracker.update(stage=Stage.FRAMES, message="Rendering frames", sub_pct=0)
    _persist(tracker, rid, force=True)
    try:
        result = _retry_stage(
            lambda: _stage_video(shop, script, character_id, work, out_path, progress,
                                 scene_audio=getattr(tts_result, "scene_audio", [])),
            stage=Stage.FRAMES, attempts=STEP_MAX_RETRIES + 1,
        )
    except Exception as exc:  # noqa: BLE001
        raise VideoAssemblyError("Video assembly failed.", stage=Stage.FRAMES,
                                 detail=f"{type(exc).__name__}: {exc!r}", code="VIDEO_ASSEMBLY_FAILED") from exc

    tracker.update(stage=Stage.ENCODE, message="Encoding video", sub_pct=100)
    _persist(tracker, rid, force=True)

    # ---- 5. finalize ---------------------------------------------------------
    tracker.update(stage=Stage.FINALIZE, message="Finalizing", sub_pct=0)
    _persist(tracker, rid, force=True)

    warnings = list(tracker.state.warnings)
    db.update_review(
        rid, status="done", progress=100, stage=Stage.DONE.value,
        audio_path=str(result["audio"]), video_path=str(result["video"]),
        script_json=json.dumps({**script.to_dict(), "warnings": warnings, "duration": result.get("duration")}, ensure_ascii=False),
        finished_at=time.time(),
    )
    tracker.update(stage=Stage.DONE, message="Done", sub_pct=100, finished=True, force=True)
    _persist(tracker, rid, force=True)
