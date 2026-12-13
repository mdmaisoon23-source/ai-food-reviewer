"""Tests for backend/services/tts_service.py (MASTER_PROMPT 5.4).

Covers: chain order (Edge OK; Edge fails -> gTTS; both fail -> espeak; all fail ->
TTSError with attempts), empty/too-short audio rejection, language -> voice mapping,
espeak-ng-absent silent fallback, and ffprobe duration measurement (render marker).

All network and FFmpeg calls are mocked in unit tests; only the render marker probes
a real WAV through ffprobe.
"""
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest

import services.tts_service as tts
from services.tts_service import (
    CaptionChunk,
    SceneAudio,
    TTSError,
    TTSResult,
    _offline_tts,
    _write_silent,
    synthesize_scenes,
    synthesize_voiceover,
)


def _scene(sid: str, text: str = "hello") -> SimpleNamespace:
    return SimpleNamespace(id=sid, text=text)


def _write_wav(path: Path, duration: float = 0.5, rate: int = 44100) -> None:
    frames = int(rate * duration)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * frames)


def _install_defaults(monkeypatch, tmp_path, edge_ok=True):
    """Monkeypatch the blocking/FFmpeg internals so no network or FFmpeg is needed."""
    if edge_ok:
        async def fake_edge(text, voice, out):
            _write_wav(out, 0.5)
            return [CaptionChunk(0, 0.5, text)]
    else:
        async def fake_edge(text, voice, out):
            raise RuntimeError("edge down")
    monkeypatch.setattr(tts, "_edge_tts", fake_edge)

    def fake_gtts(text, lang, out):
        _write_wav(out, 0.5)

    monkeypatch.setattr(tts, "_gtts", fake_gtts)
    monkeypatch.setattr(tts, "_write_silent", lambda p, s: _write_wav(p, s))
    monkeypatch.setattr(tts, "probe_duration", lambda p: 0.5)
    monkeypatch.setattr(
        tts, "_concat_normalized",
        lambda sa, vp: (vp.write_bytes(b""), vp)[1],
    )


# --------------------------------------------------------------------------- chain order

def test_edge_tts_ok_used(monkeypatch, tmp_path):
    _install_defaults(monkeypatch, tmp_path, edge_ok=True)
    result = synthesize_voiceover([_scene("s1", "hello world")], "english", "female", tmp_path)
    assert isinstance(result, TTSResult)
    assert result.engine_used == "edge-tts"
    assert result.attempts == [("edge-tts", None)]
    assert result.duration_sec == 0.5
    assert result.audio_path.exists()
    assert len(result.scene_audio) == 1
    assert result.scene_audio[0].engine == "edge-tts"


def test_edge_fails_gtts_used(monkeypatch, tmp_path):
    def boom_edge(text, voice, out):
        raise RuntimeError("edge down")

    async def fake_edge(text, voice, out):
        raise RuntimeError("edge down")

    monkeypatch.setattr(tts, "_edge_tts", fake_edge)
    def fake_gtts(text, lang, out):
        _write_wav(out, 0.5)
    monkeypatch.setattr(tts, "_gtts", fake_gtts)
    monkeypatch.setattr(tts, "_write_silent", lambda p, s: _write_wav(p, s))
    monkeypatch.setattr(tts, "probe_duration", lambda p: 0.5)
    monkeypatch.setattr(tts, "_concat_normalized", lambda sa, vp: (vp.write_bytes(b""), vp)[1])

    result = synthesize_voiceover([_scene("s1", "hello")], "english", "female", tmp_path)
    assert result.engine_used == "gtts"
    assert result.attempts == [("edge-tts", "edge down"), ("gtts", None)]


def test_both_fail_espeak_used(monkeypatch, tmp_path):
    async def fake_edge(text, voice, out):
        raise RuntimeError("edge down")
    def fake_gtts(text, lang, out):
        raise RuntimeError("gtts down")
    monkeypatch.setattr(tts, "_edge_tts", fake_edge)
    monkeypatch.setattr(tts, "_gtts", fake_gtts)
    monkeypatch.setattr(tts, "_offline_tts", lambda text, lang, out: (_write_wav(out, 0.5), "espeak")[1])
    monkeypatch.setattr(tts, "_write_silent", lambda p, s: _write_wav(p, s))
    monkeypatch.setattr(tts, "probe_duration", lambda p: 0.5)
    monkeypatch.setattr(tts, "_concat_normalized", lambda sa, vp: (vp.write_bytes(b""), vp)[1])

    result = synthesize_voiceover([_scene("s1", "hello")], "tamil", "male", tmp_path)
    assert result.engine_used == "espeak"
    assert result.attempts == [
        ("edge-tts", "edge down"),
        ("gtts", "gtts down"),
        ("espeak", None),
    ]


def test_all_fail_raises_tts_error_with_attempts(monkeypatch, tmp_path):
    async def fake_edge(text, voice, out):
        raise RuntimeError("edge down")
    def fake_gtts(text, lang, out):
        raise RuntimeError("gtts down")
    def fake_offline(text, lang, out):
        raise RuntimeError("offline down")
    monkeypatch.setattr(tts, "_edge_tts", fake_edge)
    monkeypatch.setattr(tts, "_gtts", fake_gtts)
    monkeypatch.setattr(tts, "_offline_tts", fake_offline)
    monkeypatch.setattr(tts, "_write_silent", lambda p, s: (_ for _ in ()).throw(RuntimeError("no disk")))
    monkeypatch.setattr(tts, "probe_duration", lambda p: 0.5)
    monkeypatch.setattr(tts, "_concat_normalized", lambda sa, vp: (_ for _ in ()).throw(RuntimeError("no concat")))

    with pytest.raises(TTSError) as exc:
        synthesize_voiceover([_scene("s1", "hello"), _scene("s2", "hi")], "english", "female", tmp_path)
    assert exc.value.attempts, "attempts must be recorded"
    assert all(engine for engine, _ in exc.value.attempts)


# --------------------------------------------------------------------------- empty / too-short audio

def test_voiceover_too_short_rejected(monkeypatch, tmp_path):
    _install_defaults(monkeypatch, tmp_path, edge_ok=True)
    monkeypatch.setattr(tts, "probe_duration", lambda p: 0.0)  # below MIN_AUDIO_SEC
    with pytest.raises(TTSError) as exc:
        synthesize_voiceover([_scene("s1", "hello")], "english", "female", tmp_path)
    assert "too short" in exc.value.message


# --------------------------------------------------------------------------- language -> voice mapping

def test_voice_mapping_tamil_female(monkeypatch, tmp_path):
    captured = {}
    async def fake_edge(text, voice, out):
        captured["voice"] = voice
        _write_wav(out, 0.5)
        return [CaptionChunk(0, 0.5, text)]
    monkeypatch.setattr(tts, "_edge_tts", fake_edge)
    def fake_gtts(text, lang, out):
        _write_wav(out, 0.5)
    monkeypatch.setattr(tts, "_gtts", fake_gtts)
    monkeypatch.setattr(tts, "_write_silent", lambda p, s: _write_wav(p, s))
    monkeypatch.setattr(tts, "probe_duration", lambda p: 0.5)
    monkeypatch.setattr(tts, "_concat_normalized", lambda sa, vp: (vp.write_bytes(b""), vp)[1])

    synthesize_voiceover([_scene("s1", "வணக்கம்")], "tamil", "female", tmp_path)
    assert captured["voice"] == "ta-IN-PallaviNeural"


def test_voice_mapping_english_female(monkeypatch, tmp_path):
    captured = {}
    async def fake_edge(text, voice, out):
        captured["voice"] = voice
        _write_wav(out, 0.5)
        return [CaptionChunk(0, 0.5, text)]
    monkeypatch.setattr(tts, "_edge_tts", fake_edge)
    def fake_gtts(text, lang, out):
        _write_wav(out, 0.5)
    monkeypatch.setattr(tts, "_gtts", fake_gtts)
    monkeypatch.setattr(tts, "_write_silent", lambda p, s: _write_wav(p, s))
    monkeypatch.setattr(tts, "probe_duration", lambda p: 0.5)
    monkeypatch.setattr(tts, "_concat_normalized", lambda sa, vp: (vp.write_bytes(b""), vp)[1])

    synthesize_voiceover([_scene("s1", "hello")], "english", "female", tmp_path)
    assert captured["voice"] == "en-IN-NeerjaNeural"


# --------------------------------------------------------------------------- espeak absent -> silent fallback (no import crash)

def test_offline_tts_silent_when_espeak_absent(tmp_path, monkeypatch):
    # Pretend no espeak binary exists: CI runners install espeak-ng, so relying on the
    # machine's real PATH made this test fail there while passing on a bare box.
    monkeypatch.setattr("shutil.which", lambda _name: None)
    out = tmp_path / "offline.mp3"
    engine = _offline_tts("hello world this is a test", "en", out)
    assert engine == "silent"
    assert out.exists() and out.stat().st_size > 0


# --------------------------------------------------------------------------- synthesize_scenes compatibility

def test_synthesize_scenes_returns_scene_audio_and_engines(monkeypatch, tmp_path):
    async def fake_edge(text, voice, out):
        _write_wav(out, 0.5)
        return [CaptionChunk(0, 0.5, "hi")]
    monkeypatch.setattr(tts, "_edge_tts", fake_edge)
    monkeypatch.setattr(tts, "_gtts", lambda text, lang, out: _write_wav(out, 0.5))
    monkeypatch.setattr(tts, "_write_silent", lambda p, s: _write_wav(p, s))
    monkeypatch.setattr(tts, "probe_duration", lambda p: 0.5)

    scenes = [_scene("intro", "first"), _scene("outro", "last")]
    out = synthesize_scenes(scenes, "english", "female", tmp_path)
    assert len(out) == 2
    assert [sa.scene_id for sa in out] == ["intro", "outro"]
    assert all(isinstance(sa, SceneAudio) and sa.engine for sa in out)
    assert tts.synthesize_scenes.last_engines == ["edge-tts"]


# --------------------------------------------------------------------------- ffprobe on a real WAV (render marker)

@pytest.mark.render
def test_ffprobe_measures_real_wav(tmp_path):
    p = tmp_path / "real.wav"
    _write_silent(p, 0.5)
    duration = tts.probe_duration(p)
    assert duration >= 0.4
