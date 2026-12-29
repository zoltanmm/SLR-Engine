from __future__ import annotations

import contextlib
import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING

from slr_bridge.adapters.fs import (
    optional_iso_datetime,
    optional_str,
    read_json_object,
    resolve_project_dir,
    resolve_state_json_path,
)
from slr_bridge.domain import (
    McpSidecarState,
    ProjectArtifacts,
    ProjectSnapshot,
    RecordCounts,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from slr_bridge.domain import ProjectId
    from slr_bridge.ports import JobStore

_HARVESTED_SQL = "SELECT COUNT(*) FROM records WHERE COALESCE(from_seed, 0) = 0"

_TA_UNSCREENED_SQL = """
SELECT COUNT(*)
FROM records r
WHERE COALESCE(r.from_seed, 0) = 0
  AND NOT EXISTS (
      SELECT 1
      FROM screening s
      WHERE s.record_id = r.id AND s.pass = 'title_abstract'
  )
"""

_TA_DECISIONS_SQL = """
SELECT s.decision, COUNT(*)
FROM screening s
JOIN (
    SELECT record_id, MAX(id) AS max_id
    FROM screening
    WHERE pass = 'title_abstract'
    GROUP BY record_id
) latest ON latest.max_id = s.id
GROUP BY s.decision
"""

_DOWNLOADS_TOTAL_SQL = "SELECT COUNT(*) FROM downloads"

_FT_DOWNLOADED_SQL = "SELECT COUNT(DISTINCT record_id) FROM downloads WHERE status = 'success'"

_FT_DECISIONS_SQL = """
SELECT s.decision, COUNT(*)
FROM screening s
JOIN (
    SELECT record_id, MAX(id) AS max_id
    FROM screening
    WHERE pass = 'full_text'
    GROUP BY record_id
) latest ON latest.max_id = s.id
GROUP BY s.decision
"""

_FT_PENDING_SQL = """
SELECT COUNT(DISTINCT r.id)
FROM records r
JOIN (
    SELECT record_id, MAX(id) AS max_id
    FROM screening
    WHERE pass = 'title_abstract'
    GROUP BY record_id
) ta_latest ON ta_latest.record_id = r.id
JOIN screening s_ta ON s_ta.id = ta_latest.max_id AND s_ta.decision = 'include'
JOIN downloads d ON d.record_id = r.id AND d.status = 'success'
WHERE NOT EXISTS (
    SELECT 1
    FROM screening s_ft
    WHERE s_ft.record_id = r.id AND s_ft.pass = 'full_text'
)
"""


def parse_sidecar_state(payload: Mapping[str, object], *, context: str) -> McpSidecarState:
    """Parse a bridge-owned _mcp/state.json object into McpSidecarState."""
    return McpSidecarState(
        last_activity_at=optional_iso_datetime(payload, "last_activity_at", context),
        latest_render_url=optional_str(payload, "latest_render_url", context),
    )


def _has_content_files(directory: Path, *, skip_underscore: bool) -> bool:
    if not directory.is_dir():
        return False
    prefixes: tuple[str, ...] = (".", "_") if skip_underscore else (".",)
    return any(
        entry.is_file() and not entry.name.startswith(prefixes) for entry in directory.iterdir()
    )


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def _fetch_table_names(conn: sqlite3.Connection) -> frozenset[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    names: set[str] = set()
    for row in rows:
        raw: object = row[0]
        if isinstance(raw, str):
            names.add(raw)
    return frozenset(names)


def _fetch_count(conn: sqlite3.Connection, sql: str) -> int:
    row = conn.execute(sql).fetchone()
    if row is None:
        return 0
    raw: object = row[0]
    if isinstance(raw, bool) or not isinstance(raw, int):
        msg = f"Expected integer count from SQLite query, got {raw!r}"
        raise ValueError(msg)
    return raw


def _fetch_decision_counts(conn: sqlite3.Connection, sql: str) -> dict[str, int]:
    rows = conn.execute(sql).fetchall()
    counts: dict[str, int] = {}
    for row in rows:
        decision: object = row[0]
        count: object = row[1]
        if not isinstance(decision, str):
            continue
        if isinstance(count, bool) or not isinstance(count, int):
            msg = f"Expected integer decision count for {decision!r}, got {count!r}"
            raise ValueError(msg)
        counts[decision] = count
    return counts


def _read_db_projection(db_path: Path) -> tuple[RecordCounts, bool]:
    if not db_path.is_file():
        return RecordCounts(), False

    with contextlib.closing(_open_readonly(db_path)) as conn:
        tables = _fetch_table_names(conn)
        has_records = "records" in tables
        has_screening = "screening" in tables
        has_downloads = "downloads" in tables

        harvested = _fetch_count(conn, _HARVESTED_SQL) if has_records else 0
        ta_unscreened = (
            _fetch_count(conn, _TA_UNSCREENED_SQL) if has_records and has_screening else harvested
        )
        ta_decisions = _fetch_decision_counts(conn, _TA_DECISIONS_SQL) if has_screening else {}
        downloads_total = _fetch_count(conn, _DOWNLOADS_TOTAL_SQL) if has_downloads else 0
        ft_downloaded = _fetch_count(conn, _FT_DOWNLOADED_SQL) if has_downloads else 0
        ft_decisions = _fetch_decision_counts(conn, _FT_DECISIONS_SQL) if has_screening else {}
        ft_pending = (
            _fetch_count(conn, _FT_PENDING_SQL)
            if has_records and has_screening and has_downloads
            else 0
        )

    counts = RecordCounts(
        harvested=harvested,
        ta_unscreened=ta_unscreened,
        ta_included=ta_decisions.get("include", 0),
        ta_excluded=ta_decisions.get("exclude", 0),
        ta_unsure=ta_decisions.get("unsure", 0),
        ft_downloaded=ft_downloaded,
        ft_pending=ft_pending,
        ft_included=ft_decisions.get("include", 0),
        ft_excluded=ft_decisions.get("exclude", 0),
    )
    return counts, downloads_total > 0


@dataclass(frozen=True, slots=True)
class SqliteSnapshotReader:
    """Read-only SnapshotReader projecting SLR-Engine SQLite and _mcp sidecar state."""

    projects_root: Path
    job_store: JobStore

    def read_snapshot(self, project_id: ProjectId) -> ProjectSnapshot | None:
        """Read an immutable ProjectSnapshot without modifying project files."""
        project_dir = resolve_project_dir(self.projects_root, project_id)
        if not project_dir.is_dir():
            return None

        counts, has_oa_resolution = _read_db_projection(project_dir / "project.db")
        artifacts = ProjectArtifacts(
            has_project_yaml=(project_dir / "project.yaml").is_file(),
            has_seeds=_has_content_files(project_dir / "seeds", skip_underscore=True),
            has_queries=_has_content_files(project_dir / "queries", skip_underscore=True),
            has_oa_resolution=has_oa_resolution,
            has_exports=_has_content_files(project_dir / "exports", skip_underscore=False),
        )
        jobs = self.job_store.list_jobs(project_id)

        state_path = resolve_state_json_path(self.projects_root, project_id)
        sidecar = (
            parse_sidecar_state(read_json_object(state_path), context=str(state_path))
            if state_path.is_file()
            else McpSidecarState()
        )

        return ProjectSnapshot(
            project_id=project_id,
            artifacts=artifacts,
            counts=counts,
            jobs=jobs,
            sidecar=sidecar,
        )


__all__: tuple[str, ...] = (
    "SqliteSnapshotReader",
    "parse_sidecar_state",
)
