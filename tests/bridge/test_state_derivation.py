from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta

import pytest

from slr_bridge.domain import (
    JobFailed,
    JobId,
    JobRunning,
    JobSucceeded,
    McpSidecarState,
    NextTool,
    ProjectArtifacts,
    ProjectId,
    ProjectSnapshot,
    ProjectStage,
    RecordCounts,
    derive_project_status,
    derive_stage,
    find_active_job,
    find_latest_failed_job,
    next_tool_for_stage,
)

pytestmark = pytest.mark.bridge

BASE_TIME = datetime(2026, 12, 29, 9, 0, 0, tzinfo=UTC)
PROJECT_ID = ProjectId("trauma-informed-2026")


@pytest.mark.parametrize(
    ("artifacts", "counts", "expected_stage", "expected_tool"),
    [
        (
            ProjectArtifacts(),
            RecordCounts(),
            ProjectStage.INIT,
            NextTool.SLR_INIT_AND_SEEDS,
        ),
        (
            ProjectArtifacts(has_project_yaml=True, has_seeds=False),
            RecordCounts(),
            ProjectStage.INIT,
            NextTool.SLR_INIT_AND_SEEDS,
        ),
        (
            ProjectArtifacts(has_project_yaml=True, has_seeds=True, has_queries=False),
            RecordCounts(),
            ProjectStage.PROTOCOL_DRAFT,
            NextTool.SLR_SAVE_PROTOCOL,
        ),
        (
            ProjectArtifacts(has_project_yaml=True, has_seeds=True, has_queries=True),
            RecordCounts(harvested=0),
            ProjectStage.READY_TO_SEARCH,
            NextTool.SLR_RUN_SEARCH,
        ),
        (
            ProjectArtifacts(has_project_yaml=True, has_seeds=True, has_queries=True),
            RecordCounts(harvested=120, ta_unscreened=45, ta_included=10),
            ProjectStage.SCREENING_TA,
            NextTool.SLR_SCREEN_BATCH,
        ),
        (
            ProjectArtifacts(
                has_project_yaml=True,
                has_seeds=True,
                has_queries=True,
                has_oa_resolution=False,
            ),
            RecordCounts(harvested=120, ta_unscreened=0, ta_included=18),
            ProjectStage.READY_FOR_FULLTEXT,
            NextTool.SLR_FETCH_FULLTEXT,
        ),
        (
            ProjectArtifacts(
                has_project_yaml=True,
                has_seeds=True,
                has_queries=True,
                has_oa_resolution=True,
            ),
            RecordCounts(
                harvested=120,
                ta_unscreened=0,
                ta_included=18,
                ft_downloaded=15,
                ft_pending=7,
            ),
            ProjectStage.SCREENING_FT,
            NextTool.SLR_FULLTEXT_BATCH,
        ),
        (
            ProjectArtifacts(
                has_project_yaml=True,
                has_seeds=True,
                has_queries=True,
                has_oa_resolution=True,
            ),
            RecordCounts(
                harvested=120,
                ta_unscreened=0,
                ta_included=18,
                ft_downloaded=15,
                ft_pending=0,
                ft_included=9,
                ft_excluded=6,
            ),
            ProjectStage.READY_TO_EXPORT,
            NextTool.SLR_EXPORT_AND_RENDER,
        ),
    ],
)
def test_derive_project_status_transitions(
    artifacts: ProjectArtifacts,
    counts: RecordCounts,
    expected_stage: ProjectStage,
    expected_tool: NextTool,
) -> None:
    snapshot = ProjectSnapshot(
        project_id=PROJECT_ID,
        artifacts=artifacts,
        counts=counts,
    )

    status = derive_project_status(snapshot, now=BASE_TIME)

    assert status.project_id == PROJECT_ID
    assert status.stage is expected_stage
    assert status.next_tool is expected_tool
    assert status.active_job is None
    assert status.active_job_elapsed_seconds is None


def test_running_job_overrides_disk_stage_and_tracks_elapsed_time() -> None:
    started_at = BASE_TIME - timedelta(seconds=42)
    running_job = JobRunning(
        job_id=JobId("search_20261229_0859"),
        script="02_search_open.py",
        started_at=started_at,
        log_tail=("OpenAlex: 142 hits",),
    )
    snapshot = ProjectSnapshot(
        project_id=PROJECT_ID,
        artifacts=ProjectArtifacts(has_project_yaml=True, has_seeds=True, has_queries=True),
        counts=RecordCounts(harvested=100, ta_unscreened=100),
        jobs=(running_job,),
        sidecar=McpSidecarState(latest_render_url="https://reports.example/r1"),
    )

    status = derive_project_status(snapshot, now=BASE_TIME)

    assert status.stage is ProjectStage.RUNNING_JOB
    assert status.next_tool is NextTool.SLR_STATUS
    assert status.active_job == running_job
    assert status.active_job_elapsed_seconds == pytest.approx(42.0)
    assert status.latest_render_url == "https://reports.example/r1"


def test_elapsed_seconds_clamps_negative_clock_skew_to_zero() -> None:
    future_start = BASE_TIME + timedelta(seconds=5)
    running_job = JobRunning(
        job_id=JobId("job_skew"),
        script="04c_llm_screen.py",
        started_at=future_start,
    )
    snapshot = ProjectSnapshot(
        project_id=PROJECT_ID,
        artifacts=ProjectArtifacts(),
        counts=RecordCounts(),
        jobs=(running_job,),
    )

    status = derive_project_status(snapshot, now=BASE_TIME)

    assert status.active_job_elapsed_seconds == pytest.approx(0.0)


def test_find_active_and_latest_failed_job_select_most_recent() -> None:
    older_running = JobRunning(
        job_id=JobId("run_old"),
        script="02_search_open.py",
        started_at=BASE_TIME - timedelta(minutes=5),
    )
    newer_running = JobRunning(
        job_id=JobId("run_new"),
        script="06_download.py",
        started_at=BASE_TIME - timedelta(minutes=1),
    )
    older_failed = JobFailed(
        job_id=JobId("fail_old"),
        script="02_search_open.py",
        started_at=BASE_TIME - timedelta(hours=2),
        finished_at=BASE_TIME - timedelta(hours=1, minutes=55),
        exit_code=1,
        error="rate limited",
    )
    newer_failed = JobFailed(
        job_id=JobId("fail_new"),
        script="05_resolve_oa.py",
        started_at=BASE_TIME - timedelta(minutes=30),
        finished_at=BASE_TIME - timedelta(minutes=25),
        exit_code=2,
        error="network timeout",
    )
    succeeded = JobSucceeded(
        job_id=JobId("ok_1"),
        script="01_generate_queries.py",
        started_at=BASE_TIME - timedelta(hours=3),
        finished_at=BASE_TIME - timedelta(hours=2, minutes=59),
        summary="Generated 4 query files",
    )

    jobs = (older_running, older_failed, succeeded, newer_running, newer_failed)

    assert find_active_job(jobs) == newer_running
    assert find_latest_failed_job(jobs) == newer_failed


def test_all_project_stages_map_to_next_tool() -> None:
    for stage in ProjectStage:
        tool = next_tool_for_stage(stage)
        assert isinstance(tool, NextTool)


def test_record_counts_rejects_negative_values() -> None:
    with pytest.raises(ValueError, match="ta_unscreened must be non-negative"):
        RecordCounts(ta_unscreened=-1)


def test_domain_models_are_immutable() -> None:
    snapshot = ProjectSnapshot(
        project_id=PROJECT_ID,
        artifacts=ProjectArtifacts(),
        counts=RecordCounts(),
    )
    assert derive_stage(snapshot) is ProjectStage.INIT

    with pytest.raises(FrozenInstanceError):
        snapshot.project_id = ProjectId("other")  # type: ignore[misc]
