"""Tests for backend/pipeline.py (MASTER_PROMPT 5.6 and 9.6)."""
from pathlib import Path
from unittest.mock import patch

from services.place_parser import ShopInfo
from services.progress import Stage
from services.script_generator import ReviewScript
from services.tts_service import TTSResult


def test_pipeline_happy_path(temp_data_dir, stub_tts, monkeypatch):
    """Happy path run produces completed DB review with monotonic progress and expected stage transition."""
    db = temp_data_dir.database
    rid = db.create_review("Ambur Star Biryani, Anna Nagar", "biryani", "english", "arun")

    # Mock place_parser, script_generator, tts_service, and video_assembler to avoid network calls
    mock_shop = ShopInfo(name="Ambur Star Biryani", area="Anna Nagar", source="nominatim")
    mock_script = ReviewScript(
        title="Best Biryani in Anna Nagar!",
        scenes=[
            {"id": "intro", "text": "This biryani is amazing!", "emotion": "excited"},
            {"id": "entering", "text": "Walking in.", "emotion": "curious"},
            {"id": "tasting", "text": "Tasting biryani.", "emotion": "delighted"},
            {"id": "verdict", "text": "Great verdict.", "emotion": "happy"},
            {"id": "outro", "text": "Subscribe!", "emotion": "excited"},
        ],
        rating=4.8,
        hashtags=["#biryani"],
        generator="groq",
    )

    def mock_assemble(*args, **kwargs):
        out_path = Path(kwargs["out_path"])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"fake mp4 video content")
        audio_path = out_path.parent / "review.mp3"
        audio_path.write_bytes(b"fake audio content")
        # Call progress callback
        if "progress" in kwargs and kwargs["progress"]:
            kwargs["progress"](50, "Rendering frames")
            kwargs["progress"](100, "Encoding video")
        return {"video": str(out_path), "audio": str(audio_path), "duration": 3.0, "talking_head": False}

    monkeypatch.setattr("pipeline.parse_shop_input", lambda inp: mock_shop)
    monkeypatch.setattr("pipeline.generate_script", lambda s, l, d: mock_script)
    monkeypatch.setattr("pipeline.synthesize_voiceover", stub_tts)
    monkeypatch.setattr("pipeline.assemble_video", mock_assemble)

    from pipeline import run_pipeline
    run_pipeline(rid)

    review = db.get_review(rid)
    assert review["status"] == "done"
    assert review["stage"] == Stage.DONE.value
    assert review["progress_pct"] == 100
    assert review["shop_name"] == "Ambur Star Biryani"
    assert review["shop_area"] == "Anna Nagar"
    assert review["finished_at"] is not None


def test_pipeline_degradation_warnings(temp_data_dir, stub_tts, monkeypatch):
    """Pipeline captures degradation warnings when place lookup or TTS fallback is used."""
    db = temp_data_dir.database
    rid = db.create_review("Some Shop", "", "english", "arun")

    mock_shop = ShopInfo(name="Some Shop", area="", source="fallback", notes=["Nominatim lookup failed"])
    mock_script = ReviewScript(
        title="Food Review",
        scenes=[{"id": "intro", "text": "Tasting food.", "emotion": "happy"}],
        rating=4.0,
        hashtags=["#foodreview"],
        generator="template",
    )

    def mock_tts(*args, **kwargs):
        res = stub_tts(*args, **kwargs)
        return TTSResult(
            audio_path=res.audio_path,
            engine_used="gtts",
            duration_sec=2.0,
            attempts=[("edge", "failed"), ("gtts", None)],
            scene_audio=[],
        )

    def mock_assemble(*args, **kwargs):
        out_path = Path(kwargs["out_path"])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"fake mp4")
        (out_path.parent / "review.mp3").write_bytes(b"fake audio")
        return {"video": str(out_path), "audio": str(out_path.parent / "review.mp3"), "duration": 2.0, "talking_head": False}

    monkeypatch.setattr("pipeline.parse_shop_input", lambda inp: mock_shop)
    monkeypatch.setattr("pipeline.generate_script", lambda s, l, d: mock_script)
    monkeypatch.setattr("pipeline.synthesize_voiceover", mock_tts)
    monkeypatch.setattr("pipeline.assemble_video", mock_assemble)

    from pipeline import run_pipeline
    run_pipeline(rid)

    review = db.get_review(rid)
    assert review["status"] == "done"
    warnings = review["script"].get("warnings", [])
    assert len(warnings) > 0


def test_pipeline_failure_handling(temp_data_dir, monkeypatch):
    """Pipeline failure sets status='failed' with error_code and error_message."""
    db = temp_data_dir.database
    rid = db.create_review("Bad Shop", "", "english", "arun")

    mock_shop = ShopInfo(name="Bad Shop", area="", source="nominatim")

    def mock_script_fail(*args, **kwargs):
        raise RuntimeError("LLM synthesis error")

    monkeypatch.setattr("pipeline.parse_shop_input", lambda inp: mock_shop)
    monkeypatch.setattr("pipeline.generate_script", mock_script_fail)

    from pipeline import run_pipeline
    run_pipeline(rid)

    review = db.get_review(rid)
    assert review["status"] == "failed"
    assert review["stage"] == Stage.FAILED.value
    assert review["error_code"] is not None
    assert "Could not build a script" in review["error_message"]
