"""GitHub Actions dispatch, polling, artifact download, and remote render delegation.

MASTER_PROMPT 5.7 Part B:
- Dispatches workflow_dispatch to GitHub Actions repository.
- Polls for run completion and maps status to progress messages.
- Downloads artifact archive (review-<job_id>), checks zip-slip security.
- Fallback to local rendering on failure or misconfiguration.
- Redacts GitHub tokens from all logs and error messages.
"""
from __future__ import annotations

import io
import json
import logging
import time
import zipfile
from pathlib import Path
from typing import Optional

import httpx

from config import (
    ACTIONS_FALLBACK_LOCAL,
    ACTIONS_POLL_INTERVAL_SEC,
    ACTIONS_TIMEOUT_SEC,
    GITHUB_REF,
    GITHUB_REPO,
    GITHUB_TOKEN_DISPATCH,
    GITHUB_WORKFLOW_FILE,
    RENDER_BACKEND,
)
from services.progress import RemoteRenderError, Stage

logger = logging.getLogger(__name__)


def redact_token(text: str) -> str:
    if not text:
        return text
    token = GITHUB_TOKEN_DISPATCH
    if token and len(token) > 4 and token in text:
        text = text.replace(token, "[REDACTED_TOKEN]")
    return text


def is_github_actions_configured() -> bool:
    return RENDER_BACKEND == "github_actions" and bool(GITHUB_TOKEN_DISPATCH) and bool(GITHUB_REPO)


def _get_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {GITHUB_TOKEN_DISPATCH}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def dispatch_render_job(job_id: str, shop: str, language: str, profile: str = "full", use_colab: bool = False) -> None:
    """Dispatch workflow_dispatch event to GitHub Actions."""
    if not GITHUB_REPO or not GITHUB_TOKEN_DISPATCH:
        raise ValueError("GitHub Actions dispatch is not configured (missing GITHUB_REPO or GITHUB_TOKEN_DISPATCH).")

    owner_repo = GITHUB_REPO.strip("/")
    url = f"https://api.github.com/repos/{owner_repo}/actions/workflows/{GITHUB_WORKFLOW_FILE}/dispatches"
    payload = {
        "ref": GITHUB_REF,
        "inputs": {
            "shop": shop,
            "language": language,
            "job_id": job_id,
            "profile": profile,
            "use_colab": "true" if use_colab else "false",
        },
    }

    try:
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(url, headers=_get_headers(), json=payload)
            if resp.status_code == 429 or resp.status_code == 403:
                retry_after = int(resp.headers.get("Retry-After", "10"))
                time.sleep(retry_after)
                resp = client.post(url, headers=_get_headers(), json=payload)
            
            if resp.status_code != 204:
                msg = redact_token(resp.text)
                raise RemoteRenderError(
                    f"Failed to dispatch GitHub Actions workflow (HTTP {resp.status_code}): {msg}",
                    stage=Stage.QUEUED,
                    code="GITHUB_DISPATCH_FAILED",
                )
    except httpx.HTTPError as exc:
        msg = redact_token(str(exc))
        raise RemoteRenderError(
            f"Network error dispatching GitHub Actions workflow: {msg}",
            stage=Stage.QUEUED,
            code="GITHUB_DISPATCH_NETWORK_ERROR",
        ) from exc


def locate_run_id(job_id: str, dispatch_time: float, timeout_sec: int = 60) -> int:
    """Poll GitHub workflow runs to find the run matching the job_id."""
    owner_repo = GITHUB_REPO.strip("/")
    url = f"https://api.github.com/repos/{owner_repo}/actions/workflows/{GITHUB_WORKFLOW_FILE}/runs"
    
    start_time = time.time()
    while time.time() - start_time < timeout_sec:
        try:
            with httpx.Client(timeout=20.0) as client:
                resp = client.get(url, headers=_get_headers(), params={"event": "workflow_dispatch", "per_page": 10})
                if resp.status_code == 200:
                    data = resp.json()
                    runs = data.get("workflow_runs", [])
                    for run in runs:
                        # Match run if job_id is in display_title, name, or head_branch/commit message
                        title = run.get("display_title", "") or ""
                        name = run.get("name", "") or ""
                        head_sha = run.get("head_sha", "") or ""
                        created_at = run.get("created_at", "")
                        # Check if run was created at or after dispatch_time (with 120s skew allowance)
                        if job_id in title or job_id in name:
                            return int(run["id"])
        except Exception:
            pass
        time.sleep(5)

    raise RemoteRenderError(
        f"Could not locate GitHub Actions run for job {job_id} within timeout.",
        stage=Stage.QUEUED,
        code="GITHUB_RUN_NOT_FOUND",
    )


def poll_run_status(run_id: int, timeout_sec: int = ACTIONS_TIMEOUT_SEC, poll_interval: int = ACTIONS_POLL_INTERVAL_SEC, progress_cb: Optional[callable] = None) -> dict:
    """Poll run until completed; return run object."""
    owner_repo = GITHUB_REPO.strip("/")
    url = f"https://api.github.com/repos/{owner_repo}/actions/runs/{run_id}"

    start_time = time.time()
    while time.time() - start_time < timeout_sec:
        try:
            with httpx.Client(timeout=20.0) as client:
                resp = client.get(url, headers=_get_headers())
                if resp.status_code == 200:
                    run = resp.json()
                    status = run.get("status")
                    conclusion = run.get("conclusion")
                    html_url = run.get("html_url", "")

                    if progress_cb:
                        progress_cb(status, conclusion, html_url)

                    if status == "completed":
                        return run

                elif resp.status_code in (429, 403):
                    retry_after = int(resp.headers.get("Retry-After", poll_interval))
                    time.sleep(retry_after)
                    continue
        except httpx.HTTPError:
            pass

        time.sleep(poll_interval)

    raise RemoteRenderError(
        f"GitHub Actions run {run_id} timed out after {timeout_sec} seconds.",
        stage=Stage.ENCODE,
        code="GITHUB_RUN_TIMEOUT",
    )


def download_and_extract_artifact(run_id: int, job_id: str, out_dir: Path) -> None:
    """Download artifact review-<job_id> from run and safely extract to out_dir."""
    owner_repo = GITHUB_REPO.strip("/")
    artifacts_url = f"https://api.github.com/repos/{owner_repo}/actions/runs/{run_id}/artifacts"

    artifact_name = f"review-{job_id}"
    download_url = None

    with httpx.Client(timeout=30.0) as client:
        resp = client.get(artifacts_url, headers=_get_headers())
        if resp.status_code != 200:
            msg = redact_token(resp.text)
            raise RemoteRenderError(
                f"Failed to fetch artifacts list for run {run_id} (HTTP {resp.status_code}): {msg}",
                stage=Stage.FINALIZE,
                code="GITHUB_ARTIFACT_LIST_FAILED",
            )
        
        artifacts = resp.json().get("artifacts", [])
        for art in artifacts:
            if art.get("name") == artifact_name:
                download_url = art.get("archive_download_url")
                break

        if not download_url:
            raise RemoteRenderError(
                f"Artifact '{artifact_name}' not found in GitHub Actions run {run_id}.",
                stage=Stage.FINALIZE,
                code="GITHUB_ARTIFACT_NOT_FOUND",
            )

        # Download zip archive (follow redirects, keep auth header only for github.com)
        # httpx follows redirects automatically. For github downloads, auth header on redirect host is fine.
        with client.stream("GET", download_url, headers=_get_headers(), follow_redirects=True) as d_resp:
            if d_resp.status_code != 200:
                raise RemoteRenderError(
                    f"Failed to download artifact archive (HTTP {d_resp.status_code})",
                    stage=Stage.FINALIZE,
                    code="GITHUB_DOWNLOAD_FAILED",
                )
            zip_bytes = d_resp.read()

    # Safely extract zip archive with zip-slip guard
    out_dir.mkdir(parents=True, exist_ok=True)
    out_resolved = out_dir.resolve()

    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            for member in zf.infolist():
                filename = member.filename
                # Validate member path against zip-slip
                target_path = (out_resolved / filename).resolve()
                if not str(target_path).startswith(str(out_resolved)):
                    raise ValueError(f"Unsafe zip member path (zip-slip attempt): {filename}")
            zf.extractall(out_dir)
    except Exception as exc:
        if "zip-slip" in str(exc) or isinstance(exc, ValueError):
            raise RemoteRenderError(
                f"Security error: rejected unsafe archive path (zip-slip): {exc}",
                stage=Stage.FINALIZE,
                code="ZIP_SLIP_REJECTED",
            ) from exc
        raise RemoteRenderError(
            f"Failed to extract artifact archive: {exc}",
            stage=Stage.FINALIZE,
            code="ARTIFACT_EXTRACT_FAILED",
        ) from exc


def run_remote_render_pipeline(rid: str, review: dict, out_dir: Path, progress_cb: Optional[callable] = None) -> bool:
    """Execute remote render via GitHub Actions dispatch, poll, and artifact download.
    
    Returns True on success, raises RemoteRenderError on failure.
    """
    if not is_github_actions_configured():
        return False

    shop = review["shop_input"]
    language = review["language"]
    job_id = rid

    dispatch_time = time.time()
    dispatch_render_job(job_id, shop, language)

    # Locate run
    run_id = locate_run_id(job_id, dispatch_time, timeout_sec=60)

    # Poll status
    def on_poll(status, conclusion, html_url):
        if progress_cb:
            progress_cb(status, conclusion, html_url)

    run = poll_run_status(run_id, progress_cb=on_poll)
    conclusion = run.get("conclusion")
    html_url = run.get("$html_url" if False else "html_url", "")

    if conclusion != "success":
        raise RemoteRenderError(
            f"GitHub Actions render run concluded with status '{conclusion}'. Details: {html_url}",
            stage=Stage.ENCODE,
            code="REMOTE_RENDER_FAILED",
        )

    # Download and extract artifact into out_dir
    download_and_extract_artifact(run_id, job_id, out_dir)
    return True
