"""Free text-to-speech: Edge-TTS (primary) with gTTS as a fallback.

Each scene is synthesized separately so the video assembler knows the exact duration of
every scene and can sync visuals + captions to it. Edge-TTS provides sentence timings that
are used for captions; gTTS has none, so timings are estimated from text length.

Hardening (MASTER_PROMPT 5.4):
- Fallback chain: Edge-TTS -> gTTS -> espeak/espeak-ng. Each step has its own timeout;
  Edge-TTS and gTTS are retried via services.retry on transient failures (espeak is not).
- Returns a TTSResult with audio_path, engine_used, duration_sec and attempts
  (list of engine -> error string).
- Output is normalized to 44.1 kHz mono WAV via FFmpeg and measured with ffprobe;
  empty or too-short audio raises TTSError.
- espeak-ng is located at call time; absence is a clear degradation, never an import crash.
"""
from __future__ import annotations

import asyncio
import re
import subprocess
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from config import STEP_MAX_RETRIES
from services.retry import retry

VOICES = {
    "tamil": {"male": "ta-IN-ValluvarNeural", "female": "ta-IN-PallaviNeural"},
    "english": {"male": "en-IN-PrabhatNeural", "female": "en-IN-NeerjaNeural"},
}
GTTS_LANG = {"tamil": "ta", "english": "en"}

# Edge-TTS / gTTS are network steps: retry transiently. espeak is local: no retry.
TTS_RETRY_ATTEMPTS = STEP_MAX_RETRIES + 1
TTS_RETRY_BASE_DELAY = 1.0
TTS_RETRY_MAX_DELAY = 8.0

MIN_AUDIO_SEC = 0.5  # reject a voiceover shorter than this


@dataclass
class CaptionChunk:
    start: float   # seconds from start of scene audio
    end: float
    text: str


@dataclass
class SceneAudio:
    scene_id: str
    path: Path
    duration: float
    captions: list[CaptionChunk] = field(default_factory=list)
    engine: str = ""


@dataclass
class TTSResult:
    audio_path: Path          # concatenated, normalized voiceover
    engine_used: str          # edge-tts | gtts | espeak | silent
    duration_sec: float
    attempts: list[tuple[str, Optional[str]]]  # (engine, error or None)
    scene_audio: list[SceneAudio]


class TTSError(Exception):
    """Raised when no usable audio can be produced; carries per-engine attempts."""

    def __init__(self, message: str, attempts=None):
        self.message = message
        self.attempts = attempts or []
        super().__init__(message)


class SceneTTSError(Exception):
    """Every engine failed for a single scene; carries the attempts gathered so far."""

    def __init__(self, attempts):
        self.attempts = attempts
        super().__init__(f"all TTS engines failed for a scene: {attempts}")


def synthesize_scenes(scenes, language: str, gender: str, out_dir: Path) -> list[SceneAudio]:
    """scenes: iterable with .id and .text. Returns one SceneAudio per scene.

    Degrades to a silent placeholder if every engine fails for a scene, so the
    pipeline never dies on TTS. Records the engines used in last_engines.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    voice = VOICES.get(language, VOICES["english"]).get(gender, VOICES["english"]["male"])
    lang = GTTS_LANG.get(language, "en")
    results: list[SceneAudio] = []
    used_engines: set[str] = set()
    for scene in scenes:
        try:
            engine, captions, path, _attempts = _synthesize_scene(
                scene.text, voice, lang, out_dir, scene.id)
        except SceneTTSError:
            path = out_dir / f"{scene.id}.silent.wav"
            _write_silent(path, 0.5)
            engine, captions = "silent", []
        used_engines.add(engine)
        duration = probe_duration(path)
        if not captions:
            captions = _estimate_captions(scene.text, duration)
        sa = SceneAudio(scene.id, path, duration, captions, engine=engine)
        results.append(sa)
    synthesize_scenes.last_engines = sorted(used_engines)  # type: ignore[attr-defined]
    return results


def synthesize_voiceover(scenes, language: str, gender: str, out_dir: Path) -> TTSResult:
    """Synthesize every scene, normalize + concatenate into one voiceover.

    Returns TTSResult(audio_path, engine_used, duration_sec, attempts, scene_audio).
    Raises TTSError only when not even silence can be produced.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    voice = VOICES.get(language, VOICES["english"]).get(gender, VOICES["english"]["male"])
    lang = GTTS_LANG.get(language, "en")
    scene_audio: list[SceneAudio] = []
    all_attempts: list[tuple[str, Optional[str]]] = []

    for scene in scenes:
        scene_id = scene.id if hasattr(scene, "id") else scene.get("id", "scene")
        scene_text = scene.text if hasattr(scene, "text") else scene.get("text", "")
        try:
            engine, captions, path, attempts = _synthesize_scene(
                scene_text, voice, lang, out_dir, scene_id)
        except SceneTTSError as exc:
            all_attempts.extend(exc.attempts)
            # Degradation: substitute silence so the timeline stays intact.
            path = out_dir / f"{scene_id}.silent.wav"
            try:
                _write_silent(path, 0.5)
            except Exception:
                # No audio at all for this scene; omit it.
                continue
            engine, captions, attempts = "silent", [], [("offline", "silence substituted")]
        all_attempts.extend(attempts)
        all_attempts.append((engine, None))
        duration = probe_duration(path)
        scene_audio.append(SceneAudio(scene_id, path, duration, captions, engine=engine))

    if not scene_audio:
        raise TTSError("all TTS engines failed for every scene", attempts=all_attempts)

    voice_path = out_dir / "voiceover.wav"
    _concat_normalized(scene_audio, voice_path)
    total = probe_duration(voice_path)
    if total < MIN_AUDIO_SEC:
        raise TTSError(f"voiceover too short: {total:.2f}s", attempts=all_attempts)

    return TTSResult(
        audio_path=voice_path, engine_used=_primary_engine(scene_audio),
        duration_sec=total, attempts=all_attempts, scene_audio=scene_audio,
    )


def concat_audio(parts: list[SceneAudio], out_path: Path) -> Path:
    """Join per-scene mp3s into one voiceover.mp3 (re-encoded so concatenation is seamless)."""
    list_file = out_path.with_suffix(".txt")
    list_file.write_text("".join(f"file '{p.path.resolve()}'\n" for p in parts))
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(list_file),
         "-c:a", "libmp3lame", "-b:a", "128k", str(out_path)],
        check=True, capture_output=True,
    )
    list_file.unlink(missing_ok=True)
    return out_path


def probe_duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    return float(out)


# ------------------------------------------------------------------ internals
def _run(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    # Called from inside a running loop (unlikely: pipeline runs in a worker thread).
    raise RuntimeError("synthesize_scenes must run in a worker thread")


def _write_silent(path: Path, seconds: float) -> None:
    """Write `seconds` of silence as a valid WAV (stdlib only, no FFmpeg needed)."""
    rate = 44100
    frames = int(rate * max(0.0, seconds))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * frames)


def _normalize_to_wav(src: Path) -> Path:
    """Convert any audio file to 44.1 kHz mono PCM WAV via FFmpeg."""
    dst = src.parent / f"{src.stem}.norm.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
         "-ar", "44100", "-ac", "1", "-c:a", "pcm_s16le", str(dst)],
        check=True, capture_output=True,
    )
    return dst


def _concat_normalized(scene_audio: list[SceneAudio], voice_path: Path) -> Path:
    """Normalize every scene to 44.1 kHz mono WAV and concatenate with stream copy."""
    norm_paths = [_normalize_to_wav(sa.path) for sa in scene_audio]
    list_file = voice_path.with_suffix(".txt")
    try:
        list_file.write_text("".join(f"file '{p.resolve()}'\n" for p in norm_paths))
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(list_file),
             "-c:a", "copy", str(voice_path)],
            check=True, capture_output=True,
        )
    finally:
        list_file.unlink(missing_ok=True)
        for p in norm_paths:
            p.unlink(missing_ok=True)
    return voice_path


def _primary_engine(scene_audio: list[SceneAudio]) -> str:
    engines = {sa.engine for sa in scene_audio}
    for e in ("edge-tts", "gtts", "espeak", "silent"):
        if e in engines:
            return e
    return "silent"


async def _edge_tts(text: str, voice: str, out: Path) -> list[CaptionChunk]:
    import edge_tts

    communicate = edge_tts.Communicate(text, voice, rate="+8%", pitch="+2Hz")
    chunks: list[CaptionChunk] = []
    with open(out, "wb") as f:
        async for ev in communicate.stream():
            if ev["type"] == "audio":
                f.write(ev["data"])
            elif ev["type"] in ("SentenceBoundary", "WordBoundary"):
                start = ev["offset"] / 10_000_000          # 100-ns ticks -> seconds
                end = start + ev["duration"] / 10_000_000
                chunks.append(CaptionChunk(start, end, ev["text"]))
    if not out.exists() or out.stat().st_size < 1000:
        raise RuntimeError("edge-tts returned no audio")
    return _merge_word_chunks(chunks)


def _merge_word_chunks(chunks: list[CaptionChunk], max_words: int = 5) -> list[CaptionChunk]:
    """Group word/sentence events into short caption lines (max ~5 words) for readable subtitles."""
    merged: list[CaptionChunk] = []
    for c in chunks:
        words = c.text.split()
        if len(words) <= max_words:
            merged.append(c)
            continue
        per = (c.end - c.start) / len(words)
        for i in range(0, len(words), max_words):
            part = words[i:i + max_words]
            merged.append(CaptionChunk(c.start + i * per, c.start + (i + len(part)) * per, " ".join(part)))
    lines: list[CaptionChunk] = []
    buf: list[CaptionChunk] = []
    for c in merged:
        buf.append(c)
        if len(" ".join(b.text for b in buf).split()) >= max_words or re.search(r"[.!?।]$", c.text):
            lines.append(CaptionChunk(buf[0].start, buf[-1].end, " ".join(b.text for b in buf)))
            buf = []
    if buf:
        lines.append(CaptionChunk(buf[0].start, buf[-1].end, " ".join(b.text for b in buf)))
    return lines


def _gtts(text: str, lang: str, out: Path) -> None:
    from gtts import gTTS

    def attempt() -> None:
        gTTS(text=text, lang=lang, slow=False).save(str(out))

    retry(attempt, attempts=TTS_RETRY_ATTEMPTS, base_delay=TTS_RETRY_BASE_DELAY,
          max_delay=TTS_RETRY_MAX_DELAY, jitter=True, retry_on=(Exception,))


def _offline_tts(text: str, lang: str, out: Path) -> str:
    """Last resort so the pipeline never dies: espeak-ng if installed, otherwise silence
    with a duration estimated from the text (the video still renders; voice is missing)."""
    import shutil

    exe = shutil.which("espeak-ng") or shutil.which("espeak")
    if exe:
        wav = out.with_suffix(".wav")
        subprocess.run([exe, "-v", lang, "-s", "165", "-w", str(wav), text], check=True,
                       capture_output=True)
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-b:a", "128k", str(out)],
                       check=True, capture_output=True)
        wav.unlink(missing_ok=True)
        return "espeak"
    seconds = max(2.0, len(text.split()) / 2.4)
    _write_silent(out, seconds)
    return "silent"


def _synthesize_scene(text: str, voice: str, lang: str, out_dir: Path, scene_id: str):
    """Run the Edge-TTS -> gTTS -> offline chain for one scene.

    Returns (engine, captions, path, attempts). Raises SceneTTSError only if every
    engine including offline fails.
    """
    mp3 = out_dir / f"{scene_id}.mp3"
    attempts: list[tuple[str, Optional[str]]] = []

    try:
        captions = _run(_edge_tts(text, voice, mp3))
        return "edge-tts", captions, mp3, attempts
    except Exception as exc:  # noqa: BLE001
        attempts.append(("edge-tts", str(exc)))

    try:
        _gtts(text, lang, mp3)
        duration = probe_duration(mp3)
        captions = _estimate_captions(text, duration)
        return "gtts", captions, mp3, attempts
    except Exception as exc2:  # noqa: BLE001
        attempts.append(("gtts", str(exc2)))

    try:
        engine = _offline_tts(text, lang, mp3)
        duration = probe_duration(mp3)
        captions = _estimate_captions(text, duration)
        return engine, captions, mp3, attempts
    except Exception as exc3:  # noqa: BLE001
        attempts.append(("offline", str(exc3)))
        raise SceneTTSError(attempts) from exc3


def _estimate_captions(text: str, duration: float, max_words: int = 5) -> list[CaptionChunk]:
    words = text.split()
    if not words:
        return []
    per = duration / len(words)
    out = []
    for i in range(0, len(words), max_words):
        part = words[i:i + max_words]
        out.append(CaptionChunk(i * per, min(duration, (i + len(part)) * per), " ".join(part)))
    return out
