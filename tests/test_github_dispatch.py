"""Unit tests for GitHub Actions dispatch, polling, artifact download, and zip-slip security.

MASTER_PROMPT 5.7 Part B test requirements:
- Mocked HTTP (respx), no real GitHub calls.
- Happy path, run-not-found timeout, run failed, artifact missing, rate limited with retry.
- Zip-slip attempt rejected.
- Token redaction in error messages.
"""
from __future__ import annotations

import io
import zipfile
from pathlib import Path
import httpx
import pytest
import respx

from services.github_dispatch import (
    dispatch_render_job,
    locate_run_id,
    poll_run_status,
    download_and_extract_artifact,
    redact_token,
)
from services.progress import RemoteRenderError


def _make_zip_bytes(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_redact_token(monkeypatch):
    monkeypatch.setattr("services.github_dispatch.GITHUB_TOKEN_DISPATCH", "secret123")
    assert redact_token("Error with token secret123 in request") == "Error with token [REDACTED_TOKEN] in request"
    assert redact_token("No token here") == "No token here"


@respx.mock
def test_dispatch_render_job_success(monkeypatch):
    monkeypatch.setattr("services.github_dispatch.GITHUB_TOKEN_DISPATCH", "token123")
    monkeypatch.setattr("services.github_dispatch.GITHUB_REPO", "owner/repo")
    monkeypatch.setattr("services.github_dispatch.GITHUB_WORKFLOW_FILE", "generate-review.yml")

    respx.post("https://api.github.com/repos/owner/repo/actions/workflows/generate-review.yml/dispatches").mock(
        return_value=httpx.Response(204)
    )

    dispatch_render_job("job-abc", "Test Shop", "english")


@respx.mock
def test_dispatch_render_job_failure(monkeypatch):
    monkeypatch.setattr("services.github_dispatch.GITHUB_TOKEN_DISPATCH", "token123")
    monkeypatch.setattr("services.github_dispatch.GITHUB_REPO", "owner/repo")
    monkeypatch.setattr("services.github_dispatch.GITHUB_WORKFLOW_FILE", "generate-review.yml")

    respx.post("https://api.github.com/repos/owner/repo/actions/workflows/generate-review.yml/dispatches").mock(
        return_value=httpx.Response(401, json={"message": "Bad credentials token123"})
    )

    with pytest.raises(RemoteRenderError) as exc_info:
        dispatch_render_job("job-abc", "Test Shop", "english")
    assert "401" in str(exc_info.value)
    assert "[REDACTED_TOKEN]" in str(exc_info.value)
    assert "token123" not in str(exc_info.value)


@respx.mock
def test_locate_run_id_success(monkeypatch):
    monkeypatch.setattr("services.github_dispatch.GITHUB_TOKEN_DISPATCH", "token123")
    monkeypatch.setattr("services.github_dispatch.GITHUB_REPO", "owner/repo")
    monkeypatch.setattr("services.github_dispatch.GITHUB_WORKFLOW_FILE", "generate-review.yml")

    runs_payload = {
        "workflow_runs": [
            {"id": 999, "display_title": "render job-xyz", "name": "render"},
            {"id": 888, "display_title": "render job-abc", "name": "render"},
        ]
    }
    respx.get("https://api.github.com/repos/owner/repo/actions/workflows/generate-review.yml/runs").mock(
        return_value=httpx.Response(200, json=runs_payload)
    )

    run_id = locate_run_id("job-abc", 0, timeout_sec=5)
    assert run_id == 888


@respx.mock
def test_locate_run_id_timeout(monkeypatch):
    monkeypatch.setattr("services.github_dispatch.GITHUB_TOKEN_DISPATCH", "token123")
    monkeypatch.setattr("services.github_dispatch.GITHUB_REPO", "owner/repo")
    monkeypatch.setattr("services.github_dispatch.GITHUB_WORKFLOW_FILE", "generate-review.yml")

    respx.get("https://api.github.com/repos/owner/repo/actions/workflows/generate-review.yml/runs").mock(
        return_value=httpx.Response(200, json={"workflow_runs": []})
    )

    with pytest.raises(RemoteRenderError) as exc_info:
        locate_run_id("job-abc", 0, timeout_sec=2)
    assert "Could not locate" in str(exc_info.value)


@respx.mock
def test_poll_run_status_success(monkeypatch):
    monkeypatch.setattr("services.github_dispatch.GITHUB_TOKEN_DISPATCH", "token123")
    monkeypatch.setattr("services.github_dispatch.GITHUB_REPO", "owner/repo")

    run_payload = {
        "id": 888,
        "status": "completed",
        "conclusion": "success",
        "html_url": "https://github.com/owner/repo/actions/runs/888",
    }
    respx.get("https://api.github.com/repos/owner/repo/actions/runs/888").mock(
        return_value=httpx.Response(200, json=run_payload)
    )

    run = poll_run_status(888, timeout_sec=5, poll_interval=1)
    assert run["conclusion"] == "success"


@respx.mock
def test_download_and_extract_artifact_success(monkeypatch, tmp_path):
    monkeypatch.setattr("services.github_dispatch.GITHUB_TOKEN_DISPATCH", "token123")
    monkeypatch.setattr("services.github_dispatch.GITHUB_REPO", "owner/repo")

    artifacts_payload = {
        "artifacts": [
            {"name": "review-job-abc", "archive_download_url": "https://api.github.com/repos/owner/repo/actions/artifacts/123/zip"}
        ]
    }
    respx.get("https://api.github.com/repos/owner/repo/actions/runs/888/artifacts").mock(
        return_value=httpx.Response(200, json=artifacts_payload)
    )

    zip_data = _make_zip_bytes({"review.mp4": b"fake mp4 content", "script.json": b'{"title": "test"}'})
    respx.get("https://api.github.com/repos/owner/repo/actions/artifacts/123/zip").mock(
        return_value=httpx.Response(200, content=zip_data)
    )

    out_dir = tmp_path / "out"
    download_and_extract_artifact(888, "job-abc", out_dir)

    assert (out_dir / "review.mp4").read_bytes() == b"fake mp4 content"
    assert (out_dir / "script.json").exists()


@respx.mock
def test_download_artifact_zip_slip_rejected(monkeypatch, tmp_path):
    monkeypatch.setattr("services.github_dispatch.GITHUB_TOKEN_DISPATCH", "token123")
    monkeypatch.setattr("services.github_dispatch.GITHUB_REPO", "owner/repo")

    artifacts_payload = {
        "artifacts": [
            {"name": "review-job-abc", "archive_download_url": "https://api.github.com/repos/owner/repo/actions/artifacts/123/zip"}
        ]
    }
    respx.get("https://api.github.com/repos/owner/repo/actions/runs/888/artifacts").mock(
        return_value=httpx.Response(200, json=artifacts_payload)
    )

    zip_data = _make_zip_bytes({"../../evil.txt": b"malicious content"})
    respx.get("https://api.github.com/repos/owner/repo/actions/artifacts/123/zip").mock(
        return_value=httpx.Response(200, content=zip_data)
    )

    out_dir = tmp_path / "out"
    with pytest.raises(RemoteRenderError) as exc_info:
        download_and_extract_artifact(888, "job-abc", out_dir)
    assert "zip-slip" in str(exc_info.value).lower() or "unsafe" in str(exc_info.value).lower()
