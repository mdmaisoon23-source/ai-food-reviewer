"""Old-job file cleanup and output directory size capping (MASTER_PROMPT 5.6)."""
from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Optional

import database as db
from config import DATA_DIR, JOB_RETENTION_HOURS, OUTPUT_DIR, OUTPUT_MAX_MB, WORK_DIR


def purge_old_jobs(retention_hours: Optional[int] = None) -> int:
    """Purge output/work files for jobs older than retention_hours (default JOB_RETENTION_HOURS).

    Never purges files for jobs currently queued or running.
    Marks files_purged=1 in SQLite.
    Returns number of jobs purged.
    """
    hours = retention_hours if retention_hours is not None else JOB_RETENTION_HOURS
    cutoff = time.time() - (hours * 3600)
    purged_count = 0

    with db._conn() as c:
        rows = c.execute(
            "SELECT id FROM reviews "
            "WHERE created_at < ? AND status NOT IN ('queued', 'running') AND (files_purged IS NULL OR files_purged = 0)",
            (cutoff,),
        ).fetchall()

        data_resolved = DATA_DIR.resolve()
        for row in rows:
            rid = row["id"]
            job_out = (OUTPUT_DIR / rid).resolve()
            if data_resolved in job_out.parents or job_out == data_resolved:
                if job_out.exists() and job_out.is_dir():
                    shutil.rmtree(job_out, ignore_errors=True)

            job_work = (WORK_DIR / rid).resolve()
            if data_resolved in job_work.parents or job_work == data_resolved:
                if job_work.exists() and job_work.is_dir():
                    shutil.rmtree(job_work, ignore_errors=True)

            c.execute("UPDATE reviews SET files_purged=1, expired=1 WHERE id=?", (rid,))
            purged_count += 1

    enforce_size_cap()
    return purged_count


def enforce_size_cap(max_mb: Optional[int] = None) -> int:
    """Enforce soft size cap on OUTPUT_DIR by deleting oldest finished jobs beyond max_mb."""
    cap_mb = max_mb if max_mb is not None else OUTPUT_MAX_MB
    if cap_mb <= 0 or not OUTPUT_DIR.exists():
        return 0

    max_bytes = cap_mb * 1024 * 1024

    def get_dir_size(path: Path) -> int:
        total = 0
        try:
            for p in path.rglob("*"):
                if p.is_file():
                    total += p.stat().st_size
        except Exception:
            pass
        return total

    current_size = get_dir_size(OUTPUT_DIR)
    if current_size <= max_bytes:
        return 0

    with db._conn() as c:
        rows = c.execute(
            "SELECT id FROM reviews WHERE status='done' AND (files_purged IS NULL OR files_purged = 0) ORDER BY created_at ASC"
        ).fetchall()

    deleted = 0
    data_resolved = DATA_DIR.resolve()
    for row in rows:
        if current_size <= max_bytes:
            break
        rid = row["id"]
        job_out = (OUTPUT_DIR / rid).resolve()
        if data_resolved in job_out.parents or job_out == data_resolved:
            if job_out.exists() and job_out.is_dir():
                size = get_dir_size(job_out)
                shutil.rmtree(job_out, ignore_errors=True)
                current_size -= size
                deleted += 1
        with db._conn() as c:
            c.execute("UPDATE reviews SET files_purged=1, expired=1 WHERE id=?", (rid,))

    return deleted
