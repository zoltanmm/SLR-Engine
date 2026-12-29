from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from slr_bridge.adapters.fs import is_valid_id, resolve_project_dir
from slr_bridge.domain import ProjectId, SyncOk

if TYPE_CHECKING:
    from pathlib import Path

    from slr_bridge.domain import SyncOutcome


@dataclass(frozen=True, slots=True)
class LocalStorageBackend:
    """Local-disk StorageBackend treating projects_root as the durable store."""

    projects_root: Path

    def project_dir(self, project_id: ProjectId) -> Path:
        """Return the validated local directory path for project_id."""
        return resolve_project_dir(self.projects_root, project_id)

    def list_projects(self) -> tuple[ProjectId, ...]:
        """List non-hidden, non-template project directories under projects_root."""
        if not self.projects_root.is_dir():
            return ()
        projects: list[ProjectId] = []
        for entry in sorted(self.projects_root.iterdir(), key=lambda path: path.name):
            if not entry.is_dir():
                continue
            if entry.name.startswith((".", "_")):
                continue
            if not is_valid_id(entry.name):
                continue
            projects.append(ProjectId(entry.name))
        return tuple(projects)

    def pull_project(self, project_id: ProjectId) -> SyncOutcome:
        """Validate project_id and succeed immediately for local-disk storage."""
        self.project_dir(project_id)
        return SyncOk(files_transferred=0)

    def push_project(self, project_id: ProjectId) -> SyncOutcome:
        """Validate project_id and succeed immediately for local-disk storage."""
        self.project_dir(project_id)
        return SyncOk(files_transferred=0)


__all__: tuple[str, ...] = ("LocalStorageBackend",)
