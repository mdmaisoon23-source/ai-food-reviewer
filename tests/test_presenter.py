"""Unit + render tests for the realistic human presenter (services/presenter.py).

The presenter is optional: with PRESENTER_ENGINE unset the app must behave exactly as before
(cartoon avatar), and every engine failure must fall back instead of breaking the render.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from PIL import Image

import config as cfg
from services import presenter
from services.tts_service import CaptionChunk, SceneAudio
from services.video_assembler import Timeline, _overlay_presenter_clips


def _scene_audio(path: Path, scene_id: str, duration: float = 1.0) -> SceneAudio:
    return SceneAudio(scene_id, path, duration, [CaptionChunk(0, duration, "x")])


@pytest.fixture
def fake_sadtalker(tmp_path, monkeypatch):
    """A SadTalker-shaped directory: inference.py + checkpoints/."""
    root = tmp_path / "SadTalker"
    (root / "checkpoints").mkdir(parents=True)
    (root / "inference.py").write_text("# stub\n")
    monkeypatch.setenv("SADTALKER_DIR", str(root))
    monkeypatch.delenv("PRESENTER_CMD", raising=False)
    return root


@pytest.fixture
def portrait(tmp_path, monkeypatch):
    img = tmp_path / "presenter.png"
    Image.new("RGB", (64, 64), (120, 90, 80)).save(img)
    monkeypatch.setattr(cfg, "PRESENTER_PORTRAIT", img)
    monkeypatch.setattr(cfg, "PORTRAIT_PATH", tmp_path / "missing.png")
    return img


# --------------------------------------------------------------------------- engine selection
@pytest.mark.unit
def test_default_engine_is_the_cartoon_avatar(monkeypatch):
    monkeypatch.setattr(cfg, "PRESENTER_ENGINE", "avatar")
    monkeypatch.setattr(cfg, "TALKING_HEAD_URL", "")
    monkeypatch.setattr(cfg, "TALKING_HEAD_CMD", "")
    assert presenter.resolve_engine() == "avatar"


@pytest.mark.unit
def test_legacy_talking_head_url_still_selects_the_worker(monkeypatch):
    monkeypatch.setattr(cfg, "PRESENTER_ENGINE", "")
    monkeypatch.setattr(cfg, "TALKING_HEAD_URL", "https://worker.example")
    assert presenter.resolve_engine() == "worker"


@pytest.mark.unit
def test_sadtalker_engine_is_honoured(monkeypatch):
    monkeypatch.setattr(cfg, "PRESENTER_ENGINE", "SadTalker")
    assert presenter.resolve_engine() == "sadtalker"


@pytest.mark.unit
def test_unknown_engine_falls_back_to_avatar(monkeypatch):
    monkeypatch.setattr(cfg, "PRESENTER_ENGINE", "heygen")
    assert presenter.resolve_engine() == "avatar"


# --------------------------------------------------------------------------- command building
@pytest.mark.unit
def test_atempo_chain_splits_above_two():
    assert presenter.atempo_chain(1.0) == ""
    assert presenter.atempo_chain(1.5) == "atempo=1.5000"
    assert presenter.atempo_chain(2.0) == "atempo=2.0000"
    assert presenter.atempo_chain(4.0) == "atempo=2.0,atempo=2.0000"


@pytest.mark.unit
def test_sadtalker_command_is_none_without_an_install(tmp_path, monkeypatch):
    monkeypatch.setenv("SADTALKER_DIR", str(tmp_path / "nope"))
    monkeypatch.delenv("PRESENTER_CMD", raising=False)
    monkeypatch.setattr(presenter.Path, "home", classmethod(lambda cls: tmp_path))
    assert presenter.sadtalker_command(tmp_path / "i.png", tmp_path / "a.mp3", tmp_path / "out") is None


@pytest.mark.unit
def test_sadtalker_command_uses_the_installed_engine(fake_sadtalker, tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "PRESENTER_SIZE", 256)
    monkeypatch.setattr(cfg, "PRESENTER_ENHANCER", "")
    argv = presenter.sadtalker_command(tmp_path / "i.png", tmp_path / "a.mp3", tmp_path / "out")
    assert argv[:2] == ["python", "inference.py"]
    assert "--cpu" in argv
    assert argv[argv.index("--size") + 1] == "256"
    assert argv[argv.index("--checkpoint_dir") + 1] == str(fake_sadtalker / "checkpoints")


@pytest.mark.unit
def test_presenter_cmd_override_wins(tmp_path, monkeypatch):
    monkeypatch.setenv("PRESENTER_CMD", "mytool --face {image} --voice {audio} --out {outdir}")
    argv = presenter.sadtalker_command(tmp_path / "i.png", tmp_path / "a.mp3", tmp_path / "out")
    assert argv[0] == "mytool"
    assert str(tmp_path / "a.mp3") in argv


# --------------------------------------------------------------------------- planning
@pytest.mark.unit
def test_plan_disables_the_presenter_without_a_portrait(monkeypatch, tmp_path):
    monkeypatch.setattr(cfg, "PRESENTER_ENGINE", "sadtalker")
    monkeypatch.setattr(cfg, "PRESENTER_PORTRAIT", tmp_path / "missing.png")
    monkeypatch.setattr(cfg, "PORTRAIT_PATH", tmp_path / "also-missing.png")
    plan = presenter.plan()
    assert plan.enabled is False
    assert plan.engine == "avatar"
    assert "portrait" in plan.reason


@pytest.mark.unit
def test_plan_disables_the_presenter_when_sadtalker_is_missing(monkeypatch, portrait, tmp_path):
    monkeypatch.setattr(cfg, "PRESENTER_ENGINE", "sadtalker")
    monkeypatch.setenv("SADTALKER_DIR", str(tmp_path / "nope"))
    monkeypatch.delenv("PRESENTER_CMD", raising=False)
    monkeypatch.setattr(presenter.Path, "home", classmethod(lambda cls: tmp_path))
    plan = presenter.plan()
    assert plan.enabled is False
    assert "SadTalker" in plan.reason


@pytest.mark.unit
def test_plan_enables_the_presenter_on_its_scenes(monkeypatch, portrait, fake_sadtalker):
    monkeypatch.setattr(cfg, "PRESENTER_ENGINE", "sadtalker")
    monkeypatch.setattr(cfg, "PRESENTER_SCENES", "intro, verdict")
    plan = presenter.plan()
    assert plan.enabled is True
    assert plan.scenes == ["intro", "verdict"]
    assert plan.portrait == portrait


@pytest.mark.unit
def test_presenter_scenes_parsing(monkeypatch):
    monkeypatch.setattr(cfg, "PRESENTER_SCENES", " Intro , ,verdict ")
    assert presenter.presenter_scenes() == ["intro", "verdict"]


# --------------------------------------------------------------------------- rendering / fallback
@pytest.mark.unit
def test_no_clips_when_the_engine_is_the_avatar(monkeypatch, tmp_path):
    monkeypatch.setattr(cfg, "PRESENTER_ENGINE", "avatar")
    monkeypatch.setattr(cfg, "TALKING_HEAD_URL", "")
    monkeypatch.setattr(cfg, "TALKING_HEAD_CMD", "")
    assert presenter.render_presenter_clips("arun", [_scene_audio(tmp_path / "a.mp3", "intro")], tmp_path) is None


@pytest.mark.unit
def test_engine_failure_returns_none_instead_of_raising(monkeypatch, portrait, fake_sadtalker, tmp_path):
    monkeypatch.setattr(cfg, "PRESENTER_ENGINE", "sadtalker")
    monkeypatch.setattr(cfg, "PRESENTER_SCENES", "intro")

    def boom(*a, **k):
        raise subprocess.CalledProcessError(1, "inference.py")

    monkeypatch.setattr(presenter.subprocess, "run", boom)
    audio = tmp_path / "scene.mp3"
    audio.write_bytes(b"\x00" * 2048)
    assert presenter.render_clip(audio, tmp_path / "out.mp4", portrait, tmp_path) is None
    assert presenter.render_presenter_clips("arun", [_scene_audio(audio, "intro")], tmp_path) is None


@pytest.mark.unit
def test_only_configured_scenes_are_rendered(monkeypatch, portrait, tmp_path):
    monkeypatch.setattr(cfg, "PRESENTER_ENGINE", "sadtalker")
    monkeypatch.setattr(cfg, "PRESENTER_SCENES", "intro,verdict")
    monkeypatch.setattr(presenter, "plan", lambda cid="arun": presenter.PresenterPlan(
        engine="sadtalker", scenes=["intro", "verdict"], portrait=portrait))

    def fake_render(audio, out_path, portrait_path, work_dir):
        out_path.write_bytes(b"x" * 4096)
        return out_path

    monkeypatch.setattr(presenter, "render_clip", fake_render)
    clips = presenter.render_presenter_clips("arun", [
        _scene_audio(tmp_path / "a.mp3", "intro"),
        _scene_audio(tmp_path / "b.mp3", "tasting"),
        _scene_audio(tmp_path / "c.mp3", "verdict"),
    ], tmp_path)
    assert set(clips) == {"intro", "verdict"}


@pytest.mark.unit
def test_one_failed_scene_falls_back_to_the_avatar(monkeypatch, portrait, tmp_path):
    monkeypatch.setattr(presenter, "plan", lambda cid="arun": presenter.PresenterPlan(
        engine="sadtalker", scenes=["intro", "verdict"], portrait=portrait))
    monkeypatch.setattr(presenter, "render_clip", lambda *a, **k: None)
    assert presenter.render_presenter_clips("arun", [_scene_audio(tmp_path / "a.mp3", "intro")], tmp_path) is None


# --------------------------------------------------------------------------- overlay
@pytest.mark.render
def test_presenter_clip_only_shows_during_its_own_scene(tmp_path):
    """The inset must appear on the presenter scenes and nowhere else."""
    W, H = 270, 480
    for name, color, dur in (("base.mp4", "0x203040", 6), ("clip1.mp4", "red", 2), ("clip2.mp4", "lime", 2)):
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
             "-i", f"color=c={color}:s={W}x{H}:d={dur}:r=25", "-pix_fmt", "yuv420p", str(tmp_path / name)],
            check=True,
        )
    timeline = [Timeline("intro", 0.0, 2.0, "happy"), Timeline("tasting", 2.0, 4.0, "happy"),
                Timeline("verdict", 4.0, 6.0, "happy")]
    clips = {"intro": tmp_path / "clip1.mp4", "verdict": tmp_path / "clip2.mp4"}
    out = _overlay_presenter_clips(tmp_path / "base.mp4", clips, timeline, tmp_path, W, H)
    assert out != tmp_path / "base.mp4"

    def inset_pixel(sec: int):
        frame = tmp_path / f"f{sec}.png"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", str(sec), "-i", str(out),
                        "-frames:v", "1", str(frame)], check=True)
        return Image.open(frame).convert("RGB").getpixel((W // 2, int(H * 0.35)))

    assert inset_pixel(1)[0] > 200 and inset_pixel(1)[1] < 60      # intro: red presenter
    assert inset_pixel(3) == (32, 47, 63)                          # tasting: bare background
    assert inset_pixel(5)[1] > 200 and inset_pixel(5)[0] < 60      # verdict: green presenter
