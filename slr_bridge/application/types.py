from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from datetime import datetime

    from slr_bridge.domain.types import (
        DerivedProjectStatus,
        JobFailed,
        JobRunning,
        JobSucceeded,
        ProjectId,
        SyncConflict,
        SyncFailed,
        SyncOutcome,
    )
    from slr_bridge.ports.interfaces import CommandSpec

_JOB_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")

SyncErrorDetail = SyncConflict | SyncFailed


@dataclass(frozen=True, slots=True)
class ProjectStatusOk:
    """Derived status resolved successfully for a project."""

    status: DerivedProjectStatus
    kind: Literal["ok"] = "ok"


@dataclass(frozen=True, slots=True)
class ProjectNotFound:
    """No SLR-Engine project exists for the requested identifier."""

    project_id: ProjectId
    kind: Literal["not_found"] = "not_found"


@dataclass(frozen=True, slots=True)
class ProjectStatusSyncError:
    """Project status could not be read because storage sync failed."""

    project_id: ProjectId
    sync: SyncErrorDetail
    kind: Literal["sync_error"] = "sync_error"


ProjectStatusOutcome = ProjectStatusOk | ProjectNotFound | ProjectStatusSyncError


@dataclass(frozen=True, slots=True)
class WorkspaceStatus:
    """Point-in-time status summary across all projects known to storage."""

    projects: tuple[ProjectStatusOutcome, ...]
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class JobExecutionConfig:
    """Timing and log-retention configuration for async-capable job runs."""

    wait_window_seconds: float = 18.0
    log_tail_lines: int = 15

    def __post_init__(self) -> None:
        if self.wait_window_seconds <= 0:
            msg = (
                "JobExecutionConfig.wait_window_seconds must be positive, "
                f"got {self.wait_window_seconds}"
            )
            raise ValueError(msg)
        if self.log_tail_lines < 1:
            msg = (
                "JobExecutionConfig.log_tail_lines must be at least 1, "
                f"got {self.log_tail_lines}"
            )
            raise ValueError(msg)


@dataclass(frozen=True, slots=True)
class JobRequest:
    """Input specification for launching an async-capable SLR-Engine script."""

    project_id: ProjectId
    job_name: str
    script: str
    command: CommandSpec

    def __post_init__(self) -> None:
        if not _JOB_NAME_RE.match(self.job_name):
            msg = (
                "JobRequest.job_name must match ^[A-Za-z0-9][A-Za-z0-9_-]*$, "
                f"got {self.job_name!r}"
            )
            raise ValueError(msg)
        if not self.script.strip():
            msg = "JobRequest.script must be a non-empty string"
            raise ValueError(msg)


@dataclass(frozen=True, slots=True)
class JobLaunchCompleted:
    """Fast-path outcome: job finished within the inline wait window."""

    job: JobSucceeded | JobFailed
    sync: SyncOutcome
    kind: Literal["completed"] = "completed"


@dataclass(frozen=True, slots=True)
class JobLaunchRunning:
    """Async-path outcome: job exceeded the inline wait window and continues in background."""

    job: JobRunning
    hint: str
    kind: Literal["running"] = "running"


@dataclass(frozen=True, slots=True)
class JobLaunchAlreadyRunning:
    """Launch refused because another background job is already active for the project."""

    active_job: JobRunning
    kind: Literal["already_running"] = "already_running"


@dataclass(frozen=True, slots=True)
class JobLaunchSyncError:
    """Launch aborted because pulling latest project state failed."""

    project_id: ProjectId
    sync: SyncErrorDetail
    kind: Literal["sync_error"] = "sync_error"


JobLaunchOutcome = (
    JobLaunchCompleted | JobLaunchRunning | JobLaunchAlreadyRunning | JobLaunchSyncError
)


@dataclass(frozen=True, slots=True)
class SyncCommandRequest:
    """Input specification for running a fast synchronous SLR-Engine command."""

    project_id: ProjectId
    command: CommandSpec
    timeout_seconds: float = 30.0
    mutates: bool = True
    require_idle: bool = True

    def __post_init__(self) -> None:
        if self.timeout_seconds <= 0:
            msg = (
                "SyncCommandRequest.timeout_seconds must be positive, "
                f"got {self.timeout_seconds}"
            )
            raise ValueError(msg)


@dataclass(frozen=True, slots=True)
class SyncCommandCompleted:
    """Outcome when a synchronous command exits before its timeout."""

    exit_code: int
    stdout: str
    stderr: str
    sync: SyncOutcome | None = None
    kind: Literal["completed"] = "completed"


@dataclass(frozen=True, slots=True)
class SyncCommandTimedOut:
    """Outcome when a synchronous command exceeds its timeout."""

    elapsed_seconds: float
    stdout_tail: tuple[str, ...] = ()
    stderr_tail: tuple[str, ...] = ()
    kind: Literal["timed_out"] = "timed_out"


@dataclass(frozen=True, slots=True)
class SyncCommandBlockedByJob:
    """Command refused because an active background job owns the project."""

    active_job: JobRunning
    kind: Literal["blocked_by_job"] = "blocked_by_job"


@dataclass(frozen=True, slots=True)
class SyncCommandSyncError:
    """Command aborted because pulling latest project state failed."""

    project_id: ProjectId
    sync: SyncErrorDetail
    kind: Literal["sync_error"] = "sync_error"


SyncCommandOutcome = (
    SyncCommandCompleted
    | SyncCommandTimedOut
    | SyncCommandBlockedByJob
    | SyncCommandSyncError
)


__all__: tuple[str, ...] = (
    "JobExecutionConfig",
    "JobLaunchAlreadyRunning",
    "JobLaunchCompleted",
    "JobLaunchOutcome",
    "JobLaunchRunning",
    "JobLaunchSyncError",
    "JobRequest",
    "ProjectNotFound",
    "ProjectStatusOk",
    "ProjectStatusOutcome",
    "ProjectStatusSyncError",
    "SyncCommandBlockedByJob",
    "SyncCommandCompleted",
    "SyncCommandOutcome",
    "SyncCommandRequest",
    "SyncCommandSyncError",
    "SyncCommandTimedOut",
    "SyncErrorDetail",
    "WorkspaceStatus",
)
