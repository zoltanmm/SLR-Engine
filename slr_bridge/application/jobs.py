from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import UTC
from typing import TYPE_CHECKING, assert_never

from slr_bridge.application.types import (
    JobExecutionConfig,
    JobLaunchAlreadyRunning,
    JobLaunchCompleted,
    JobLaunchRunning,
    JobLaunchSyncError,
    SyncCommandBlockedByJob,
    SyncCommandCompleted,
    SyncCommandSyncError,
    SyncCommandTimedOut,
)
from slr_bridge.domain import (
    JobFailed,
    JobId,
    JobRunning,
    JobSucceeded,
    SyncConflict,
    SyncFailed,
    SyncOk,
    find_active_job,
)
from slr_bridge.ports import ProcessCompleted, ProcessTimedOut

if TYPE_CHECKING:
    from datetime import datetime
    from pathlib import Path

    from slr_bridge.application.types import (
        JobLaunchOutcome,
        JobRequest,
        SyncCommandOutcome,
        SyncCommandRequest,
    )
    from slr_bridge.domain import SyncOutcome
    from slr_bridge.ports import (
        BackgroundProcess,
        Clock,
        JobStore,
        StorageBackend,
        SubprocessRunner,
    )


def make_job_id(job_name: str, started_at: datetime) -> JobId:
    """Create a deterministic job identifier from a job name and start timestamp."""
    utc_time = started_at.astimezone(UTC) if started_at.tzinfo is not None else started_at
    stamp = utc_time.strftime("%Y%m%d_%H%M%S")
    return JobId(f"{job_name.lower()}_{stamp}")


def resolve_job_log_path(project_dir: Path, job_id: JobId) -> Path:
    """Return the bridge-owned log path under projects/<id>/_mcp/jobs/."""
    return project_dir / "_mcp" / "jobs" / f"{job_id}.log"


def extract_log_tail(stdout: str, stderr: str, max_lines: int) -> tuple[str, ...]:
    """Return up to max_lines trailing non-empty lines from stdout and stderr."""
    if max_lines < 1:
        msg = f"max_lines must be at least 1, got {max_lines}"
        raise ValueError(msg)
    lines = [line for line in stdout.splitlines() if line.strip()]
    lines.extend(line for line in stderr.splitlines() if line.strip())
    return tuple(lines[-max_lines:])


def build_terminal_job(
    running: JobRunning,
    outcome: ProcessCompleted,
    finished_at: datetime,
    log_tail: tuple[str, ...],
) -> JobSucceeded | JobFailed:
    """Derive a terminal JobSucceeded or JobFailed record from a completed process."""
    if outcome.exit_code == 0:
        summary = log_tail[-1] if log_tail else f"{running.script} completed successfully"
        return JobSucceeded(
            job_id=running.job_id,
            script=running.script,
            started_at=running.started_at,
            finished_at=finished_at,
            summary=summary,
            log_tail=log_tail,
        )

    stderr_lines = [line.strip() for line in outcome.stderr.splitlines() if line.strip()]
    if stderr_lines:
        error = stderr_lines[-1]
    elif log_tail:
        error = log_tail[-1]
    else:
        error = f"{running.script} exited with code {outcome.exit_code}"

    return JobFailed(
        job_id=running.job_id,
        script=running.script,
        started_at=running.started_at,
        finished_at=finished_at,
        exit_code=outcome.exit_code,
        error=error,
        log_tail=log_tail,
    )


def _tail_for_completed(
    process: BackgroundProcess,
    outcome: ProcessCompleted,
    max_lines: int,
) -> tuple[str, ...]:
    inline_tail = extract_log_tail(outcome.stdout, outcome.stderr, max_lines)
    if inline_tail:
        return inline_tail
    return process.read_log_tail(max_lines)[-max_lines:]


def _tail_for_running(
    process: BackgroundProcess,
    outcome: ProcessTimedOut,
    max_lines: int,
) -> tuple[str, ...]:
    file_tail = process.read_log_tail(max_lines)
    if file_tail:
        return file_tail[-max_lines:]
    combined = (*outcome.stdout_tail, *outcome.stderr_tail)
    return combined[-max_lines:]


@dataclass(frozen=True, slots=True)
class JobOrchestrator:
    """Coordinates storage sync, single-active-job guards, and inline wait windows."""

    storage: StorageBackend
    job_store: JobStore
    runner: SubprocessRunner
    clock: Clock
    config: JobExecutionConfig = field(default_factory=JobExecutionConfig)

    def launch_async_job(self, request: JobRequest) -> JobLaunchOutcome:
        """Launch a long-running script with a bounded inline wait window.

        If the script exits within ``config.wait_window_seconds``, persist the
        terminal job record, sync project state, and return immediately.
        Otherwise persist the running job with its current log tail, attach an
        exit finalizer for eventual persistence/sync, and return an async handle.
        """
        pull_outcome = self.storage.pull_project(request.project_id)
        match pull_outcome:
            case SyncOk():
                pass
            case SyncConflict() | SyncFailed():
                return JobLaunchSyncError(project_id=request.project_id, sync=pull_outcome)
            case _:
                assert_never(pull_outcome)

        active_job = find_active_job(self.job_store.list_jobs(request.project_id))
        if active_job is not None:
            return JobLaunchAlreadyRunning(active_job=active_job)

        started_at = self.clock.now_utc()
        job_id = make_job_id(request.job_name, started_at)
        initial_job = JobRunning(
            job_id=job_id,
            script=request.script,
            started_at=started_at,
        )
        self.job_store.write_job(request.project_id, initial_job)

        log_path = resolve_job_log_path(
            self.storage.project_dir(request.project_id),
            job_id,
        )
        process = self.runner.spawn_background(request.command, log_path)
        outcome = process.wait(self.config.wait_window_seconds)

        match outcome:
            case ProcessCompleted():
                tail = _tail_for_completed(process, outcome, self.config.log_tail_lines)
                terminal_job = build_terminal_job(
                    running=initial_job,
                    outcome=outcome,
                    finished_at=self.clock.now_utc(),
                    log_tail=tail,
                )
                self.job_store.write_job(request.project_id, terminal_job)
                push_outcome = self.storage.push_project(request.project_id)
                return JobLaunchCompleted(job=terminal_job, sync=push_outcome)
            case ProcessTimedOut():
                tail = _tail_for_running(process, outcome, self.config.log_tail_lines)
                running_job = replace(initial_job, log_tail=tail)
                self.job_store.write_job(request.project_id, running_job)

                def _finalize_on_exit(completed: ProcessCompleted) -> None:
                    final_tail = _tail_for_completed(
                        process,
                        completed,
                        self.config.log_tail_lines,
                    )
                    terminal = build_terminal_job(
                        running=initial_job,
                        outcome=completed,
                        finished_at=self.clock.now_utc(),
                        log_tail=final_tail,
                    )
                    self.job_store.write_job(request.project_id, terminal)
                    self.storage.push_project(request.project_id)

                process.on_exit(_finalize_on_exit)
                return JobLaunchRunning(
                    job=running_job,
                    hint=f"Job {job_id} is still running. Call slr_status to check progress.",
                )
            case _:
                assert_never(outcome)

    def run_sync_command(self, request: SyncCommandRequest) -> SyncCommandOutcome:
        """Execute a short synchronous command with pull/idle-guard/push framing."""
        pull_outcome = self.storage.pull_project(request.project_id)
        match pull_outcome:
            case SyncOk():
                pass
            case SyncConflict() | SyncFailed():
                return SyncCommandSyncError(project_id=request.project_id, sync=pull_outcome)
            case _:
                assert_never(pull_outcome)

        if request.require_idle:
            active_job = find_active_job(self.job_store.list_jobs(request.project_id))
            if active_job is not None:
                return SyncCommandBlockedByJob(active_job=active_job)

        outcome = self.runner.run(request.command, timeout_seconds=request.timeout_seconds)
        match outcome:
            case ProcessCompleted():
                push_outcome: SyncOutcome | None = None
                if request.mutates and outcome.exit_code == 0:
                    push_outcome = self.storage.push_project(request.project_id)
                return SyncCommandCompleted(
                    exit_code=outcome.exit_code,
                    stdout=outcome.stdout,
                    stderr=outcome.stderr,
                    sync=push_outcome,
                )
            case ProcessTimedOut():
                return SyncCommandTimedOut(
                    elapsed_seconds=outcome.elapsed_seconds,
                    stdout_tail=outcome.stdout_tail,
                    stderr_tail=outcome.stderr_tail,
                )
            case _:
                assert_never(outcome)


__all__: tuple[str, ...] = (
    "JobOrchestrator",
    "build_terminal_job",
    "extract_log_tail",
    "make_job_id",
    "resolve_job_log_path",
)
