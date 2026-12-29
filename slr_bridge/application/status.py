from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, assert_never

from slr_bridge.application.types import (
    ProjectNotFound,
    ProjectStatusOk,
    ProjectStatusSyncError,
    WorkspaceStatus,
)
from slr_bridge.domain import (
    SyncConflict,
    SyncFailed,
    SyncOk,
    derive_project_status,
)

if TYPE_CHECKING:
    from slr_bridge.application.types import ProjectStatusOutcome
    from slr_bridge.domain import ProjectId
    from slr_bridge.ports import Clock, SnapshotReader, StorageBackend


@dataclass(frozen=True, slots=True)
class StatusService:
    """Application use case for deterministic project and workspace status inspection."""

    storage: StorageBackend
    snapshot_reader: SnapshotReader
    clock: Clock

    def get_project_status(self, project_id: ProjectId) -> ProjectStatusOutcome:
        """Pull latest project artifacts, read snapshot, and derive lifecycle status."""
        pull_outcome = self.storage.pull_project(project_id)
        match pull_outcome:
            case SyncOk():
                pass
            case SyncConflict() | SyncFailed():
                return ProjectStatusSyncError(project_id=project_id, sync=pull_outcome)
            case _:
                assert_never(pull_outcome)

        snapshot = self.snapshot_reader.read_snapshot(project_id)
        if snapshot is None:
            return ProjectNotFound(project_id=project_id)

        derived = derive_project_status(snapshot, now=self.clock.now_utc())
        return ProjectStatusOk(status=derived)

    def get_workspace_status(self) -> WorkspaceStatus:
        """Inspect status across every project currently listed by storage."""
        project_ids = self.storage.list_projects()
        outcomes = tuple(self.get_project_status(project_id) for project_id in project_ids)
        return WorkspaceStatus(
            projects=outcomes,
            observed_at=self.clock.now_utc(),
        )


__all__: tuple[str, ...] = ("StatusService",)
