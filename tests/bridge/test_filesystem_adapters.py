from __future__ import annotations

import json
import os
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from slr_bridge.domain import (
    JobFailed,
    JobId,
    JobRunning,
    JobSucceeded,
    ProjectId,
    ProjectStage,
    SyncOk,
    derive_project_status,
)
from slr_engine.store import ProjectPaths, connect, init_project

if TYPE_CHECKING:
    from pathlib import Path

    from slr_bridge.ports import JobStore, SnapshotReader, StorageBackend

pytestmark = [pytest.mark.bridge, pytest.mark.integration]

BASE_TIME = datetime(2026, 12, 29, 16, 0, 0, tzinfo=UTC)
PROJECT_ID = ProjectId("alpha-review")
OTHER_PROJECT_ID = ProjectId("beta-review")


def _projects_root(tmp_path: Path) -> Path:
    root = tmp_path / "projects"
    root.mkdir(parents=True, exist_ok=True)
    return root


# ---------- StorageBackend ----------


def test_storage_project_dir_and_list_projects(
    tmp_path: Path,
    storage_backend: StorageBackend,
) -> None:
    root = _projects_root(tmp_path)
    assert storage_backend.list_projects() == ()

    (root / str(PROJECT_ID)).mkdir()
    (root / str(OTHER_PROJECT_ID)).mkdir()
    (root / ".hidden").mkdir()
    (root / "_demo").mkdir()
    (root / "README.md").write_text("ignore files\n", encoding="utf-8")

    assert storage_backend.project_dir(PROJECT_ID) == root / str(PROJECT_ID)
    listed = storage_backend.list_projects()
    assert listed == (PROJECT_ID, OTHER_PROJECT_ID)
    assert ".hidden" not in listed
    assert "_demo" not in listed


def test_storage_local_pull_and_push_succeed_without_mutating_files(
    tmp_path: Path,
    storage_backend: StorageBackend,
) -> None:
    root = _projects_root(tmp_path)
    project_dir = root / str(PROJECT_ID)
    project_dir.mkdir()
    marker = project_dir / "project.yaml"
    marker.write_text("project_id: alpha-review\ntopic: testing\n", encoding="utf-8")

    pull_outcome = storage_backend.pull_project(PROJECT_ID)
    push_outcome = storage_backend.push_project(PROJECT_ID)

    assert isinstance(pull_outcome, SyncOk)
    assert isinstance(push_outcome, SyncOk)
    assert marker.read_text(encoding="utf-8") == "project_id: alpha-review\ntopic: testing\n"


@pytest.mark.parametrize("unsafe_id", ["../escape", "nested/id", "..", "."])
def test_storage_rejects_path_traversal_project_ids(
    storage_backend: StorageBackend,
    unsafe_id: str,
) -> None:
    with pytest.raises(ValueError, match=r"(?i)(project|path|invalid|traversal|escape)"):
        storage_backend.project_dir(ProjectId(unsafe_id))


# ---------- JobStore ----------


def test_job_store_missing_directory_and_job_return_empty(
    job_store: JobStore,
) -> None:
    assert job_store.list_jobs(PROJECT_ID) == ()
    assert job_store.read_job(PROJECT_ID, JobId("missing_20261229_160000")) is None


@pytest.mark.parametrize(
    "job",
    [
        JobRunning(
            job_id=JobId("search_20261229_160000"),
            script="02_search_open.py",
            started_at=BASE_TIME,
            log_tail=("OpenAlex: 42 hits", "Crossref: 19 hits"),
        ),
        JobSucceeded(
            job_id=JobId("search_20261229_160100"),
            script="02_search_open.py",
            started_at=BASE_TIME,
            finished_at=BASE_TIME + timedelta(seconds=12),
            summary="Harvested 61 records",
            log_tail=("Harvested 61 records",),
        ),
        JobFailed(
            job_id=JobId("download_20261229_160200"),
            script="06_download.py",
            started_at=BASE_TIME,
            finished_at=BASE_TIME + timedelta(seconds=5),
            exit_code=2,
            error="HTTP 503",
            log_tail=("Retrying...", "HTTP 503"),
        ),
    ],
)
def test_job_store_round_trips_all_job_variants(
    job_store: JobStore,
    job: JobRunning | JobSucceeded | JobFailed,
) -> None:
    job_store.write_job(PROJECT_ID, job)

    loaded = job_store.read_job(PROJECT_ID, job.job_id)

    assert loaded == job


def test_job_store_overwrites_atomically_and_stays_inside_mcp_jobs(
    tmp_path: Path,
    job_store: JobStore,
) -> None:
    root = _projects_root(tmp_path)
    project_dir = root / str(PROJECT_ID)
    project_dir.mkdir()
    job_id = JobId("search_20261229_160000")

    running = JobRunning(job_id=job_id, script="02_search_open.py", started_at=BASE_TIME)
    succeeded = JobSucceeded(
        job_id=job_id,
        script="02_search_open.py",
        started_at=BASE_TIME,
        finished_at=BASE_TIME + timedelta(seconds=8),
        summary="Done",
        log_tail=("Done",),
    )

    job_store.write_job(PROJECT_ID, running)
    jobs_dir = project_dir / "_mcp" / "jobs"
    (jobs_dir / f"{job_id}.log").write_text("OpenAlex: 10 hits\n", encoding="utf-8")

    job_store.write_job(PROJECT_ID, succeeded)

    assert job_store.list_jobs(PROJECT_ID) == (succeeded,)
    assert sorted(p.name for p in jobs_dir.iterdir()) == [
        f"{job_id}.json",
        f"{job_id}.log",
    ]
    assert [p.name for p in project_dir.iterdir()] == ["_mcp"]


def test_job_store_preserves_previous_file_when_os_replace_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    job_store: JobStore,
) -> None:
    _projects_root(tmp_path)
    job_id = JobId("search_20261229_160000")
    running = JobRunning(job_id=job_id, script="02_search_open.py", started_at=BASE_TIME)
    failed = JobFailed(
        job_id=job_id,
        script="02_search_open.py",
        started_at=BASE_TIME,
        finished_at=BASE_TIME + timedelta(seconds=3),
        exit_code=1,
        error="boom",
    )
    job_store.write_job(PROJECT_ID, running)

    def _failing_replace(
        _src: str | os.PathLike[str],
        _dst: str | os.PathLike[str],
    ) -> None:
        msg = "simulated rename failure"
        raise OSError(msg)

    monkeypatch.setattr(os, "replace", _failing_replace)
    with pytest.raises(OSError, match="simulated rename failure"):
        job_store.write_job(PROJECT_ID, failed)

    monkeypatch.undo()
    assert job_store.read_job(PROJECT_ID, job_id) == running


def test_job_store_rejects_corrupt_json_and_path_traversal(
    tmp_path: Path,
    job_store: JobStore,
) -> None:
    root = _projects_root(tmp_path)
    jobs_dir = root / str(PROJECT_ID) / "_mcp" / "jobs"
    jobs_dir.mkdir(parents=True)
    corrupt_id = JobId("broken_20261229_160000")
    (jobs_dir / f"{corrupt_id}.json").write_text("{not valid json", encoding="utf-8")

    with pytest.raises(ValueError, match=r".+"):
        job_store.read_job(PROJECT_ID, corrupt_id)

    with pytest.raises(ValueError, match=r"(?i)(job|path|invalid|traversal|escape)"):
        job_store.read_job(PROJECT_ID, JobId("../escape"))


# ---------- SnapshotReader ----------


def test_snapshot_reader_returns_none_for_missing_project(
    snapshot_reader: SnapshotReader,
) -> None:
    assert snapshot_reader.read_snapshot(ProjectId("does-not-exist")) is None


def test_snapshot_reader_reports_artifact_flags_before_search(
    tmp_path: Path,
    snapshot_reader: SnapshotReader,
) -> None:
    root = _projects_root(tmp_path)
    project_dir = init_project(root, str(PROJECT_ID), topic="llm testing")
    paths = ProjectPaths(project_dir)

    initial = snapshot_reader.read_snapshot(PROJECT_ID)
    assert initial is not None
    assert initial.artifacts.has_project_yaml is True
    assert initial.artifacts.has_seeds is False
    assert initial.artifacts.has_queries is False
    assert initial.artifacts.has_oa_resolution is False
    assert initial.counts.harvested == 0
    assert derive_project_status(initial, now=BASE_TIME).stage is ProjectStage.INIT

    (paths.root / "seeds" / "seed_001.json").write_text(
        json.dumps({"title": "Seed Paper", "abstract": "Context."}),
        encoding="utf-8",
    )
    after_seed = snapshot_reader.read_snapshot(PROJECT_ID)
    assert after_seed is not None
    assert after_seed.artifacts.has_seeds is True
    assert after_seed.artifacts.has_queries is False
    assert derive_project_status(after_seed, now=BASE_TIME).stage is ProjectStage.PROTOCOL_DRAFT

    (paths.root / "queries" / "openalex.txt").write_text("software testing\n", encoding="utf-8")
    after_query = snapshot_reader.read_snapshot(PROJECT_ID)
    assert after_query is not None
    assert after_query.artifacts.has_queries is True
    assert derive_project_status(after_query, now=BASE_TIME).stage is ProjectStage.READY_TO_SEARCH


def test_snapshot_reader_reads_real_sqlite_counts_sidecar_and_jobs_readonly(
    tmp_path: Path,
    job_store: JobStore,
    snapshot_reader: SnapshotReader,
) -> None:
    root = _projects_root(tmp_path)
    project_dir = init_project(root, str(PROJECT_ID), topic="mcp bridge")
    paths = ProjectPaths(project_dir)
    (paths.root / "seeds" / "seed_001.json").write_text(
        json.dumps({"title": "Seed Paper", "abstract": "Context."}),
        encoding="utf-8",
    )
    (paths.root / "queries" / "openalex.txt").write_text("mcp bridge\n", encoding="utf-8")

    with connect(paths.db) as conn:
        for rid in (1, 2, 3, 4):
            conn.execute(
                "INSERT INTO records (id, canonical_id, title, title_norm) VALUES (?, ?, ?, ?)",
                (rid, f"rec_{rid:06d}", f"Paper {rid}", f"paper {rid}"),
            )
        conn.execute(
            "INSERT INTO records (id, canonical_id, title, title_norm, from_seed) "
            "VALUES (5, 'rec_000005', 'Seed Paper', 'seed paper', 1)",
        )
        conn.executemany(
            "INSERT INTO screening (record_id, pass, decision, decided_by) VALUES (?, ?, ?, ?)",
            [
                (1, "title_abstract", "include", "agent"),
                (2, "title_abstract", "include", "agent"),
                (3, "title_abstract", "exclude", "agent"),
                (4, "title_abstract", "unsure", "agent"),
                (1, "full_text", "include", "agent"),
            ],
        )
        conn.executemany(
            "INSERT INTO downloads (record_id, resolver_source, url, status, file_path) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (1, "openalex", "https://example.org/1.pdf", "success", "data/fulltext/1.pdf"),
                (2, "arxiv", "https://arxiv.org/pdf/2.pdf", "success", "data/fulltext/2.pdf"),
            ],
        )

    mcp_dir = project_dir / "_mcp"
    mcp_dir.mkdir(parents=True, exist_ok=True)
    render_url = "https://reports.example/alpha-review/prisma.html"
    (mcp_dir / "state.json").write_text(
        json.dumps(
            {
                "last_activity_at": BASE_TIME.isoformat(),
                "latest_render_url": render_url,
            },
        ),
        encoding="utf-8",
    )
    active_job = JobRunning(
        job_id=JobId("download_20261229_155900"),
        script="06_download.py",
        started_at=BASE_TIME - timedelta(seconds=60),
        log_tail=("OK rec_000001.pdf",),
    )
    job_store.write_job(PROJECT_ID, active_job)
    (mcp_dir / "jobs" / f"{active_job.job_id}.log").write_text(
        "OK rec_000001.pdf\n",
        encoding="utf-8",
    )

    files_before = set(project_dir.rglob("*"))
    db_bytes_before = paths.db.read_bytes()

    snapshot = snapshot_reader.read_snapshot(PROJECT_ID)

    assert snapshot is not None
    assert snapshot.project_id == PROJECT_ID
    assert snapshot.artifacts.has_oa_resolution is True
    assert snapshot.counts.harvested == 4
    assert snapshot.counts.ta_unscreened == 0
    assert snapshot.counts.ta_included == 2
    assert snapshot.counts.ta_excluded == 1
    assert snapshot.counts.ta_unsure == 1
    assert snapshot.counts.ft_downloaded == 2
    assert snapshot.counts.ft_included == 1
    assert snapshot.counts.ft_excluded == 0
    assert snapshot.counts.ft_pending == 1
    assert snapshot.jobs == (active_job,)
    assert snapshot.sidecar.latest_render_url == render_url
    assert snapshot.sidecar.last_activity_at == BASE_TIME

    assert paths.db.read_bytes() == db_bytes_before
    assert set(project_dir.rglob("*")) == files_before

    derived = derive_project_status(snapshot, now=BASE_TIME)
    assert derived.stage is ProjectStage.RUNNING_JOB
    assert derived.active_job_elapsed_seconds == pytest.approx(60.0)


def test_snapshot_reader_handles_missing_optional_db_gracefully(
    tmp_path: Path,
    snapshot_reader: SnapshotReader,
) -> None:
    root = _projects_root(tmp_path)
    project_dir = root / str(PROJECT_ID)
    project_dir.mkdir()
    (project_dir / "project.yaml").write_text(
        "project_id: alpha-review\ntopic: empty\n",
        encoding="utf-8",
    )

    snapshot = snapshot_reader.read_snapshot(PROJECT_ID)

    assert snapshot is not None
    assert snapshot.artifacts.has_project_yaml is True
    assert snapshot.counts.harvested == 0
    assert snapshot.jobs == ()
    assert snapshot.sidecar.latest_render_url is None


def test_snapshot_reader_rejects_corrupt_sqlite_db(
    tmp_path: Path,
    snapshot_reader: SnapshotReader,
) -> None:
    root = _projects_root(tmp_path)
    project_dir = init_project(root, str(PROJECT_ID), topic="corrupt db test")
    paths = ProjectPaths(project_dir)
    paths.db.write_bytes(b"not a valid sqlite database")

    with pytest.raises(sqlite3.DatabaseError, match=r".+"):
        snapshot_reader.read_snapshot(PROJECT_ID)
