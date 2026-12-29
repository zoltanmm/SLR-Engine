from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Literal, NewType

if TYPE_CHECKING:
    from datetime import datetime

ProjectId = NewType("ProjectId", str)
RecordId = NewType("RecordId", str)
JobId = NewType("JobId", str)


class ProjectStage(StrEnum):
    """Derived lifecycle stage of an SLR-Engine project."""

    RUNNING_JOB = "RUNNING_JOB"
    INIT = "INIT"
    PROTOCOL_DRAFT = "PROTOCOL_DRAFT"
    READY_TO_SEARCH = "READY_TO_SEARCH"
    SCREENING_TA = "SCREENING_TA"
    READY_FOR_FULLTEXT = "READY_FOR_FULLTEXT"
    SCREENING_FT = "SCREENING_FT"
    READY_TO_EXPORT = "READY_TO_EXPORT"


class NextTool(StrEnum):
    """Suggested MCP tool corresponding to a derived project stage."""

    SLR_STATUS = "slr_status"
    SLR_INIT_AND_SEEDS = "slr_init_and_seeds"
    SLR_SAVE_PROTOCOL = "slr_save_protocol"
    SLR_RUN_SEARCH = "slr_run_search"
    SLR_SCREEN_BATCH = "slr_screen_batch"
    SLR_FETCH_FULLTEXT = "slr_fetch_fulltext"
    SLR_FULLTEXT_BATCH = "slr_fulltext_batch"
    SLR_EXPORT_AND_RENDER = "slr_export_and_render"


class ScreeningDecision(StrEnum):
    """Allowed title/abstract and full-text screening decisions."""

    INCLUDE = "include"
    EXCLUDE = "exclude"
    UNSURE = "unsure"


@dataclass(frozen=True, slots=True)
class JobRunning:
    """An actively executing background script job."""

    job_id: JobId
    script: str
    started_at: datetime
    log_tail: tuple[str, ...] = ()
    kind: Literal["running"] = "running"


@dataclass(frozen=True, slots=True)
class JobSucceeded:
    """A background script job that exited cleanly."""

    job_id: JobId
    script: str
    started_at: datetime
    finished_at: datetime
    summary: str
    log_tail: tuple[str, ...] = ()
    kind: Literal["succeeded"] = "succeeded"


@dataclass(frozen=True, slots=True)
class JobFailed:
    """A background script job that exited with a non-zero status."""

    job_id: JobId
    script: str
    started_at: datetime
    finished_at: datetime
    exit_code: int
    error: str
    log_tail: tuple[str, ...] = ()
    kind: Literal["failed"] = "failed"


JobState = JobRunning | JobSucceeded | JobFailed


@dataclass(frozen=True, slots=True)
class SyncOk:
    """Storage synchronization completed without conflict."""

    files_transferred: int
    generation: str | None = None
    kind: Literal["ok"] = "ok"


@dataclass(frozen=True, slots=True)
class SyncConflict:
    """Optimistic-concurrency mismatch detected during storage sync."""

    reason: str
    expected_generation: str | None = None
    actual_generation: str | None = None
    kind: Literal["conflict"] = "conflict"


@dataclass(frozen=True, slots=True)
class SyncFailed:
    """Storage synchronization failed due to an external I/O error."""

    reason: str
    kind: Literal["failed"] = "failed"


SyncOutcome = SyncOk | SyncConflict | SyncFailed


@dataclass(frozen=True, slots=True)
class RecordCounts:
    """Non-negative record counts observed from SLR-Engine's store."""

    harvested: int = 0
    ta_unscreened: int = 0
    ta_included: int = 0
    ta_excluded: int = 0
    ta_unsure: int = 0
    ft_downloaded: int = 0
    ft_pending: int = 0
    ft_included: int = 0
    ft_excluded: int = 0

    def __post_init__(self) -> None:
        fields_to_check = (
            ("harvested", self.harvested),
            ("ta_unscreened", self.ta_unscreened),
            ("ta_included", self.ta_included),
            ("ta_excluded", self.ta_excluded),
            ("ta_unsure", self.ta_unsure),
            ("ft_downloaded", self.ft_downloaded),
            ("ft_pending", self.ft_pending),
            ("ft_included", self.ft_included),
            ("ft_excluded", self.ft_excluded),
        )
        for name, value in fields_to_check:
            if value < 0:
                msg = f"RecordCounts.{name} must be non-negative, got {value}"
                raise ValueError(msg)


@dataclass(frozen=True, slots=True)
class ProjectArtifacts:
    """Presence flags for SLR-Engine artifacts on disk."""

    has_project_yaml: bool = False
    has_seeds: bool = False
    has_queries: bool = False
    has_oa_resolution: bool = False
    has_exports: bool = False


@dataclass(frozen=True, slots=True)
class McpSidecarState:
    """Bridge-owned metadata persisted under projects/<id>/_mcp/state.json."""

    last_activity_at: datetime | None = None
    latest_render_url: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectSnapshot:
    """Immutable point-in-time view of an SLR-Engine project for pure derivation."""

    project_id: ProjectId
    artifacts: ProjectArtifacts
    counts: RecordCounts
    jobs: tuple[JobState, ...] = ()
    sidecar: McpSidecarState = field(default_factory=McpSidecarState)


@dataclass(frozen=True, slots=True)
class DerivedProjectStatus:
    """Deterministic status projection returned by slr_status."""

    project_id: ProjectId
    stage: ProjectStage
    next_tool: NextTool
    counts: RecordCounts
    active_job: JobRunning | None
    active_job_elapsed_seconds: float | None
    latest_failed_job: JobFailed | None
    latest_render_url: str | None


@dataclass(frozen=True, slots=True)
class ScreeningCandidate:
    """Compact record projection served to Gemini during screening."""

    record_id: RecordId
    title: str
    year: int | None
    venue: str | None
    relevance_score: float | None
    abstract: str | None


@dataclass(frozen=True, slots=True)
class ScreeningDecisionInput:
    """Single screening judgment submitted by Gemini for atomic commit."""

    record_id: RecordId
    decision: ScreeningDecision
    reason_code: str | None = None
    note: str | None = None


__all__: tuple[str, ...] = (
    "DerivedProjectStatus",
    "JobFailed",
    "JobId",
    "JobRunning",
    "JobState",
    "JobSucceeded",
    "McpSidecarState",
    "NextTool",
    "ProjectArtifacts",
    "ProjectId",
    "ProjectSnapshot",
    "ProjectStage",
    "RecordCounts",
    "RecordId",
    "ScreeningCandidate",
    "ScreeningDecision",
    "ScreeningDecisionInput",
    "SyncConflict",
    "SyncFailed",
    "SyncOk",
    "SyncOutcome",
)
