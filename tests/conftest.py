"""Pytest fixtures for the AI Food Reviewer Engine.

Provides:
- temp_data_dir: isolated writable data dir under tmp_path
- db: a fresh SQLite database per test (backend modules reloaded against it)
- app: the FastAPI app configured for the temp data dir
- client: a FastAPI TestClient against `app`
- fake_clock: deterministic `time.time()` stub
- fake_sleep: records `time.sleep()` calls instead of sleeping
- stub_tts: a stub TTS that writes tiny valid WAV files via the stdlib `wave` module
"""
import importlib
import sys
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


def _load_backend(monkeypatch, data_dir):
    """Load (or reload) backend modules so they use `data_dir` for state."""
    import config as config_module
    import database as database_module

    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setenv("DB_PATH", str(data_dir / "reviews.db"))
    monkeypatch.setenv("OUTPUT_DIR", str(data_dir / "outputs"))
    monkeypatch.setenv("WORK_DIR", str(data_dir / "work"))
    monkeypatch.setenv("UPLOAD_DIR", str(data_dir / "uploads"))
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setenv("CORS_ORIGINS", "*")

    importlib.reload(config_module)
    importlib.reload(database_module)
    database_module.DB_PATH = config_module.DB_PATH
    database_module.OUTPUT_DIR = config_module.OUTPUT_DIR
    database_module.WORK_DIR = config_module.WORK_DIR

    import main as main_module
    importlib.reload(main_module)
    return config_module, database_module, main_module


def _write_wav(path, duration=0.5, rate=44100):
    frames = int(rate * duration)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * frames)


@pytest.fixture
def temp_data_dir(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    for name in ("outputs", "work", "uploads"):
        (data_dir / name).mkdir(parents=True, exist_ok=True)
    config_mod, database_mod, main_mod = _load_backend(monkeypatch, data_dir)
    database_mod.init_db()
    return SimpleNamespace(data=data_dir, config=config_mod, database=database_mod, main=main_mod)


@pytest.fixture
def db(temp_data_dir):
    return temp_data_dir.database


@pytest.fixture
def app(temp_data_dir):
    return temp_data_dir.main.app


@pytest.fixture
def client(temp_data_dir):
    temp_data_dir.database.init_db()
    with TestClient(temp_data_dir.main.app) as c:
        yield c


@pytest.fixture
def fake_clock(monkeypatch):
    now = [1_000_000.0]

    def t():
        return now[0]

    monkeypatch.setattr(time, "time", t)
    return SimpleNamespace(now=lambda: now[0], advance=lambda dt: now.__setitem__(0, now[0] + dt))


@pytest.fixture
def fake_sleep(monkeypatch):
    calls = []

    def _sleep(secs):
        calls.append(float(secs))

    monkeypatch.setattr(time, "sleep", _sleep)
    return calls


@pytest.fixture
def stub_tts(tmp_path):
    def synthesize(scenes, language, gender, out_dir):
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        paths = []
        total = 0.0
        for i, _scene in enumerate(scenes):
            path = out_dir / f"scene_{i}.wav"
            _write_wav(path, duration=0.5)
            paths.append(str(path))
            total += 0.5
        return SimpleNamespace(
            audio_path=paths[0] if paths else None,
            engine_used="stub",
            duration_sec=total,
            attempts=[("stub", None)],
        )

    return synthesize
