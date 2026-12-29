from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime
    from pathlib import Path

    from slr_bridge.domain.types import (
        JobId,
        JobState,
        ProjectId,
        ProjectSnapshot,
        SyncOutcome,
    )


@dataclass(frozen=True, slots=True)
class CommandSpec:
    """Immutable specification for invoking an upstream SLR-Engine script."""

    argv: tuple[str, ...]
    cwd: Path
    env_overrides: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class ProcessCompleted:
    """Outcome when a subprocess exits within the inline wait window."""

    exit_code: int
    stdout: str
    stderr: str
    kind: Literal["completed"] = "completed"


@dataclass(frozen=True, slots=True)
class ProcessTimedOut:
    """Outcome when a subprocess exceeds the inline wait window."""

    elapsed_seconds: float
    stdout_tail: tuple[str, ...] = ()
    stderr_tail: tuple[str, ...] = ()
    kind: Literal["timed_out"] = "timed_out"


ProcessOutcome = ProcessCompleted | ProcessTimedOut


class Clock(Protocol):
    """Explicit time source injected into application orchestration."""

    def now_utc(self) -> datetime: ...


class StorageBackend(Protocol):
    """Port abstracting local-disk vs. GCS/R2 project synchronization."""

    def project_dir(self, project_id: ProjectId) -> Path: ...

    def list_projects(self) -> tuple[ProjectId, ...]: ...

    def pull_project(self, project_id: ProjectId) -> SyncOutcome: ...

    def push_project(self, project_id: ProjectId) -> SyncOutcome: ...


class SnapshotReader(Protocol):
    """Port for reading an immutable ProjectSnapshot from an SLR-Engine directory."""

    def read_snapshot(self, project_id: ProjectId) -> ProjectSnapshot | None: ...


class JobStore(Protocol):
    """Port for persisting and reading _mcp/jobs/<job_id>.json records."""

    def read_job(self, project_id: ProjectId, job_id: JobId) -> JobState | None: ...

    def list_jobs(self, project_id: ProjectId) -> tuple[JobState, ...]: ...

    def write_job(self, project_id: ProjectId, job: JobState) -> None: ...


class BackgroundProcess(Protocol):
    """Handle to a background subprocess writing output to a log file."""

    @property
    def pid(self) -> int: ...

    def wait(self, timeout_seconds: float) -> ProcessOutcome:
        """Wait up to timeout_seconds for exit without terminating the process."""
        ...

    def on_exit(self, callback: Callable[[ProcessCompleted], None]) -> None:
        """Register a callback invoked once when the process exits.

        If the process has already exited when registered, the callback must
        still be invoked once.
        """
        ...

    def read_log_tail(self, max_lines: int = 15) -> tuple[str, ...]:
        """Read up to max_lines trailing lines from the process log file."""
        ...


class SubprocessRunner(Protocol):
    """Port for running SLR-Engine scripts synchronously or in the background."""

    def run(self, spec: CommandSpec, timeout_seconds: float) -> ProcessOutcome: ...

    def spawn_background(self, spec: CommandSpec, log_path: Path) -> BackgroundProcess: ...


__all__: tuple[str, ...] = (
    "BackgroundProcess",
    "Clock",
    "CommandSpec",
    "JobStore",
    "ProcessCompleted",
    "ProcessOutcome",
    "ProcessTimedOut",
    "SnapshotReader",
    "StorageBackend",
    "SubprocessRunner",
)
