from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from slr_bridge.application import (
    ProjectNotFound,
    ProjectStatusOk,
    ProjectStatusSyncError,
    StatusService,
)
from slr_bridge.domain import (
    JobId,
    JobRunning,
    NextTool,
    ProjectArtifacts,
    ProjectId,
    ProjectSnapshot,
    ProjectStage,
    RecordCounts,
    SyncConflict,
    SyncFailed,
)
from tests.bridge.fakes import FakeClock, FakeSnapshotReader, FakeStorageBackend

pytestmark = pytest.mark.bridge

BASE_TIME = datetime(2026, 12, 29, 14, 0, 0, tzinfo=UTC)
PROJECT_A = ProjectId("alpha-review")
PROJECT_B = ProjectId("beta-review")
PROJECT_C = ProjectId("gamma-review")


def test_get_project_status_pulls_and_derives_stage_with_elapsed_time() -> None:
    running = JobRunning(
        job_id=JobId("search_20261229_135930"),
        script="02_search_open.py",
        started_at=BASE_TIME - timedelta(seconds=30),
        log_tail=("OpenAlex: 88 hits",),
    )
    snapshot = ProjectSnapshot(
        project_id=PROJECT_A,
        artifacts=ProjectArtifacts(has_project_yaml=True, has_seeds=True, has_queries=True),
        counts=RecordCounts(harvested=0),
        jobs=(running,),
    )
    storage = FakeStorageBackend(root=Path("/virtual/projects"), projects=(PROJECT_A,))
    reader = FakeSnapshotReader(snapshots={PROJECT_A: snapshot})
    service = StatusService(
        storage=storage,
        snapshot_reader=reader,
        clock=FakeClock(BASE_TIME),
    )

    outcome = service.get_project_status(PROJECT_A)

    assert isinstance(outcome, ProjectStatusOk)
    assert outcome.status.stage is ProjectStage.RUNNING_JOB
    assert outcome.status.next_tool is NextTool.SLR_STATUS
    assert outcome.status.active_job == running
    assert outcome.status.active_job_elapsed_seconds == pytest.approx(30.0)
    assert storage.pulled == [PROJECT_A]
    assert storage.pushed == []
    assert reader.read_calls == [PROJECT_A]


def test_get_project_status_returns_not_found_when_snapshot_is_missing() -> None:
    storage = FakeStorageBackend(root=Path("/virtual/projects"))
    reader = FakeSnapshotReader()
    service = StatusService(
        storage=storage,
        snapshot_reader=reader,
        clock=FakeClock(BASE_TIME),
    )

    outcome = service.get_project_status(PROJECT_A)

    assert outcome == ProjectNotFound(project_id=PROJECT_A)
    assert storage.pulled == [PROJECT_A]
    assert reader.read_calls == [PROJECT_A]


@pytest.mark.parametrize(
    "sync_error",
    [
        SyncConflict(reason="generation mismatch", expected_generation="1", actual_generation="2"),
        SyncFailed(reason="bucket unreachable"),
    ],
)
def test_get_project_status_short_circuits_on_pull_error(
    sync_error: SyncConflict | SyncFailed,
) -> None:
    storage = FakeStorageBackend(
        root=Path("/virtual/projects"),
        pull_outcomes={PROJECT_A: sync_error},
    )
    reader = FakeSnapshotReader()
    service = StatusService(
        storage=storage,
        snapshot_reader=reader,
        clock=FakeClock(BASE_TIME),
    )

    outcome = service.get_project_status(PROJECT_A)

    assert outcome == ProjectStatusSyncError(project_id=PROJECT_A, sync=sync_error)
    assert reader.read_calls == []


def test_get_workspace_status_aggregates_all_storage_projects() -> None:
    snapshot_a = ProjectSnapshot(
        project_id=PROJECT_A,
        artifacts=ProjectArtifacts(has_project_yaml=True, has_seeds=True, has_queries=True),
        counts=RecordCounts(harvested=42, ta_unscreened=12),
    )
    conflict = SyncConflict(reason="concurrent update")
    storage = FakeStorageBackend(
        root=Path("/virtual/projects"),
        projects=(PROJECT_A, PROJECT_B, PROJECT_C),
        pull_outcomes={PROJECT_C: conflict},
    )
    reader = FakeSnapshotReader(snapshots={PROJECT_A: snapshot_a})
    service = StatusService(
        storage=storage,
        snapshot_reader=reader,
        clock=FakeClock(BASE_TIME),
    )

    workspace = service.get_workspace_status()

    assert workspace.observed_at == BASE_TIME
    assert len(workspace.projects) == 3
    assert isinstance(workspace.projects[0], ProjectStatusOk)
    assert workspace.projects[0].status.stage is ProjectStage.SCREENING_TA
    assert workspace.projects[1] == ProjectNotFound(project_id=PROJECT_B)
    assert workspace.projects[2] == ProjectStatusSyncError(project_id=PROJECT_C, sync=conflict)
    assert storage.pulled == [PROJECT_A, PROJECT_B, PROJECT_C]
