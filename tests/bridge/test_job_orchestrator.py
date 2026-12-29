from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from slr_bridge.application import (
    JobExecutionConfig,
    JobLaunchAlreadyRunning,
    JobLaunchCompleted,
    JobLaunchRunning,
    JobLaunchSyncError,
    JobOrchestrator,
    JobRequest,
    SyncCommandBlockedByJob,
    SyncCommandCompleted,
    SyncCommandRequest,
    SyncCommandSyncError,
    SyncCommandTimedOut,
    extract_log_tail,
    make_job_id,
)
from slr_bridge.domain import (
    JobFailed,
    JobId,
    JobRunning,
    JobSucceeded,
    ProjectId,
    SyncConflict,
    SyncFailed,
    SyncOk,
)
from slr_bridge.ports import CommandSpec, ProcessCompleted, ProcessTimedOut
from tests.bridge.fakes import (
    FakeBackgroundProcess,
    FakeClock,
    FakeJobStore,
    FakeStorageBackend,
    FakeSubprocessRunner,
)

pytestmark = pytest.mark.bridge

BASE_TIME = datetime(2026, 12, 29, 15, 0, 0, tzinfo=UTC)
PROJECT_ID = ProjectId("trauma-informed-2026")
SPEC = CommandSpec(
    argv=("python", "scripts/02_search_open.py", "--project", "trauma-informed-2026"),
    cwd=Path("/repo"),
)


def _job_request() -> JobRequest:
    return JobRequest(
        project_id=PROJECT_ID,
        job_name="search",
        script="02_search_open.py",
        command=SPEC,
    )


def test_launch_async_job_fast_path_succeeds_and_pushes() -> None:
    clock = FakeClock(BASE_TIME)
    storage = FakeStorageBackend(
        root=Path("/virtual/projects"),
        default_push=SyncOk(files_transferred=3, generation="gen-2"),
    )
    job_store = FakeJobStore()
    process = FakeBackgroundProcess(
        pid_value=101,
        wait_outcome=ProcessCompleted(
            exit_code=0,
            stdout="OpenAlex: 142 hits\nCrossref: 89 hits\nTotal: 231 records\n",
            stderr="",
        ),
    )
    runner = FakeSubprocessRunner(background_process=process)
    orchestrator = JobOrchestrator(
        storage=storage,
        job_store=job_store,
        runner=runner,
        clock=clock,
        config=JobExecutionConfig(wait_window_seconds=18.0, log_tail_lines=2),
    )

    outcome = orchestrator.launch_async_job(_job_request())

    expected_job_id = JobId("search_20261229_150000")
    assert isinstance(outcome, JobLaunchCompleted)
    assert isinstance(outcome.job, JobSucceeded)
    assert outcome.job.job_id == expected_job_id
    assert outcome.job.summary == "Total: 231 records"
    assert outcome.job.log_tail == ("Crossref: 89 hits", "Total: 231 records")
    assert outcome.sync == SyncOk(files_transferred=3, generation="gen-2")
    assert storage.pulled == [PROJECT_ID]
    assert storage.pushed == [PROJECT_ID]
    assert process.wait_timeouts == [18.0]
    assert process.exit_callbacks == []
    assert runner.spawn_calls == [
        (SPEC, Path("/virtual/projects/trauma-informed-2026/_mcp/jobs/search_20261229_150000.log")),
    ]
    assert len(job_store.write_history) == 2
    assert isinstance(job_store.write_history[0][1], JobRunning)
    assert job_store.read_job(PROJECT_ID, expected_job_id) == outcome.job


def test_launch_async_job_fast_path_failure_records_job_failed() -> None:
    clock = FakeClock(BASE_TIME)
    storage = FakeStorageBackend(root=Path("/virtual/projects"))
    job_store = FakeJobStore()
    process = FakeBackgroundProcess(
        pid_value=102,
        wait_outcome=ProcessCompleted(
            exit_code=2,
            stdout="Starting query validation...\n",
            stderr="ValidationError: empty OpenAlex query\n",
        ),
    )
    runner = FakeSubprocessRunner(background_process=process)
    orchestrator = JobOrchestrator(
        storage=storage,
        job_store=job_store,
        runner=runner,
        clock=clock,
    )

    outcome = orchestrator.launch_async_job(_job_request())

    assert isinstance(outcome, JobLaunchCompleted)
    assert isinstance(outcome.job, JobFailed)
    assert outcome.job.exit_code == 2
    assert outcome.job.error == "ValidationError: empty OpenAlex query"
    assert storage.pushed == [PROJECT_ID]


def test_launch_async_job_exceeds_wait_window_then_finalizes_in_background() -> None:
    clock = FakeClock(BASE_TIME)
    storage = FakeStorageBackend(root=Path("/virtual/projects"))
    job_store = FakeJobStore()
    process = FakeBackgroundProcess(
        pid_value=202,
        wait_outcome=ProcessTimedOut(elapsed_seconds=18.0),
        log_lines=("OpenAlex: 50 hits", "OpenAlex: 100 hits"),
    )
    runner = FakeSubprocessRunner(background_process=process)
    orchestrator = JobOrchestrator(
        storage=storage,
        job_store=job_store,
        runner=runner,
        clock=clock,
        config=JobExecutionConfig(wait_window_seconds=18.0, log_tail_lines=15),
    )

    outcome = orchestrator.launch_async_job(_job_request())

    expected_job_id = JobId("search_20261229_150000")
    assert isinstance(outcome, JobLaunchRunning)
    assert outcome.job.job_id == expected_job_id
    assert outcome.job.log_tail == ("OpenAlex: 50 hits", "OpenAlex: 100 hits")
    assert "slr_status" in outcome.hint
    assert storage.pushed == []
    assert len(process.exit_callbacks) == 1

    clock.advance(95.0)
    process.complete_later(
        ProcessCompleted(exit_code=0, stdout="", stderr=""),
        log_lines=("OpenAlex: 142 hits", "Dedup complete: 198 unique records"),
    )

    stored = job_store.read_job(PROJECT_ID, expected_job_id)
    assert isinstance(stored, JobSucceeded)
    assert stored.finished_at == BASE_TIME + timedelta(seconds=95)
    assert stored.summary == "Dedup complete: 198 unique records"
    assert storage.pushed == [PROJECT_ID]


def test_launch_async_job_handles_process_exiting_right_before_on_exit_registration() -> None:
    clock = FakeClock(BASE_TIME)
    storage = FakeStorageBackend(root=Path("/virtual/projects"))
    job_store = FakeJobStore()
    process = FakeBackgroundProcess(
        pid_value=203,
        wait_outcome=ProcessTimedOut(elapsed_seconds=18.0),
        deferred_completion=ProcessCompleted(exit_code=1, stdout="", stderr="HTTP 503"),
    )
    runner = FakeSubprocessRunner(background_process=process)
    orchestrator = JobOrchestrator(
        storage=storage,
        job_store=job_store,
        runner=runner,
        clock=clock,
    )

    outcome = orchestrator.launch_async_job(_job_request())

    assert isinstance(outcome, JobLaunchRunning)
    stored = job_store.read_job(PROJECT_ID, outcome.job.job_id)
    assert isinstance(stored, JobFailed)
    assert stored.exit_code == 1
    assert stored.error == "HTTP 503"
    assert storage.pushed == [PROJECT_ID]


def test_launch_async_job_rejects_concurrent_active_job() -> None:
    existing = JobRunning(
        job_id=JobId("download_20261229_145500"),
        script="06_download.py",
        started_at=BASE_TIME - timedelta(minutes=5),
    )
    job_store = FakeJobStore()
    job_store.write_job(PROJECT_ID, existing)
    storage = FakeStorageBackend(root=Path("/virtual/projects"))
    runner = FakeSubprocessRunner()
    orchestrator = JobOrchestrator(
        storage=storage,
        job_store=job_store,
        runner=runner,
        clock=FakeClock(BASE_TIME),
    )

    outcome = orchestrator.launch_async_job(_job_request())

    assert outcome == JobLaunchAlreadyRunning(active_job=existing)
    assert runner.spawn_calls == []
    assert storage.pushed == []


@pytest.mark.parametrize(
    "sync_error",
    [
        SyncConflict(reason="stale lock"),
        SyncFailed(reason="network error"),
    ],
)
def test_launch_async_job_aborts_when_pull_fails(sync_error: SyncConflict | SyncFailed) -> None:
    storage = FakeStorageBackend(
        root=Path("/virtual/projects"),
        pull_outcomes={PROJECT_ID: sync_error},
    )
    job_store = FakeJobStore()
    runner = FakeSubprocessRunner()
    orchestrator = JobOrchestrator(
        storage=storage,
        job_store=job_store,
        runner=runner,
        clock=FakeClock(BASE_TIME),
    )

    outcome = orchestrator.launch_async_job(_job_request())

    assert outcome == JobLaunchSyncError(project_id=PROJECT_ID, sync=sync_error)
    assert job_store.write_history == []
    assert runner.spawn_calls == []


def test_run_sync_command_pushes_only_on_mutating_success() -> None:
    storage = FakeStorageBackend(root=Path("/virtual/projects"))
    job_store = FakeJobStore()
    runner = FakeSubprocessRunner(
        sync_outcome=ProcessCompleted(exit_code=0, stdout="Committed 5 records\n", stderr=""),
    )
    orchestrator = JobOrchestrator(
        storage=storage,
        job_store=job_store,
        runner=runner,
        clock=FakeClock(BASE_TIME),
    )

    mutating = orchestrator.run_sync_command(
        SyncCommandRequest(project_id=PROJECT_ID, command=SPEC, mutates=True),
    )
    readonly = orchestrator.run_sync_command(
        SyncCommandRequest(project_id=PROJECT_ID, command=SPEC, mutates=False),
    )

    assert isinstance(mutating, SyncCommandCompleted)
    assert mutating.sync == SyncOk(files_transferred=1)
    assert isinstance(readonly, SyncCommandCompleted)
    assert readonly.sync is None
    assert storage.pushed == [PROJECT_ID]


def test_run_sync_command_skips_push_on_nonzero_exit_and_handles_timeout() -> None:
    storage = FakeStorageBackend(root=Path("/virtual/projects"))
    job_store = FakeJobStore()
    failing_runner = FakeSubprocessRunner(
        sync_outcome=ProcessCompleted(exit_code=1, stdout="", stderr="bad JSONL"),
    )
    failing_orchestrator = JobOrchestrator(
        storage=storage,
        job_store=job_store,
        runner=failing_runner,
        clock=FakeClock(BASE_TIME),
    )

    failed = failing_orchestrator.run_sync_command(
        SyncCommandRequest(project_id=PROJECT_ID, command=SPEC, mutates=True),
    )
    assert failed == SyncCommandCompleted(exit_code=1, stdout="", stderr="bad JSONL", sync=None)
    assert storage.pushed == []

    timeout_runner = FakeSubprocessRunner(
        sync_outcome=ProcessTimedOut(elapsed_seconds=30.0, stderr_tail=("stalled",)),
    )
    timeout_orchestrator = JobOrchestrator(
        storage=storage,
        job_store=job_store,
        runner=timeout_runner,
        clock=FakeClock(BASE_TIME),
    )
    timed_out = timeout_orchestrator.run_sync_command(
        SyncCommandRequest(project_id=PROJECT_ID, command=SPEC, timeout_seconds=30.0),
    )
    assert timed_out == SyncCommandTimedOut(
        elapsed_seconds=30.0,
        stdout_tail=(),
        stderr_tail=("stalled",),
    )


def test_run_sync_command_respects_idle_guard_and_pull_errors() -> None:
    active = JobRunning(
        job_id=JobId("search_20261229_145800"),
        script="02_search_open.py",
        started_at=BASE_TIME - timedelta(minutes=2),
    )
    job_store = FakeJobStore()
    job_store.write_job(PROJECT_ID, active)
    storage = FakeStorageBackend(root=Path("/virtual/projects"))
    runner = FakeSubprocessRunner(
        sync_outcome=ProcessCompleted(exit_code=0, stdout="ok", stderr=""),
    )
    orchestrator = JobOrchestrator(
        storage=storage,
        job_store=job_store,
        runner=runner,
        clock=FakeClock(BASE_TIME),
    )

    blocked = orchestrator.run_sync_command(
        SyncCommandRequest(project_id=PROJECT_ID, command=SPEC, require_idle=True),
    )
    allowed = orchestrator.run_sync_command(
        SyncCommandRequest(project_id=PROJECT_ID, command=SPEC, mutates=False, require_idle=False),
    )

    assert blocked == SyncCommandBlockedByJob(active_job=active)
    assert isinstance(allowed, SyncCommandCompleted)
    assert len(runner.sync_calls) == 1

    pull_err = SyncFailed(reason="offline")
    failing_storage = FakeStorageBackend(
        root=Path("/virtual/projects"),
        pull_outcomes={PROJECT_ID: pull_err},
    )
    err_orchestrator = JobOrchestrator(
        storage=failing_storage,
        job_store=job_store,
        runner=runner,
        clock=FakeClock(BASE_TIME),
    )
    sync_err = err_orchestrator.run_sync_command(
        SyncCommandRequest(project_id=PROJECT_ID, command=SPEC),
    )
    assert sync_err == SyncCommandSyncError(project_id=PROJECT_ID, sync=pull_err)


def test_pure_helpers_and_request_validation() -> None:
    assert make_job_id("Search_Open", BASE_TIME) == JobId("search_open_20261229_150000")
    assert extract_log_tail("a\n\nb\n", "c\nd\n", max_lines=3) == ("b", "c", "d")

    with pytest.raises(ValueError, match="wait_window_seconds must be positive"):
        JobExecutionConfig(wait_window_seconds=0)

    with pytest.raises(ValueError, match="log_tail_lines must be at least 1"):
        JobExecutionConfig(log_tail_lines=0)

    with pytest.raises(ValueError, match="job_name must match"):
        JobRequest(project_id=PROJECT_ID, job_name="../escape", script="s.py", command=SPEC)

    with pytest.raises(ValueError, match="script must be a non-empty string"):
        JobRequest(project_id=PROJECT_ID, job_name="search", script="   ", command=SPEC)

    with pytest.raises(ValueError, match="timeout_seconds must be positive"):
        SyncCommandRequest(project_id=PROJECT_ID, command=SPEC, timeout_seconds=-1.0)

    req = _job_request()
    with pytest.raises(FrozenInstanceError):
        setattr(req, "job_name", "other")
