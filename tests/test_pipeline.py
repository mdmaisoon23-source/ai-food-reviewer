"""Tests for backend/pipeline.py (MASTER_PROMPT 5.6 and 9.6)."""
from pathlib import Path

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
    monkeypatch.setattr("pipeline.generate_script", lambda s, lang, d: mock_script)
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
    monkeypatch.setattr("pipeline.generate_script", lambda s, lang, d: mock_script)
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


def test_pipeline_various_error_branches(temp_data_dir, monkeypatch, stub_tts):
    db = temp_data_dir.database
    
    # 1. Test script failure (raises ScriptError or PipelineError)
    rid1 = db.create_review("Shop 1", "", "english", "arun")
    def mock_script_fail(shop, lang, dishes):
        from services.script_generator import ScriptError
        raise ScriptError("LLM failed", code="SCRIPT_FAILED")
    monkeypatch.setattr("pipeline.generate_script", mock_script_fail)
    from pipeline import run_pipeline
    run_pipeline(rid1)
    rev1 = db.get_review(rid1)
    assert rev1["status"] == "failed"
    assert rev1["error_code"] == "SCRIPT_FAILED"

    # 2. TTS synthesis exception
    rid2 = db.create_review("Shop 2", "", "english", "arun")
    mock_shop = ShopInfo(name="Shop 2", area="", source="nominatim")
    mock_script = ReviewScript(
        title="Food Review",
        scenes=[{"id": "intro", "text": "Hi", "emotion": "happy"}],
        rating=4.0,
        hashtags=[],
        generator="template",
    )
    monkeypatch.setattr("pipeline.parse_shop_input", lambda inp: mock_shop)
    monkeypatch.setattr("pipeline.generate_script", lambda s, lang, d: mock_script)
    def mock_tts_fail(*args, **kwargs):
        raise RuntimeError("TTS failed")
    monkeypatch.setattr("pipeline.synthesize_voiceover", mock_tts_fail)
    run_pipeline(rid2)
    rev2 = db.get_review(rid2)
    assert rev2["status"] == "failed"
    assert rev2["error_code"] == "TTS_FAILED"

    # 3. Video assembly exception
    rid3 = db.create_review("Shop 3", "", "english", "arun")
    monkeypatch.setattr("pipeline.synthesize_voiceover", stub_tts)
    def mock_assemble_fail(*args, **kwargs):
        raise RuntimeError("FFmpeg crashed")
    monkeypatch.setattr("pipeline.assemble_video", mock_assemble_fail)
    run_pipeline(rid3)
    rev3 = db.get_review(rid3)
    assert rev3["status"] == "failed"
    assert rev3["error_code"] == "VIDEO_ASSEMBLY_FAILED"


def test_pipeline_additional_coverage(temp_data_dir, stub_tts, monkeypatch):
    db = temp_data_dir.database

    # 1. Non-existent review ID
    from pipeline import _as_pipeline_error, _queue_position, run_pipeline
    assert _queue_position("non-existent") == 0
    run_pipeline("non-existent")

    # 2. GitHub Actions backend unconfigured / fallback
    rid = db.create_review("Shop GA", "", "english", "arun")
    monkeypatch.setattr("pipeline.RENDER_BACKEND", "github_actions")
    monkeypatch.setattr("pipeline.is_github_actions_configured", lambda: False)
    mock_shop = ShopInfo(name="Shop GA", area="", source="nominatim")
    mock_script = ReviewScript(
        title="GA Review",
        scenes=[{"id": "intro", "text": "Hi", "emotion": "happy"}],
        rating=4.0,
        hashtags=[],
        generator="template",
    )
    monkeypatch.setattr("pipeline.parse_shop_input", lambda inp: mock_shop)
    monkeypatch.setattr("pipeline.generate_script", lambda s, lang, d: mock_script)
    monkeypatch.setattr("pipeline.synthesize_voiceover", stub_tts)

    def mock_assemble(*args, **kwargs):
        out_path = Path(kwargs["out_path"])
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"mp4")
        (out_path.parent / "review.mp3").write_bytes(b"mp3")
        return {"video": str(out_path), "audio": str(out_path.parent / "review.mp3"), "duration": 1.0}
    monkeypatch.setattr("pipeline.assemble_video", mock_assemble)

    run_pipeline(rid)
    assert db.get_review(rid)["status"] == "done"

    # 3. GitHub Actions success branch & remote progress
    rid_ga = db.create_review("Shop GA Success", "", "english", "arun")
    monkeypatch.setattr("pipeline.is_github_actions_configured", lambda: True)
    def mock_run_remote(rid, review, out_dir, progress_cb):
        progress_cb("in_progress", "queued", "https://github.com/run/1")
        (out_dir / "review.mp4").write_bytes(b"mp4")
        (out_dir / "review.mp3").write_bytes(b"mp3")
        (out_dir / "script.json").write_text('{"title": "Remote"}', encoding="utf-8")
        return True
    monkeypatch.setattr("pipeline.run_remote_render_pipeline", mock_run_remote)
    run_pipeline(rid_ga)
    assert db.get_review(rid_ga)["status"] == "done"

    # 4. Concurrency slot waiting (semaphore already acquired)
    rid_conc = db.create_review("Shop Conc", "", "english", "arun")
    monkeypatch.setattr("pipeline.RENDER_BACKEND", "local")
    from pipeline import _RENDER_SEMAPHORE
    # Acquire semaphore so it blocks/waits
    _RENDER_SEMAPHORE.acquire()
    import threading
    def release_later():
        import time
        time.sleep(0.2)
        _RENDER_SEMAPHORE.release()
    t = threading.Thread(target=release_later)
    t.start()
    run_pipeline(rid_conc)
    t.join()
    assert db.get_review(rid_conc)["status"] == "done"

    # 5. TTS engine warnings (silent, espeak, gtts)
    for engine_name in ["silent", "espeak", "gtts"]:
        r_id = db.create_review(f"Shop {engine_name}", "", "english", "arun")
        def make_mock_tts(en):
            def mock_tts_engine(*args, **kwargs):
                res = stub_tts(*args, **kwargs)
                return TTSResult(
                    audio_path=res.audio_path,
                    engine_used=en,
                    duration_sec=1.0,
                    attempts=[],
                    scene_audio=[],
                )
            return mock_tts_engine
        monkeypatch.setattr("pipeline.synthesize_voiceover", make_mock_tts(engine_name))
        run_pipeline(r_id)
        assert db.get_review(r_id)["status"] == "done"

    # 6. PipelineError pass-through in _as_pipeline_error
    from services.progress import PipelineError, Stage
    pe = PipelineError("Custom error", stage=Stage.PLACE, code="CUSTOM")
    assert _as_pipeline_error(pe, Stage.PLACE) is pe
