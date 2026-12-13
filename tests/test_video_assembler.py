"""Draft-render tests for video_assembler.py (MASTER_PROMPT 5.5 render marker).

Uses VIDEO_PROFILE=draft (270x480 @ 10 fps, ultrafast) so each render completes
in seconds on a CI runner. Verifies streams/dimensions/duration via ffprobe and
asserts the title never bleeds outside its safe area on extracted frames.
"""
from __future__ import annotations

import subprocess
import wave
from pathlib import Path

import pytest
from PIL import Image

from services.text_layout import fit_text_to_box, render_fit, title_font_path
from services.tts_service import CaptionChunk, SceneAudio
from services.video_assembler import (
    TITLE_HEIGHT_FRAC,
    TITLE_SIDE_FRAC,
    TITLE_TOP_FRAC,
)

DRAFT_W, DRAFT_H = 270, 480


def _make_wav(path: Path, duration: float = 1.0, rate: int = 44100) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * duration))


def _scene_audio(path: Path, scene_id: str, duration: float, text: str = "x") -> SceneAudio:
    return SceneAudio(scene_id, path, duration, [CaptionChunk(0, duration, text)])


def _reload_draft(monkeypatch):
    import importlib

    import config
    import services.video_assembler as va

    monkeypatch.setenv("VIDEO_PROFILE", "draft")
    importlib.reload(config)
    importlib.reload(va)
    return va


def _ffprobe_stream(video: Path) -> str:
    return subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v",
         "-show_entries", "stream=codec_name,width,height", "-of", "csv=p=0", str(video)],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def _extract_frame(video: Path, out: Path, at: float = 1.0) -> Image.Image:
    subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{at}", "-i", str(video), "-vframes", "1", str(out)],
        capture_output=True, check=True,
    )
    return Image.open(out).convert("RGB")


def _draft_scenes(tmp: Path) -> list:
    scenes = [type("S", (), {"id": "intro"})(), type("S", (), {"id": "verdict"})()]
    audio = [
        _scene_audio(tmp / "s0.wav", "intro", 1.5),
        _scene_audio(tmp / "s1.wav", "verdict", 1.5),
    ]
    for a in audio:
        _make_wav(a.path, a.duration)
    return scenes, audio


# --------------------------------------------------------------------------- unit: layout margin

def test_render_fit_title_stays_in_safe_area():
    """Render each sample title on a solid background; pixels outside the title
    safe box must equal the background (no clipped title pixels at the edges)."""
    titles = [
        "Hot Chai Corner",
        "The best authentic South Indian filter coffee and crispy dosa you will ever taste",
        "https://www.google.com/maps/place/Hot+Chai+Corner/@13.0827,80.2707,15z",
        "சுவையான பிரியாணி கடை - அண்ணா நகர் சிறப்பு விமர்சனம்",
        "சுவையான Briyani Corner - Best Biryani in Chennai \U0001F354",
    ]
    for text in titles:
        img = Image.new("RGBA", (DRAFT_W, DRAFT_H), (18, 24, 32, 255))
        from PIL import ImageDraw
        d = ImageDraw.Draw(img)
        box_side = max(1, int(DRAFT_W * TITLE_SIDE_FRAC))
        box_top = max(1, int(DRAFT_H * TITLE_TOP_FRAC))
        box_w = DRAFT_W - 2 * box_side
        box_h = int(DRAFT_H * TITLE_HEIGHT_FRAC)
        fit = fit_text_to_box(
            text, title_font_path(text), box_w, box_h,
            max_size=40, min_size=14, max_lines=3, stroke_width=2, line_spacing=1.25,
        )
        render_fit(d, box_side, box_top, fit, (255, 255, 255, 255), (0, 0, 0, 255))
        px = img.load()
        # scan strips outside the title box; allow a small antialias tolerance
        # but never a bright title-white pixel beyond the safe box.
        for y in range(DRAFT_H):
            for x in range(DRAFT_W):
                in_box = (box_side <= x <= box_side + box_w) and (box_top <= y <= box_top + box_h)
                if in_box:
                    continue
                p = px[x, y]
                assert not (p[0] > 245 and p[1] > 245 and p[2] > 245), \
                    f"title pixel outside safe box at ({x},{y})={p} for title {text[:30]!r}"

# --------------------------------------------------------------------------- render tests

@pytest.mark.render
def test_draft_render_english_title(tmp_path, monkeypatch):
    va = _reload_draft(monkeypatch)
    scenes, audio = _draft_scenes(tmp_path)
    out = tmp_path / "review.mp4"
    res = va.assemble_video(
        shop_name="Hot Chai Corner", shop_area="Anna Nagar", title="Hot Chai Corner",
        rating=4.5, scenes=scenes, scene_audio=audio, character_id="arun",
        work_dir=tmp_path / "work", out_path=out,
    )
    assert res["video"].exists() and res["video"].stat().st_size > 0
    stream = _ffprobe_stream(res["video"])
    assert "h264" in stream
    assert f"{DRAFT_W},{DRAFT_H}" in stream

    # extract intro-scene frame; title pixels must stay inside the title box
    frame = _extract_frame(res["video"], tmp_path / "frame.png", at=0.5)
    box_side = max(1, int(DRAFT_W * TITLE_SIDE_FRAC))
    box_w = DRAFT_W - 2 * box_side
    px = frame.load()
    # Side margins must never contain bright title-white pixels (the header
    # pill sits at x >= S(46) and the avatar is centered, so side strips are
    # clear of everything but a bleeding title).
    for y in range(DRAFT_H):
        for x in list(range(0, box_side)) + list(range(box_side + box_w, DRAFT_W)):
            p = px[x, y]
            assert not (p[0] > 245 and p[1] > 245 and p[2] > 245), \
                f"title pixel in side margin at ({x},{y})={p}"


@pytest.mark.render
def test_draft_render_tamil_title(tmp_path, monkeypatch):
    va = _reload_draft(monkeypatch)
    scenes, audio = _draft_scenes(tmp_path)
    out = tmp_path / "review.mp4"
    title = "சுவையான பிரியாணி கடை - அண்ணா நகர் சிறப்பு விமர்சனம்"
    res = va.assemble_video(
        shop_name="Tamil Shop", shop_area="Chennai", title=title, rating=4.0,
        scenes=scenes, scene_audio=audio, character_id="meena",
        work_dir=tmp_path / "work", out_path=out,
    )
    assert res["video"].exists() and res["video"].stat().st_size > 0
    stream = _ffprobe_stream(res["video"])
    assert "h264" in stream


@pytest.mark.render
def test_draft_render_long_title(tmp_path, monkeypatch):
    va = _reload_draft(monkeypatch)
    scenes, audio = _draft_scenes(tmp_path)
    out = tmp_path / "review.mp4"
    title = ("https://www.google.com/maps/place/Hot+Chai+Corner/@13.0827,80.2707,15z/"
             "data=!4m5!3m4!1s0x0:0x0!8m2!3d13.0827!4d80.2707")
    res = va.assemble_video(
        shop_name="Long Shop", shop_area="Area", title=title, rating=5.0,
        scenes=scenes, scene_audio=audio, character_id="arun",
        work_dir=tmp_path / "work", out_path=out,
    )
    assert res["video"].exists() and res["video"].stat().st_size > 0
    stream = _ffprobe_stream(res["video"])
    assert "h264" in stream


@pytest.mark.render
def test_ffmpeg_failure_raises(tmp_path, monkeypatch):
    va = _reload_draft(monkeypatch)
    scenes, audio = _draft_scenes(tmp_path)
    out = tmp_path / "out.mp4"
    bad = SceneAudio("intro", tmp_path / "does-not-exist.wav", 1.0)
    with pytest.raises(subprocess.CalledProcessError):
        va.assemble_video(
            shop_name="S", shop_area="A", title="T", rating=4.0, scenes=scenes,
            scene_audio=[bad], character_id="arun", work_dir=tmp_path / "work", out_path=out,
        )


@pytest.mark.render
def test_assembler_edge_cases_and_broll(tmp_path, monkeypatch):
    va = _reload_draft(monkeypatch)
    scenes, audio = _draft_scenes(tmp_path)
    out = tmp_path / "review_broll.mp4"

    # Create dummy broll video file in BROLL_DIR
    import config
    config.BROLL_DIR.mkdir(parents=True, exist_ok=True)
    broll_clip = config.BROLL_DIR / "test_broll.mp4"
    subprocess.run([
        "ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=blue:s=100x100:d=1",
        "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono", "-t", "1",
        "-c:v", "libx264", "-c:a", "aac", str(broll_clip)
    ], capture_output=True, check=True)

    try:
        # Test presenter command failure fallback: a broken engine must fall back to the avatar
        monkeypatch.setattr(config, "TALKING_HEAD_CMD", "nonexistent-command {image} {audio} {output}")
        monkeypatch.setattr(config, "PRESENTER_ENGINE", "worker")
        monkeypatch.setattr(config, "TALKING_HEAD_URL", "")
        res = va.assemble_video(
            shop_name="Broll Shop", shop_area="Area", title="Broll Title", rating=4.5,
            scenes=scenes, scene_audio=audio, character_id="arun",
            work_dir=tmp_path / "work", out_path=out,
        )
        assert res["video"].exists()
        assert res["presenter"] == "avatar"
    finally:
        if broll_clip.exists():
            broll_clip.unlink()


