from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from slr_bridge.adapters import (
    FilesystemJobStore,
    LocalStorageBackend,
    LocalSubprocessRunner,
    SqliteSnapshotReader,
)

if TYPE_CHECKING:
    from pathlib import Path

    from slr_bridge.ports import (
        JobStore,
        SnapshotReader,
        StorageBackend,
        SubprocessRunner,
    )


def _projects_root(tmp_path: Path) -> Path:
    root = tmp_path / "projects"
    root.mkdir(parents=True, exist_ok=True)
    return root


@pytest.fixture
def storage_backend(tmp_path: Path) -> StorageBackend:
    """Return a LocalStorageBackend rooted at tmp_path / 'projects'."""
    return LocalStorageBackend(projects_root=_projects_root(tmp_path))


@pytest.fixture
def job_store(tmp_path: Path) -> JobStore:
    """Return a FilesystemJobStore rooted at tmp_path / 'projects'."""
    return FilesystemJobStore(projects_root=_projects_root(tmp_path))


@pytest.fixture
def snapshot_reader(tmp_path: Path, job_store: JobStore) -> SnapshotReader:
    """Return a SqliteSnapshotReader rooted at tmp_path / 'projects'."""
    return SqliteSnapshotReader(
        projects_root=_projects_root(tmp_path),
        job_store=job_store,
    )


@pytest.fixture
def subprocess_runner() -> SubprocessRunner:
    """Return a LocalSubprocessRunner."""
    return LocalSubprocessRunner()
