"""Realistic human presenter (talking head) for the review videos.

The built-in characters in ``services.characters`` are flat vector cartoons drawn with Pillow:
the mouth is one of four drawn shapes chosen from the voiceover loudness envelope. This module
adds a photoreal presenter instead: a portrait image animated so the person actually speaks the
Tamil (or English) voiceover.

Engines, selected with ``PRESENTER_ENGINE``:

``avatar``
    The built-in cartoon, unchanged. Default, and the fallback whenever anything below fails.
``sadtalker``
    SadTalker (Apache-2.0) run on this machine. On a GPU it is about 10x faster than real time
    (an 11 s clip in ~2 min on a free Colab T4). On CPU it is roughly 450x slower than real time
    (~7.5 minutes of compute per second of speech), so it is only practical for a short
    presenter segment or for an unattended batch job.
``worker``
    POST the portrait and the scene audio to a free-GPU worker (``colab/head_worker.py``)
    reachable at ``TALKING_HEAD_URL``. Same model, someone else's GPU.
``kaggle``
    Push one kernel to Mohammed's own free Kaggle GPU (``services/kaggle_dispatch.py``), poll it,
    and pull the clips back. Nothing has to stay open on his side.

Only the scenes listed in ``PRESENTER_SCENES`` (default ``intro,verdict``) get the presenter;
the rest of the video stays on B-roll and captions, which also keeps the render cost down.

Every failure path returns ``None`` so the caller renders the cartoon avatar and the video still
ships. Nothing here is required for the app to work.
"""
from __future__ import annotations

import glob
import os
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

import config as cfg
from services import kaggle_dispatch

ProgressCb = Callable[[int, str], None]


@dataclass
class PresenterPlan:
    """What the assembler is about to do, resolved once per video."""

    engine: str
    scenes: list[str] = field(default_factory=list)
    portrait: Optional[Path] = None
    reason: str = ""

    @property
    def enabled(self) -> bool:
        return self.engine != "avatar" and bool(self.scenes) and self.portrait is not None


# --------------------------------------------------------------------------- settings
def resolve_engine() -> str:
    """Resolve PRESENTER_ENGINE, keeping the older TALKING_HEAD_* env vars working."""
    raw = (cfg.PRESENTER_ENGINE or "").strip().lower()
    if raw in ("", "avatar", "off", "none", "0", "false"):
        # Legacy behaviour: an external engine configured the old way still wins.
        if cfg.TALKING_HEAD_URL or cfg.TALKING_HEAD_CMD:
            return "worker"
        return "avatar"
    if raw in ("sadtalker", "worker", "remote", "cmd", "kaggle"):
        return "worker" if raw in ("remote", "cmd") else raw
    return "avatar"


def presenter_scenes() -> list[str]:
    return [s.strip().lower() for s in (cfg.PRESENTER_SCENES or "").split(",") if s.strip()]


def portrait_path() -> Optional[Path]:
    """The presenter portrait: PRESENTER_PORTRAIT, then the legacy PORTRAIT_PATH."""
    for candidate in (cfg.PRESENTER_PORTRAIT, cfg.PORTRAIT_PATH):
        if candidate and Path(candidate).exists():
            return Path(candidate)
    return None


def sadtalker_dir() -> Optional[Path]:
    raw = os.getenv("SADTALKER_DIR", "").strip()
    candidates = [Path(raw)] if raw else []
    candidates += [Path("/tmp/SadTalker"), Path("/opt/SadTalker"), Path.home() / "SadTalker"]
    for d in candidates:
        if (d / "inference.py").exists():
            return d
    return None


def sadtalker_command(image: Path, audio: Path, outdir: Path, *, size: int = 0, preprocess: str = "crop") -> Optional[list[str]]:
    """The SadTalker argv for one clip, or None when SadTalker is not installed here.

    ``PRESENTER_CMD`` overrides everything: a shell-style template with ``{image}``,
    ``{audio}``, ``{outdir}``, ``{output}`` and ``{checkpoint_dir}`` placeholders.
    """
    size = size or cfg.PRESENTER_SIZE
    engine_dir = sadtalker_dir()
    override = os.getenv("PRESENTER_CMD", "").strip()
    if override:
        filled = override.format(
            image=str(image),
            audio=str(audio),
            outdir=str(outdir),
            output=str(outdir),
            checkpoint_dir=str(engine_dir / "checkpoints") if engine_dir else "checkpoints",
        )
        return shlex.split(filled)
    if engine_dir is None:
        return None
    argv = [
        "python", "inference.py",
        "--driven_audio", str(audio),
        "--source_image", str(image),
        "--result_dir", str(outdir),
        "--checkpoint_dir", str(engine_dir / "checkpoints"),
        "--cpu",
        "--size", str(size),
        "--preprocess", preprocess,
        "--still",
    ]
    if cfg.PRESENTER_ENHANCER:
        argv += ["--enhancer", cfg.PRESENTER_ENHANCER]
    return argv


# --------------------------------------------------------------------------- helpers
def atempo_chain(factor: float) -> str:
    """ffmpeg filter that speeds audio up by ``factor`` (atempo tops out at 2.0 per instance)."""
    factor = max(1.0, float(factor))
    parts: list[str] = []
    remaining = factor
    while remaining > 2.0 + 1e-9:
        parts.append("atempo=2.0")
        remaining /= 2.0
    if remaining > 1.0 + 1e-9:
        parts.append(f"atempo={remaining:.4f}")
    return ",".join(parts)


def _speed_audio(src: Path, dst: Path, factor: float) -> Path:
    chain = atempo_chain(factor)
    if not chain:
        return src
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-filter:a", chain, str(dst)],
        check=True, capture_output=True, timeout=cfg.PRESENTER_TIMEOUT,
    )
    return dst


def _slow_clip(src: Path, dst: Path, factor: float) -> Path:
    """Play a clip ``factor`` times slower, frame for frame (no interpolation, no audio)."""
    if factor <= 1.0 + 1e-9:
        return src
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
         "-filter:v", f"setpts={factor:.4f}*PTS", "-r", str(cfg.VIDEO_FPS), "-an", str(dst)],
        check=True, capture_output=True, timeout=cfg.PRESENTER_TIMEOUT,
    )
    return dst


def _newest_mp4(folder: Path) -> Optional[Path]:
    found = glob.glob(str(folder / "**" / "*.mp4"), recursive=True)
    if not found:
        return None
    p = Path(max(found, key=os.path.getmtime))
    return p if p.stat().st_size > 1000 else None


def _remote_clip(portrait: Path, audio: Path, out: Path) -> None:
    import httpx

    headers = {"X-Token": cfg.TALKING_HEAD_TOKEN} if cfg.TALKING_HEAD_TOKEN else {}
    with open(portrait, "rb") as fi, open(audio, "rb") as fa:
        r = httpx.post(
            f"{cfg.TALKING_HEAD_URL}/animate",
            headers=headers,
            timeout=cfg.TALKING_HEAD_TIMEOUT,
            files={"image": ("portrait.png", fi, "image/png"), "audio": ("scene.mp3", fa, "audio/mpeg")},
        )
    r.raise_for_status()
    out.write_bytes(r.content)


# --------------------------------------------------------------------------- public API
def plan(character_id: str = "arun") -> PresenterPlan:
    """Resolve the engine, the portrait and the scene list without touching any model."""
    engine = resolve_engine()
    scenes = presenter_scenes()
    portrait = portrait_path()
    reason = ""
    if engine == "avatar":
        reason = "cartoon avatar"
    elif not scenes:
        reason = "PRESENTER_SCENES is empty"
        engine = "avatar"
    elif portrait is None:
        reason = "no portrait image found"
        engine = "avatar"
    elif engine == "sadtalker" and sadtalker_command(Path("i.png"), Path("a.mp3"), Path("out")) is None:
        reason = "SadTalker is not installed here"
        engine = "avatar"
    elif engine == "worker" and not cfg.TALKING_HEAD_URL and not cfg.TALKING_HEAD_CMD:
        reason = "no TALKING_HEAD_URL / TALKING_HEAD_CMD configured"
        engine = "avatar"
    elif engine == "kaggle" and not kaggle_dispatch.is_configured():
        reason = "no Kaggle credentials (KAGGLE_USERNAME / KAGGLE_KEY)"
        engine = "avatar"
    return PresenterPlan(engine=engine, scenes=scenes if engine != "avatar" else [], portrait=portrait, reason=reason)


def render_clip(audio: Path, out_path: Path, portrait: Path, work_dir: Path) -> Optional[Path]:
    """One lip-synced clip of ``portrait`` speaking ``audio``. None on any failure."""
    engine = resolve_engine()
    speedup = max(1.0, float(cfg.PRESENTER_SPEEDUP or 1.0))
    work_dir.mkdir(parents=True, exist_ok=True)
    render_audio = _speed_audio(audio, work_dir / f"{audio.stem}_x{speedup:.2f}.mp3", speedup) if speedup > 1.0 else audio
    try:
        if engine == "worker":
            if cfg.TALKING_HEAD_URL:
                _remote_clip(portrait, render_audio, out_path)
            else:
                outdir = work_dir / f"cmd_{out_path.stem}"
                outdir.mkdir(parents=True, exist_ok=True)
                args = [
                    a.format(image=str(portrait), audio=str(render_audio), outdir=str(outdir), output=str(out_path))
                    for a in shlex.split(cfg.TALKING_HEAD_CMD)
                ]
                subprocess.run(args, check=True, timeout=cfg.TALKING_HEAD_TIMEOUT, capture_output=True)
                if not out_path.exists():
                    found = _newest_mp4(outdir)
                    if found is None:
                        return None
                    shutil.copyfile(found, out_path)
        elif engine == "sadtalker":
            outdir = work_dir / f"st_{out_path.stem}"
            outdir.mkdir(parents=True, exist_ok=True)
            argv = sadtalker_command(portrait, render_audio, outdir)
            if argv is None:
                return None
            subprocess.run(argv, cwd=str(sadtalker_dir()), check=True,
                           timeout=cfg.PRESENTER_TIMEOUT, capture_output=True)
            found = _newest_mp4(outdir)
            if found is None:
                return None
            shutil.copyfile(found, out_path)
        else:
            return None
    except Exception as exc:  # noqa: BLE001 - any engine failure falls back to the avatar
        print(f"[presenter] {engine} failed on {audio.name}: {exc!r}")
        return None

    if not out_path.exists() or out_path.stat().st_size < 1000:
        return None
    if speedup > 1.0:
        slowed = _slow_clip(out_path, work_dir / f"{out_path.stem}_slow.mp4", speedup)
        if slowed != out_path:
            shutil.move(str(slowed), str(out_path))
    return out_path


def render_presenter_clips(
    character_id: str,
    scene_audio,
    work_dir: Path,
    progress: Optional[ProgressCb] = None,
) -> Optional[dict[str, Path]]:
    """Lip-synced clip per presenter scene, or None to use the built-in cartoon avatar."""
    progress = progress or (lambda p, s: None)
    p = plan(character_id)
    if not p.enabled:
        print(f"[presenter] using {p.reason or 'cartoon avatar'}")
        return None
    wanted = set(p.scenes)
    targets = [sa for sa in scene_audio if getattr(sa, "scene_id", "") in wanted]
    if not targets:
        print("[presenter] no presenter scene in this script; using cartoon avatar")
        return None

    if p.engine == "kaggle":
        # One kernel for every presenter scene: pushing a kernel has a fixed cost.
        progress(67, "Presenter: dispatching to a free Kaggle GPU")
        return kaggle_dispatch.render(
            p.portrait,
            [(sa.scene_id, Path(sa.path)) for sa in targets],
            work_dir,
            job_id=work_dir.name,
            progress=progress,
        )

    clips: dict[str, Path] = {}
    for i, sa in enumerate(targets):
        out = work_dir / f"presenter_{sa.scene_id}.mp4"
        progress(66 + i, f"Presenter: {sa.scene_id}")
        clip = render_clip(Path(sa.path), out, p.portrait, work_dir)
        if clip is None:
            print(f"[presenter] {sa.scene_id} failed; falling back to the cartoon avatar")
            return None
        clips[sa.scene_id] = clip
    return clips


def describe() -> str:
    p = plan()
    if not p.enabled:
        return f"cartoon avatar ({p.reason})"
    return f"{p.engine} presenter on {','.join(p.scenes)}"
