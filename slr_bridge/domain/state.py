from __future__ import annotations

from typing import TYPE_CHECKING, assert_never

from slr_bridge.domain.types import (
    DerivedProjectStatus,
    JobFailed,
    JobRunning,
    JobState,
    NextTool,
    ProjectSnapshot,
    ProjectStage,
)

if TYPE_CHECKING:
    from datetime import datetime


def find_active_job(jobs: tuple[JobState, ...]) -> JobRunning | None:
    """Return the most recently started running job, if any."""
    running = tuple(job for job in jobs if isinstance(job, JobRunning))
    if not running:
        return None
    return max(running, key=lambda job: job.started_at)


def find_latest_failed_job(jobs: tuple[JobState, ...]) -> JobFailed | None:
    """Return the most recently finished failed job, if any."""
    failed = tuple(job for job in jobs if isinstance(job, JobFailed))
    if not failed:
        return None
    return max(failed, key=lambda job: job.finished_at)


def next_tool_for_stage(stage: ProjectStage) -> NextTool:
    """Map a derived project stage to its recommended MCP tool."""
    match stage:
        case ProjectStage.RUNNING_JOB:
            return NextTool.SLR_STATUS
        case ProjectStage.INIT:
            return NextTool.SLR_INIT_AND_SEEDS
        case ProjectStage.PROTOCOL_DRAFT:
            return NextTool.SLR_SAVE_PROTOCOL
        case ProjectStage.READY_TO_SEARCH:
            return NextTool.SLR_RUN_SEARCH
        case ProjectStage.SCREENING_TA:
            return NextTool.SLR_SCREEN_BATCH
        case ProjectStage.READY_FOR_FULLTEXT:
            return NextTool.SLR_FETCH_FULLTEXT
        case ProjectStage.SCREENING_FT:
            return NextTool.SLR_FULLTEXT_BATCH
        case ProjectStage.READY_TO_EXPORT:
            return NextTool.SLR_EXPORT_AND_RENDER
        case _:
            assert_never(stage)


def derive_stage(snapshot: ProjectSnapshot) -> ProjectStage:
    """Deterministically derive the project's lifecycle stage from disk state."""
    if find_active_job(snapshot.jobs) is not None:
        return ProjectStage.RUNNING_JOB

    artifacts = snapshot.artifacts
    counts = snapshot.counts

    if not artifacts.has_project_yaml or not artifacts.has_seeds:
        return ProjectStage.INIT
    if not artifacts.has_queries:
        return ProjectStage.PROTOCOL_DRAFT
    if counts.harvested == 0:
        return ProjectStage.READY_TO_SEARCH
    if counts.ta_unscreened > 0:
        return ProjectStage.SCREENING_TA
    if counts.ta_included > 0 and not artifacts.has_oa_resolution:
        return ProjectStage.READY_FOR_FULLTEXT
    if counts.ft_pending > 0:
        return ProjectStage.SCREENING_FT
    return ProjectStage.READY_TO_EXPORT


def derive_project_status(
    snapshot: ProjectSnapshot,
    now: datetime,
) -> DerivedProjectStatus:
    """Compute the full status projection from an immutable project snapshot."""
    active_job = find_active_job(snapshot.jobs)
    stage = derive_stage(snapshot)
    elapsed_seconds = (
        max(0.0, (now - active_job.started_at).total_seconds())
        if active_job is not None
        else None
    )

    return DerivedProjectStatus(
        project_id=snapshot.project_id,
        stage=stage,
        next_tool=next_tool_for_stage(stage),
        counts=snapshot.counts,
        active_job=active_job,
        active_job_elapsed_seconds=elapsed_seconds,
        latest_failed_job=find_latest_failed_job(snapshot.jobs),
        latest_render_url=snapshot.sidecar.latest_render_url,
    )


__all__: tuple[str, ...] = (
    "derive_project_status",
    "derive_stage",
    "find_active_job",
    "find_latest_failed_job",
    "next_tool_for_stage",
)
