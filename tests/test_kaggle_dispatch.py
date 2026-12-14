"""Tests for the Kaggle free-GPU dispatcher.

No network and no Kaggle CLI: the subprocess boundary is mocked. Covers the happy path plus every
failure branch in the design (missing credentials, push rejected, kernel error, timeout, missing
clips, download failure), because each of them has to fall back to the cartoon avatar instead of
failing the render.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import config as cfg
from services import kaggle_dispatch, presenter
from services.tts_service import CaptionChunk, SceneAudio


@pytest.fixture
def kaggle_creds(monkeypatch):
    monkeypatch.setattr(cfg, "KAGGLE_USERNAME", "maisoon")
    monkeypatch.setattr(cfg, "KAGGLE_KEY", "secret-key")
    monkeypatch.setattr(cfg, "KAGGLE_ENGINE_DATASET", "maisoon/sadtalker-engine")
    return ("maisoon", "secret-key")


@pytest.fixture
def job_inputs(tmp_path):
    portrait = tmp_path / "presenter.png"
    portrait.write_bytes(b"\x89PNG\r\n\x1a\nfake")
    audio = tmp_path / "scene.mp3"
    audio.write_bytes(b"ID3fakeaudio")
    return portrait, [("intro", audio)]


def _engine_tree(root):
    """An engine directory that passes preflight: code, the 256 model, the mapping net."""
    (root / "src" / "utils").mkdir(parents=True, exist_ok=True)
    (root / "checkpoints").mkdir(parents=True, exist_ok=True)
    (root / "inference.py").write_text("# stub")
    (root / "src" / "utils" / "init_path.py").write_text("# stub")
    for name in ("SadTalker_V0.0.2_256.safetensors", "mapping_00109-model.pth.tar"):
        (root / "checkpoints" / name).write_bytes(b"x")
    return root


def _completed(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args=["kaggle"], returncode=returncode, stdout=stdout, stderr=stderr)


# --------------------------------------------------------------------------- configuration
@pytest.mark.unit
def test_not_configured_without_credentials(monkeypatch):
    monkeypatch.setattr(cfg, "KAGGLE_USERNAME", "")
    monkeypatch.setattr(cfg, "KAGGLE_KEY", "")
    assert kaggle_dispatch.is_configured() is False
    assert "not configured" in kaggle_dispatch.describe()


@pytest.mark.unit
def test_kernel_slug_is_kaggle_safe():
    assert kaggle_dispatch.kernel_slug("Job 42/ABC_def") == "presenter-job-42-abc-def"
    assert kaggle_dispatch.kernel_slug("") == "presenter-job"


# --------------------------------------------------------------------------- job building
@pytest.mark.unit
def test_build_job_writes_kernel_and_metadata(kaggle_creds, job_inputs, tmp_path):
    portrait, scenes = job_inputs
    job_dir = kaggle_dispatch.build_job(portrait, scenes, tmp_path / "job", job_id="abc123")

    meta = json.loads((job_dir / "kernel-metadata.json").read_text())
    assert meta["id"] == "maisoon/presenter-abc123"
    assert meta["code_file"] == "kernel.py"
    assert meta["enable_gpu"] == "true"
    assert meta["enable_internet"] == "true"
    assert meta["is_private"] == "true"
    assert meta["dataset_sources"] == ["maisoon/sadtalker-engine"]

    source = (job_dir / "kernel.py").read_text()
    assert "inference.py" in source
    assert "--still" in source
    assert "clip_" in source


@pytest.mark.unit
def test_build_job_embeds_the_audio_and_portrait(kaggle_creds, job_inputs, tmp_path):
    import base64
    import json
    import re

    portrait, scenes = job_inputs
    job_dir = kaggle_dispatch.build_job(portrait, scenes, tmp_path / "job", job_id="abc")
    source = (job_dir / "kernel.py").read_text()
    blob = re.search(r"base64\.b64decode\('([^']+)'\)", source).group(1)
    payload = json.loads(base64.b64decode(blob).decode())
    assert base64.b64decode(payload["portrait"]) == portrait.read_bytes()
    assert base64.b64decode(payload["scenes"]["intro"]) == scenes[0][1].read_bytes()


# --------------------------------------------------------------------------- status parsing
@pytest.mark.unit
@pytest.mark.parametrize("raw,expected", [
    ('maisoon/presenter-abc has status "complete"', "complete"),
    ('maisoon/presenter-abc has status "running"', "running"),
    ('maisoon/presenter-abc has status "error"', "error"),
    ('KernelWorkerStatus.CANCEL_ACKNOWLEDGED', "unknown"),
])
def test_status_parsing(kaggle_creds, monkeypatch, raw, expected):
    monkeypatch.setattr(kaggle_dispatch, "_kaggle", lambda args, timeout=300: _completed(stdout=raw))
    assert kaggle_dispatch.status("presenter-abc") == expected


# --------------------------------------------------------------------------- happy path
@pytest.mark.unit
def test_render_happy_path_returns_clips(kaggle_creds, job_inputs, tmp_path, monkeypatch):
    portrait, scenes = job_inputs
    calls: list[list[str]] = []

    def fake_kaggle(args, timeout=300):
        calls.append(args)
        if args[:2] == ["kernels", "push"]:
            return _completed(stdout="Kernel version pushed")
        if args[:2] == ["kernels", "status"]:
            return _completed(stdout='maisoon/presenter-job has status "complete"')
        if args[:2] == ["kernels", "output"]:
            out_dir = Path(args[args.index("-p") + 1])
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "clip_intro.mp4").write_bytes(b"x" * 5000)
            return _completed(stdout="downloaded")
        raise AssertionError(args)

    monkeypatch.setattr(kaggle_dispatch, "_kaggle", fake_kaggle)
    clips = kaggle_dispatch.render(portrait, scenes, tmp_path / "work", job_id="job-1",
                                   timeout=30, poll_interval=0)

    assert clips is not None
    assert set(clips) == {"intro"}
    assert clips["intro"].stat().st_size >= 1000
    assert [c[:2] for c in calls] == [["kernels", "push"], ["kernels", "status"], ["kernels", "output"]]


@pytest.mark.unit
def test_render_polls_until_complete(kaggle_creds, job_inputs, tmp_path, monkeypatch):
    portrait, scenes = job_inputs
    states = iter(["queued", "running", "complete"])

    def fake_kaggle(args, timeout=300):
        if args[:2] == ["kernels", "push"]:
            return _completed()
        if args[:2] == ["kernels", "status"]:
            return _completed(stdout=f'maisoon/presenter-job has status "{next(states)}"')
        out_dir = Path(args[args.index("-p") + 1])
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "clip_intro.mp4").write_bytes(b"x" * 5000)
        return _completed()

    monkeypatch.setattr(kaggle_dispatch, "_kaggle", fake_kaggle)
    seen: list[str] = []
    clips = kaggle_dispatch.render(portrait, scenes, tmp_path / "work", job_id="job-2",
                                   timeout=30, poll_interval=0,
                                   progress=lambda p, s: seen.append(s))
    assert clips is not None
    assert any("queued" in s for s in seen)
    assert any("running" in s for s in seen)


# --------------------------------------------------------------------------- failure branches
@pytest.mark.unit
def test_render_returns_none_without_credentials(job_inputs, tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "KAGGLE_USERNAME", "")
    monkeypatch.setattr(cfg, "KAGGLE_KEY", "")
    portrait, scenes = job_inputs
    assert kaggle_dispatch.render(portrait, scenes, tmp_path) is None


@pytest.mark.unit
def test_render_falls_back_when_push_fails(kaggle_creds, job_inputs, tmp_path, monkeypatch):
    portrait, scenes = job_inputs
    monkeypatch.setattr(kaggle_dispatch, "_kaggle",
                        lambda args, timeout=300: _completed(returncode=1, stderr="403 Forbidden"))
    assert kaggle_dispatch.render(portrait, scenes, tmp_path / "work", job_id="j", timeout=5) is None


@pytest.mark.unit
def test_render_falls_back_when_kernel_errors(kaggle_creds, job_inputs, tmp_path, monkeypatch):
    portrait, scenes = job_inputs

    def fake_kaggle(args, timeout=300):
        if args[:2] == ["kernels", "status"]:
            return _completed(stdout='maisoon/presenter-job has status "error"')
        return _completed()

    monkeypatch.setattr(kaggle_dispatch, "_kaggle", fake_kaggle)
    assert kaggle_dispatch.render(portrait, scenes, tmp_path / "work", job_id="j",
                                  timeout=30, poll_interval=0) is None


@pytest.mark.unit
def test_render_falls_back_on_timeout(kaggle_creds, job_inputs, tmp_path, monkeypatch):
    portrait, scenes = job_inputs
    monkeypatch.setattr(kaggle_dispatch, "_kaggle",
                        lambda args, timeout=300: _completed(stdout='maisoon/x has status "running"'))
    assert kaggle_dispatch.render(portrait, scenes, tmp_path / "work", job_id="j",
                                  timeout=0.2, poll_interval=0) is None


@pytest.mark.unit
def test_render_falls_back_when_clips_are_missing(kaggle_creds, job_inputs, tmp_path, monkeypatch):
    portrait, scenes = job_inputs

    def fake_kaggle(args, timeout=300):
        if args[:2] == ["kernels", "status"]:
            return _completed(stdout='maisoon/x has status "complete"')
        if args[:2] == ["kernels", "output"]:
            out_dir = Path(args[args.index("-p") + 1])
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "unrelated.txt").write_text("nothing here")
            return _completed()
        return _completed()

    monkeypatch.setattr(kaggle_dispatch, "_kaggle", fake_kaggle)
    assert kaggle_dispatch.render(portrait, scenes, tmp_path / "work", job_id="j",
                                  timeout=30, poll_interval=0) is None


@pytest.mark.unit
def test_render_falls_back_when_output_download_fails(kaggle_creds, job_inputs, tmp_path, monkeypatch):
    portrait, scenes = job_inputs

    def fake_kaggle(args, timeout=300):
        if args[:2] == ["kernels", "status"]:
            return _completed(stdout='maisoon/x has status "complete"')
        if args[:2] == ["kernels", "output"]:
            return _completed(returncode=1, stderr="404")
        return _completed()

    monkeypatch.setattr(kaggle_dispatch, "_kaggle", fake_kaggle)
    assert kaggle_dispatch.render(portrait, scenes, tmp_path / "work", job_id="j",
                                  timeout=30, poll_interval=0) is None


@pytest.mark.unit
def test_empty_clip_is_treated_as_failure(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "clip_intro.mp4").write_bytes(b"tiny")
    assert kaggle_dispatch.collect_clips(out, ["intro"]) is None


# --------------------------------------------------------------------------- presenter wiring
@pytest.mark.unit
def test_presenter_selects_the_kaggle_engine(monkeypatch, kaggle_creds, tmp_path):
    portrait = tmp_path / "presenter.png"
    portrait.write_bytes(b"\x89PNG")
    monkeypatch.setattr(cfg, "PRESENTER_ENGINE", "kaggle")
    monkeypatch.setattr(cfg, "PRESENTER_SCENES", "intro,verdict")
    monkeypatch.setattr(presenter, "portrait_path", lambda: portrait)

    plan = presenter.plan()
    assert plan.engine == "kaggle"
    assert plan.enabled is True


@pytest.mark.unit
def test_presenter_disables_kaggle_without_credentials(monkeypatch, tmp_path):
    portrait = tmp_path / "presenter.png"
    portrait.write_bytes(b"\x89PNG")
    monkeypatch.setattr(cfg, "PRESENTER_ENGINE", "kaggle")
    monkeypatch.setattr(cfg, "KAGGLE_USERNAME", "")
    monkeypatch.setattr(cfg, "KAGGLE_KEY", "")
    monkeypatch.setattr(presenter, "portrait_path", lambda: portrait)

    plan = presenter.plan()
    assert plan.engine == "avatar"
    assert "Kaggle" in plan.reason


@pytest.mark.unit
def test_presenter_batches_all_scenes_into_one_kernel(monkeypatch, kaggle_creds, tmp_path):
    portrait = tmp_path / "presenter.png"
    portrait.write_bytes(b"\x89PNG")
    monkeypatch.setattr(cfg, "PRESENTER_ENGINE", "kaggle")
    monkeypatch.setattr(cfg, "PRESENTER_SCENES", "intro,verdict")
    monkeypatch.setattr(presenter, "portrait_path", lambda: portrait)

    captured: dict = {}

    def fake_render(portrait_arg, scenes_arg, work_dir, job_id="", progress=None, **kwargs):
        captured["scenes"] = [sid for sid, _ in scenes_arg]
        return {sid: tmp_path / f"{sid}.mp4" for sid, _ in scenes_arg}

    monkeypatch.setattr(kaggle_dispatch, "render", fake_render)

    audio_a = tmp_path / "a.mp3"
    audio_a.write_bytes(b"x")
    audio_b = tmp_path / "b.mp3"
    audio_b.write_bytes(b"x")
    clips = presenter.render_presenter_clips("arun", [
        SceneAudio("intro", audio_a, 1.0, [CaptionChunk(0, 1.0, "a")]),
        SceneAudio("tasting", audio_b, 1.0, [CaptionChunk(0, 1.0, "b")]),
        SceneAudio("verdict", audio_b, 1.0, [CaptionChunk(0, 1.0, "c")]),
    ], tmp_path / "work")

    assert clips is not None
    assert captured["scenes"] == ["intro", "verdict"]


# --------------------------------------------------------------------------- quota guard
@pytest.mark.unit
def test_timeouts_trip_the_guard_and_track_quota(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "PRESENTER_WORK_DIR", tmp_path / "presenter")
    monkeypatch.setattr(cfg, "KAGGLE_MAX_CONSECUTIVE_TIMEOUTS", 2)

    assert kaggle_dispatch.quota_guard() is None
    kaggle_dispatch.record_outcome("timeout", 1500, "kernel did not finish")
    assert kaggle_dispatch.quota_guard() is None
    state = kaggle_dispatch.record_outcome("timeout", 1500, "kernel did not finish")

    assert state["consecutive_timeouts"] == 2
    assert state["quota_hours_burned"] == pytest.approx(0.834, abs=0.002)
    blocked = kaggle_dispatch.quota_guard()
    assert blocked and "KAGGLE_RESET" in blocked


@pytest.mark.unit
def test_success_resets_the_timeout_streak(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "PRESENTER_WORK_DIR", tmp_path / "presenter")
    monkeypatch.setattr(cfg, "KAGGLE_MAX_CONSECUTIVE_TIMEOUTS", 2)
    kaggle_dispatch.record_outcome("timeout", 60)
    kaggle_dispatch.record_outcome("complete", 30)
    assert kaggle_dispatch.quota_guard() is None


@pytest.mark.unit
def test_render_refuses_to_push_when_the_guard_is_tripped(kaggle_creds, job_inputs, tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "PRESENTER_WORK_DIR", tmp_path / "presenter")
    monkeypatch.setattr(cfg, "KAGGLE_MAX_CONSECUTIVE_TIMEOUTS", 2)
    monkeypatch.setattr(cfg, "KAGGLE_RESET", "")
    kaggle_dispatch.record_outcome("timeout", 600)
    kaggle_dispatch.record_outcome("timeout", 600)

    pushed: list = []
    monkeypatch.setattr(kaggle_dispatch, "_kaggle", lambda args, timeout=300: pushed.append(args))

    portrait, scenes = job_inputs
    assert kaggle_dispatch.render(portrait, scenes, tmp_path / "work", job_id="j") is None
    assert pushed == []


@pytest.mark.unit
def test_kaggle_reset_clears_the_guard(kaggle_creds, job_inputs, tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "PRESENTER_WORK_DIR", tmp_path / "presenter")
    monkeypatch.setattr(cfg, "KAGGLE_MAX_CONSECUTIVE_TIMEOUTS", 1)
    kaggle_dispatch.record_outcome("timeout", 60)
    assert kaggle_dispatch.quota_guard() is not None

    monkeypatch.setattr(cfg, "KAGGLE_RESET", "1")
    monkeypatch.setattr(kaggle_dispatch, "_kaggle",
                        lambda args, timeout=300: _completed(stdout='maisoon/x has status "error"'))
    portrait, scenes = job_inputs
    kaggle_dispatch.render(portrait, scenes, tmp_path / "work", job_id="j", timeout=1, poll_interval=0)
    assert kaggle_dispatch._load_state().get("consecutive_timeouts") == 0


# --------------------------------------------------------------------------- engine dataset
@pytest.mark.unit
def test_create_engine_dataset_creates_when_missing(kaggle_creds, tmp_path, monkeypatch):
    engine = tmp_path / "SadTalker"
    engine.mkdir()
    calls: list[list[str]] = []

    def fake_kaggle(args, timeout=300):
        calls.append(args)
        if args[:2] == ["datasets", "status"]:
            return _completed(returncode=1, stderr="404 Not found")
        return _completed(stdout="created")

    _engine_tree(engine)

    monkeypatch.setattr(kaggle_dispatch, "_kaggle", fake_kaggle)
    dataset_id = kaggle_dispatch.create_engine_dataset(engine)

    assert dataset_id == "maisoon/sadtalker-engine"
    assert ["datasets", "create", "-p", str(engine)] in calls
    meta = json.loads((engine / "dataset-metadata.json").read_text())
    assert meta["id"] == "maisoon/sadtalker-engine"
    assert meta["licenses"][0]["name"] == "other"
    assert (engine / "NOTICE.md").exists()


@pytest.mark.unit
def test_create_engine_dataset_versions_when_present(kaggle_creds, tmp_path, monkeypatch):
    engine = tmp_path / "SadTalker"
    _engine_tree(engine)
    calls: list[list[str]] = []

    def fake_kaggle(args, timeout=300):
        calls.append(args)
        if args[:2] == ["datasets", "status"]:
            return _completed(returncode=0, stdout="ready")
        return _completed(stdout="versioned")

    monkeypatch.setattr(kaggle_dispatch, "_kaggle", fake_kaggle)
    kaggle_dispatch.create_engine_dataset(engine, version_message="refresh")
    assert any(c[:2] == ["datasets", "version"] for c in calls)
    assert not any(c[:2] == ["datasets", "create"] for c in calls)


@pytest.mark.unit
def test_create_engine_dataset_surfaces_cli_errors(kaggle_creds, tmp_path, monkeypatch):
    engine = tmp_path / "SadTalker"
    _engine_tree(engine)
    monkeypatch.setattr(kaggle_dispatch, "_kaggle",
                        lambda args, timeout=300: _completed(returncode=1, stderr="401 Unauthorized"))
    with pytest.raises(RuntimeError, match="kaggle datasets"):
        kaggle_dispatch.create_engine_dataset(engine)


# --------------------------------------------------------------------------- licence and privacy
@pytest.mark.unit
def test_kernel_metadata_is_explicitly_private(kaggle_creds, job_inputs, tmp_path):
    """The kernel embeds the portrait and the scene audio, so it must never be public."""
    portrait, scenes = job_inputs
    job_dir = kaggle_dispatch.build_job(portrait, scenes, tmp_path / "job", job_id="abc")
    meta = json.loads((job_dir / "kernel-metadata.json").read_text())
    assert meta["is_private"] == "true"


@pytest.mark.unit
def test_dataset_is_not_stamped_with_a_permissive_licence(kaggle_creds, tmp_path):
    meta = kaggle_dispatch.dataset_metadata("maisoon", "sadtalker-engine")
    assert meta["licenses"][0]["name"] == "other"
    assert "Apache-2.0" in meta["licenses"][0]["details"]


@pytest.mark.unit
def test_engine_dataset_is_private(kaggle_creds, tmp_path):
    """The engine dataset is only the SadTalker files, but it is still stated private, not defaulted."""
    meta = kaggle_dispatch.dataset_metadata("maisoon", "sadtalker-engine")
    assert meta["isPrivate"] is True


@pytest.mark.unit
def test_preflight_flags_missing_engine_files(kaggle_creds, tmp_path):
    engine = tmp_path / "SadTalker"
    engine.mkdir()
    check = kaggle_dispatch.preflight_engine_dir(engine)
    assert check["ok"] is False
    assert "inference.py" in check["missing"]


@pytest.mark.unit
def test_preflight_flags_third_party_weights(kaggle_creds, tmp_path):
    engine = tmp_path / "SadTalker"
    _engine_tree(engine)
    assert kaggle_dispatch.preflight_engine_dir(engine)["ok"] is True

    (engine / "checkpoints" / "BFM").mkdir()
    check = kaggle_dispatch.preflight_engine_dir(engine)
    assert check["ok"] is False
    assert any("Basel Face Model" in r for r in check["unclear"])


@pytest.mark.unit
def test_create_engine_dataset_refuses_unclear_weights(kaggle_creds, tmp_path, monkeypatch):
    engine = tmp_path / "SadTalker"
    _engine_tree(engine)
    (engine / "gfpgan" / "weights").mkdir(parents=True)

    called: list = []
    monkeypatch.setattr(kaggle_dispatch, "_kaggle", lambda args, timeout=300: called.append(args))
    with pytest.raises(RuntimeError, match="third-party weights"):
        kaggle_dispatch.create_engine_dataset(engine)
    assert called == []


@pytest.mark.unit
def test_notice_names_the_third_party_components(kaggle_creds, tmp_path):
    engine = tmp_path / "SadTalker"
    engine.mkdir()
    path = kaggle_dispatch.write_notice(engine)
    text = path.read_text()
    assert "Apache-2.0" in text
    assert "Basel Face Model" in text
    assert "Nothing of the app owner" in text
