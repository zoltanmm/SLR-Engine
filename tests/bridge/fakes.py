from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING

from slr_bridge.domain import SyncOk
from slr_bridge.ports import ProcessCompleted

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime
    from pathlib import Path

    from slr_bridge.domain import (
        JobId,
        JobState,
        ProjectId,
        ProjectSnapshot,
        SyncOutcome,
    )
    from slr_bridge.ports import BackgroundProcess, CommandSpec, ProcessOutcome


@dataclass(slots=True)
class FakeClock:
    """Deterministic in-memory Clock fake for boundary tests."""

    current: datetime

    def now_utc(self) -> datetime:
        return self.current

    def advance(self, seconds: float) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


@dataclass(slots=True)
class FakeStorageBackend:
    """In-memory StorageBackend fake recording pull/push operations."""

    root: Path
    projects: tuple[ProjectId, ...] = ()
    pull_outcomes: dict[ProjectId, SyncOutcome] = field(default_factory=dict)
    push_outcomes: dict[ProjectId, SyncOutcome] = field(default_factory=dict)
    default_pull: SyncOutcome = field(default_factory=lambda: SyncOk(files_transferred=0))
    default_push: SyncOutcome = field(default_factory=lambda: SyncOk(files_transferred=1))
    pulled: list[ProjectId] = field(default_factory=list)
    pushed: list[ProjectId] = field(default_factory=list)

    def project_dir(self, project_id: ProjectId) -> Path:
        return self.root / str(project_id)

    def list_projects(self) -> tuple[ProjectId, ...]:
        return self.projects

    def pull_project(self, project_id: ProjectId) -> SyncOutcome:
        self.pulled.append(project_id)
        return self.pull_outcomes.get(project_id, self.default_pull)

    def push_project(self, project_id: ProjectId) -> SyncOutcome:
        self.pushed.append(project_id)
        return self.push_outcomes.get(project_id, self.default_push)


@dataclass(slots=True)
class FakeSnapshotReader:
    """In-memory SnapshotReader fake backed by a mapping of immutable snapshots."""

    snapshots: dict[ProjectId, ProjectSnapshot] = field(default_factory=dict)
    read_calls: list[ProjectId] = field(default_factory=list)

    def read_snapshot(self, project_id: ProjectId) -> ProjectSnapshot | None:
        self.read_calls.append(project_id)
        return self.snapshots.get(project_id)


@dataclass(slots=True)
class FakeJobStore:
    """In-memory JobStore fake tracking both current state and full write history."""

    jobs_by_project: dict[ProjectId, dict[JobId, JobState]] = field(default_factory=dict)
    write_history: list[tuple[ProjectId, JobState]] = field(default_factory=list)

    def read_job(self, project_id: ProjectId, job_id: JobId) -> JobState | None:
        return self.jobs_by_project.get(project_id, {}).get(job_id)

    def list_jobs(self, project_id: ProjectId) -> tuple[JobState, ...]:
        return tuple(self.jobs_by_project.get(project_id, {}).values())

    def write_job(self, project_id: ProjectId, job: JobState) -> None:
        self.jobs_by_project.setdefault(project_id, {})[job.job_id] = job
        self.write_history.append((project_id, job))


@dataclass(slots=True)
class FakeBackgroundProcess:
    """In-memory BackgroundProcess fake supporting fast-path and deferred completion."""

    pid_value: int
    wait_outcome: ProcessOutcome
    log_lines: tuple[str, ...] = ()
    wait_timeouts: list[float] = field(default_factory=list)
    exit_callbacks: list[Callable[[ProcessCompleted], None]] = field(default_factory=list)
    deferred_completion: ProcessCompleted | None = None

    @property
    def pid(self) -> int:
        return self.pid_value

    def wait(self, timeout_seconds: float) -> ProcessOutcome:
        self.wait_timeouts.append(timeout_seconds)
        return self.wait_outcome

    def on_exit(self, callback: Callable[[ProcessCompleted], None]) -> None:
        self.exit_callbacks.append(callback)
        if self.deferred_completion is not None:
            callback(self.deferred_completion)

    def read_log_tail(self, max_lines: int = 15) -> tuple[str, ...]:
        if max_lines < 1:
            return ()
        return self.log_lines[-max_lines:]

    def complete_later(
        self,
        completed: ProcessCompleted,
        *,
        log_lines: tuple[str, ...] | None = None,
    ) -> None:
        """Simulate asynchronous exit after the inline wait window returned."""
        if log_lines is not None:
            self.log_lines = log_lines
        self.deferred_completion = completed
        for callback in tuple(self.exit_callbacks):
            callback(completed)


@dataclass(slots=True)
class FakeSubprocessRunner:
    """In-memory SubprocessRunner fake for sync and async orchestration tests."""

    sync_outcome: ProcessOutcome = field(
        default_factory=lambda: ProcessCompleted(exit_code=0, stdout="", stderr=""),
    )
    background_process: FakeBackgroundProcess | None = None
    sync_calls: list[tuple[CommandSpec, float]] = field(default_factory=list)
    spawn_calls: list[tuple[CommandSpec, Path]] = field(default_factory=list)

    def run(self, spec: CommandSpec, timeout_seconds: float) -> ProcessOutcome:
        self.sync_calls.append((spec, timeout_seconds))
        return self.sync_outcome

    def spawn_background(self, spec: CommandSpec, log_path: Path) -> BackgroundProcess:
        self.spawn_calls.append((spec, log_path))
        if self.background_process is None:
            msg = "FakeSubprocessRunner.background_process was not configured"
            raise RuntimeError(msg)
        return self.background_process


__all__: tuple[str, ...] = (
    "FakeBackgroundProcess",
    "FakeClock",
    "FakeJobStore",
    "FakeSnapshotReader",
    "FakeStorageBackend",
    "FakeSubprocessRunner",
)
