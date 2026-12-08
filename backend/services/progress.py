"""Pipeline stage / progress model and the typed error hierarchy (MASTER_PROMPT 5.6).

This module is intentionally free of backend/database imports so it can be imported
by pipeline.py, main.py and tests without circular-import risk.

Stages (monotonic): queued -> place -> script -> voice -> frames -> encode -> finalize -> done | failed
Each stage carries a weight so the overall percent is meaningful:
  place 5, script 15, voice 20, frames 35, encode 20, finalize 5  (total 100)

Error hierarchy: PipelineError -> PlaceLookupError, ScriptError, TTSError,
VideoAssemblyError, RemoteRenderError. Each carries a stage, a user-safe message
and a developer detail (the detail is never returned to API clients).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class Stage(str, Enum):
    QUEUED = "queued"
    PLACE = "place"
    SCRIPT = "script"
    VOICE = "voice"
    FRAMES = "frames"
    ENCODE = "encode"
    FINALIZE = "finalize"
    DONE = "done"
    FAILED = "failed"


# Ordered execution path (DONE / FAILED are terminal).
STAGE_ORDER: list[Stage] = [
    Stage.QUEUED, Stage.PLACE, Stage.SCRIPT, Stage.VOICE,
    Stage.FRAMES, Stage.ENCODE, Stage.FINALIZE, Stage.DONE,
]

# Weight per non-terminal stage; overall percent = start_of_stage + weight * sub_pct.
STAGE_WEIGHTS: dict[Stage, int] = {
    Stage.PLACE: 5,
    Stage.SCRIPT: 15,
    Stage.VOICE: 20,
    Stage.FRAMES: 35,
    Stage.ENCODE: 20,
    Stage.FINALIZE: 5,
}

# Cumulative start percent of each stage (start of QUEUED/PLACE is 0).
STAGE_START: dict[Stage, int] = {
    Stage.QUEUED: 0,
    Stage.PLACE: 0,
    Stage.SCRIPT: STAGE_WEIGHTS[Stage.PLACE],
    Stage.VOICE: STAGE_WEIGHTS[Stage.PLACE] + STAGE_WEIGHTS[Stage.SCRIPT],
    Stage.FRAMES: STAGE_WEIGHTS[Stage.PLACE] + STAGE_WEIGHTS[Stage.SCRIPT] + STAGE_WEIGHTS[Stage.VOICE],
    Stage.ENCODE: (
        STAGE_WEIGHTS[Stage.PLACE] + STAGE_WEIGHTS[Stage.SCRIPT]
        + STAGE_WEIGHTS[Stage.VOICE] + STAGE_WEIGHTS[Stage.FRAMES]
    ),
    Stage.FINALIZE: (
        STAGE_WEIGHTS[Stage.PLACE] + STAGE_WEIGHTS[Stage.SCRIPT]
        + STAGE_WEIGHTS[Stage.VOICE] + STAGE_WEIGHTS[Stage.FRAMES] + STAGE_WEIGHTS[Stage.ENCODE]
    ),
}
STAGE_END: dict[Stage, int] = {
    Stage.PLACE: STAGE_WEIGHTS[Stage.PLACE],
    Stage.SCRIPT: STAGE_WEIGHTS[Stage.PLACE] + STAGE_WEIGHTS[Stage.SCRIPT],
    Stage.VOICE: (
        STAGE_WEIGHTS[Stage.PLACE] + STAGE_WEIGHTS[Stage.SCRIPT] + STAGE_WEIGHTS[Stage.VOICE]
    ),
    Stage.FRAMES: (
        STAGE_WEIGHTS[Stage.PLACE] + STAGE_WEIGHTS[Stage.SCRIPT]
        + STAGE_WEIGHTS[Stage.VOICE] + STAGE_WEIGHTS[Stage.FRAMES]
    ),
    Stage.ENCODE: (
        STAGE_WEIGHTS[Stage.PLACE] + STAGE_WEIGHTS[Stage.SCRIPT]
        + STAGE_WEIGHTS[Stage.VOICE] + STAGE_WEIGHTS[Stage.FRAMES] + STAGE_WEIGHTS[Stage.ENCODE]
    ),
    Stage.FINALIZE: 100,
    Stage.DONE: 100,
}


def stage_progress(stage: Stage, sub_pct: float = 100.0) -> int:
    """Overall percent (0-100) for a stage plus intra-stage sub-progress (0-100).

    Monotonic by construction: advancing through stages never decreases the
    reported percent. FAILED returns the caller-supplied sub_pct as-is so a
    failure freezes the last known progress.
    """
    sub_pct = max(0.0, min(100.0, float(sub_pct)))
    if stage == Stage.DONE:
        return 100
    if stage == Stage.FAILED:
        return int(sub_pct)
    start = STAGE_START.get(stage, 0)
    end = STAGE_END.get(stage, start)
    return int(round(start + (end - start) * sub_pct / 100.0))


class PipelineError(Exception):
    """Base error for pipeline stages.

    ``message`` is user-safe and may be shown in the UI. ``detail`` is the
    developer-facing detail (stack traces, upstream responses) and must never
    be leaked to clients. ``code`` is a stable client-facing error code.
    """

    def __init__(
        self,
        message: str,
        *,
        stage: Optional[Stage] = None,
        detail: Optional[str] = None,
        code: Optional[str] = None,
    ) -> None:
        self.stage = stage
        self.detail = detail
        self.code = code or self.__class__.__name__
        self.user_message = message
        super().__init__(message)


class PlaceLookupError(PipelineError):
    """Place lookup (Nominatim / Maps link) failed after retries."""


class ScriptError(PipelineError):
    """Script generation (LLM + template) failed validation or is unusable."""


class TTSError(PipelineError):
    """Every TTS engine in the chain failed."""


class VideoAssemblyError(PipelineError):
    """FFmpeg video assembly failed."""


class RemoteRenderError(PipelineError):
    """GitHub Actions remote render failed."""


@dataclass
class JobProgress:
    """Mutable snapshot of a job's progress; rendered into the API response."""
    stage: str = Stage.QUEUED.value
    progress_pct: int = 0
    message: str = ""
    warnings: list[str] = field(default_factory=list)
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    render_backend: Optional[str] = None
    remote_run_id: Optional[str] = None
    started_at: Optional[float] = None
    finished_at: Optional[float] = None

    def to_dict(self, queue_position: Optional[int] = None) -> dict:
        return {
            "stage": self.stage,
            "progress_pct": self.progress_pct,
            "message": self.message,
            "warnings": list(self.warnings),
            "error_code": self.error_code,
            "error_message": self.error_message,
            "render_backend": self.render_backend,
            "remote_run_id": self.remote_run_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "queue_position": queue_position,
        }


class ProgressTracker:
    """Tracks one job's progress and persists it to SQLite with write throttling.

    ``update_db`` is a caller-supplied callback (keeps this module free of a
    hard database import). DB writes are throttled to at most one per
    ``min_write_interval`` seconds so the pipeline never hammers SQLite.
    """

    def __init__(
        self,
        update_db,
        *,
        min_write_interval: float = 0.5,
        clock=None,
    ) -> None:
        self._update_db = update_db
        self._min_write_interval = min_write_interval
        self._clock = clock or __import__("time").time
        self._last_write = 0.0
        self.state = JobProgress()

    # ------------------------------------------------------------------ public
    def update(
        self,
        *,
        stage: Optional[Stage] = None,
        message: Optional[str] = None,
        sub_pct: Optional[float] = None,
        warning: Optional[str] = None,
        error: Optional[PipelineError] = None,
        started: bool = False,
        finished: bool = False,
        render_backend: Optional[str] = None,
        remote_run_id: Optional[str] = None,
        force: bool = False,
    ) -> JobProgress:
        if started and self.state.started_at is None:
            self.state.started_at = self._clock()
        if stage is not None:
            self.state.stage = stage.value
        if message is not None:
            self.state.message = message
        if sub_pct is not None:
            self.state.progress_pct = stage_progress(stage or Stage(self.state.stage), sub_pct)
        if warning:
            self.state.warnings.append(warning)
        if error is not None:
            self.state.error_code = error.code
            self.state.error_message = error.user_message
            self.state.stage = Stage.FAILED.value
            self.state.progress_pct = stage_progress(Stage.FAILED, self.state.progress_pct)
        if render_backend is not None:
            self.state.render_backend = render_backend
        if remote_run_id is not None:
            self.state.remote_run_id = remote_run_id
        if finished:
            self.state.finished_at = self._clock()
            if self.state.stage != Stage.FAILED.value:
                self.state.stage = Stage.DONE.value
                self.state.progress_pct = 100

        now = self._clock()
        if force or (now - self._last_write) >= self._min_write_interval:
            self._persist()
            self._last_write = now
        return self.state

    def _persist(self) -> None:
        try:
            self._update_db(
                stage=self.state.stage,
                progress_pct=self.state.progress_pct,
                message=self.state.message,
                warnings=json.dumps(self.state.warnings, ensure_ascii=False),
                error_code=self.state.error_code,
                error_message=self.state.error_message,
                render_backend=self.state.render_backend,
                remote_run_id=self.state.remote_run_id,
                started_at=self.state.started_at,
                finished_at=self.state.finished_at,
            )
        except Exception:  # pragma: no cover - progress tracking must not kill a render
            import traceback

            traceback.print_exc()

    # expose json for _persist


