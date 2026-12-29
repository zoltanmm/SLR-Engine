from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, assert_never

from slr_bridge.adapters.fs import (
    atomic_write_text,
    format_utc_iso,
    optional_str_tuple,
    parse_iso_datetime,
    read_json_object,
    require_int,
    require_str,
    resolve_job_json_path,
    resolve_jobs_dir,
    validate_job_id,
)
from slr_bridge.domain import JobFailed, JobRunning, JobSucceeded

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from slr_bridge.domain import JobId, JobState, ProjectId


def serialize_job_state(job: JobState) -> dict[str, object]:
    """Serialize a JobState variant into the _mcp/jobs/<job_id>.json schema."""
    match job:
        case JobRunning():
            return {
                "job_id": str(job.job_id),
                "script": job.script,
                "status": "running",
                "started_at": format_utc_iso(job.started_at),
                "finished_at": None,
                "exit_code": None,
                "log_tail": list(job.log_tail),
                "result_summary": None,
                "error": None,
            }
        case JobSucceeded():
            return {
                "job_id": str(job.job_id),
                "script": job.script,
                "status": "succeeded",
                "started_at": format_utc_iso(job.started_at),
                "finished_at": format_utc_iso(job.finished_at),
                "exit_code": 0,
                "log_tail": list(job.log_tail),
                "result_summary": job.summary,
                "error": None,
            }
        case JobFailed():
            return {
                "job_id": str(job.job_id),
                "script": job.script,
                "status": "failed",
                "started_at": format_utc_iso(job.started_at),
                "finished_at": format_utc_iso(job.finished_at),
                "exit_code": job.exit_code,
                "log_tail": list(job.log_tail),
                "result_summary": None,
                "error": job.error,
            }
        case _:
            assert_never(job)


def parse_job_state(payload: Mapping[str, object], *, context: str) -> JobState:
    """Parse a validated _mcp/jobs/<job_id>.json object into a JobState union."""
    job_id = validate_job_id(require_str(payload, "job_id", context))
    script = require_str(payload, "script", context)
    status = require_str(payload, "status", context)
    started_at = parse_iso_datetime(payload.get("started_at"), f"{context}.started_at")
    log_tail = optional_str_tuple(payload, "log_tail", context)

    match status:
        case "running":
            return JobRunning(
                job_id=job_id,
                script=script,
                started_at=started_at,
                log_tail=log_tail,
            )
        case "succeeded":
            finished_at = parse_iso_datetime(
                payload.get("finished_at"),
                f"{context}.finished_at",
            )
            summary = require_str(payload, "result_summary", context)
            return JobSucceeded(
                job_id=job_id,
                script=script,
                started_at=started_at,
                finished_at=finished_at,
                summary=summary,
                log_tail=log_tail,
            )
        case "failed":
            finished_at = parse_iso_datetime(
                payload.get("finished_at"),
                f"{context}.finished_at",
            )
            exit_code = require_int(payload, "exit_code", context)
            error = require_str(payload, "error", context)
            return JobFailed(
                job_id=job_id,
                script=script,
                started_at=started_at,
                finished_at=finished_at,
                exit_code=exit_code,
                error=error,
                log_tail=log_tail,
            )
        case _:
            msg = f"{context}.status has unsupported value {status!r}"
            raise ValueError(msg)


@dataclass(frozen=True, slots=True)
class FilesystemJobStore:
    """Atomic JSON JobStore persisting records strictly under _mcp/jobs/."""

    projects_root: Path

    def read_job(self, project_id: ProjectId, job_id: JobId) -> JobState | None:
        """Read and parse a single job record, or return None if absent."""
        path = resolve_job_json_path(self.projects_root, project_id, job_id)
        if not path.is_file():
            return None
        payload = read_json_object(path)
        job = parse_job_state(payload, context=str(path))
        if job.job_id != job_id:
            msg = f"{path}: job_id mismatch ({job.job_id!r} != {job_id!r})"
            raise ValueError(msg)
        return job

    def list_jobs(self, project_id: ProjectId) -> tuple[JobState, ...]:
        """Read and parse all *.json records under projects/<project_id>/_mcp/jobs/."""
        jobs_dir = resolve_jobs_dir(self.projects_root, project_id)
        if not jobs_dir.is_dir():
            return ()
        jobs: list[JobState] = []
        for path in sorted(jobs_dir.glob("*.json"), key=lambda item: item.name):
            if path.name.startswith(".") or not path.is_file():
                continue
            payload = read_json_object(path)
            jobs.append(parse_job_state(payload, context=str(path)))
        return tuple(jobs)

    def write_job(self, project_id: ProjectId, job: JobState) -> None:
        """Atomically persist a job record under projects/<project_id>/_mcp/jobs/."""
        path = resolve_job_json_path(self.projects_root, project_id, job.job_id)
        content = json.dumps(serialize_job_state(job), indent=2, ensure_ascii=False) + "\n"
        atomic_write_text(path, content)


__all__: tuple[str, ...] = (
    "FilesystemJobStore",
    "parse_job_state",
    "serialize_job_state",
)
