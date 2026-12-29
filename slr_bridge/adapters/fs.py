from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, cast

from slr_bridge.domain import JobId, ProjectId

if TYPE_CHECKING:
    from collections.abc import Mapping

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def is_valid_id(value: str) -> bool:
    """Return True when value is a safe single path-segment identifier."""
    return bool(_SAFE_ID_RE.match(value))


def validate_project_id(project_id: ProjectId) -> str:
    """Validate and return a safe ProjectId path segment."""
    raw = str(project_id)
    if not is_valid_id(raw):
        msg = f"Invalid project_id: {raw!r}"
        raise ValueError(msg)
    return raw


def validate_job_id(job_id: JobId | str) -> JobId:
    """Validate and return a safe JobId path segment."""
    raw = str(job_id)
    if not is_valid_id(raw):
        msg = f"Invalid job_id: {raw!r}"
        raise ValueError(msg)
    return JobId(raw)


def _assert_contained(base: Path, *parts: str, label: str) -> Path:
    base_resolved = base.resolve()
    candidate_resolved = base_resolved.joinpath(*parts).resolve()
    try:
        candidate_resolved.relative_to(base_resolved)
    except ValueError as exc:
        msg = f"Invalid {label}: resolved path escapes {base_resolved}"
        raise ValueError(msg) from exc
    if candidate_resolved == base_resolved:
        msg = f"Invalid {label}: must reference a child under {base_resolved}"
        raise ValueError(msg)
    return candidate_resolved


def resolve_project_dir(projects_root: Path, project_id: ProjectId) -> Path:
    """Resolve and containment-check projects/<project_id>/."""
    validated = validate_project_id(project_id)
    _assert_contained(projects_root, validated, label="project_id")
    return projects_root / validated


def resolve_mcp_dir(projects_root: Path, project_id: ProjectId) -> Path:
    """Resolve and containment-check projects/<project_id>/_mcp/."""
    project_dir = resolve_project_dir(projects_root, project_id)
    _assert_contained(project_dir, "_mcp", label="_mcp directory")
    return project_dir / "_mcp"


def resolve_jobs_dir(projects_root: Path, project_id: ProjectId) -> Path:
    """Resolve and containment-check projects/<project_id>/_mcp/jobs/."""
    project_dir = resolve_project_dir(projects_root, project_id)
    _assert_contained(project_dir, "_mcp", "jobs", label="jobs directory")
    return project_dir / "_mcp" / "jobs"


def resolve_job_json_path(
    projects_root: Path,
    project_id: ProjectId,
    job_id: JobId,
) -> Path:
    """Resolve and containment-check projects/<project_id>/_mcp/jobs/<job_id>.json."""
    validated_job = validate_job_id(job_id)
    jobs_dir = resolve_jobs_dir(projects_root, project_id)
    _assert_contained(jobs_dir, f"{validated_job}.json", label="job_id")
    return jobs_dir / f"{validated_job}.json"


def resolve_state_json_path(projects_root: Path, project_id: ProjectId) -> Path:
    """Resolve and containment-check projects/<project_id>/_mcp/state.json."""
    project_dir = resolve_project_dir(projects_root, project_id)
    _assert_contained(project_dir, "_mcp", "state.json", label="state file")
    return project_dir / "_mcp" / "state.json"


def atomic_write_text(target: Path, content: str) -> None:
    """Write UTF-8 content via same-directory temp file, fsync, and os.replace."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
        raise


def as_json_object(value: object, context: str) -> dict[str, object]:
    """Narrow a decoded JSON value to a dict with string keys."""
    if not isinstance(value, dict):
        msg = f"{context} must be a JSON object"
        raise ValueError(msg)
    raw_map = cast("dict[object, object]", value)
    result: dict[str, object] = {}
    for key, item in raw_map.items():
        if not isinstance(key, str):
            msg = f"{context} keys must be strings"
            raise ValueError(msg)
        result[key] = item
    return result


def read_json_object(path: Path) -> dict[str, object]:
    """Read and parse a UTF-8 JSON object from disk."""
    text = path.read_text(encoding="utf-8")
    try:
        raw: object = json.loads(text)
    except json.JSONDecodeError as exc:
        msg = f"Invalid JSON in {path}: {exc}"
        raise ValueError(msg) from exc
    return as_json_object(raw, context=str(path))


def require_str(mapping: Mapping[str, object], key: str, context: str) -> str:
    """Extract a required string field from a parsed JSON object."""
    value = mapping.get(key)
    if not isinstance(value, str):
        msg = f"{context}.{key} must be a string"
        raise ValueError(msg)
    return value


def optional_str(mapping: Mapping[str, object], key: str, context: str) -> str | None:
    """Extract an optional string field from a parsed JSON object."""
    if key not in mapping or mapping[key] is None:
        return None
    value = mapping[key]
    if not isinstance(value, str):
        msg = f"{context}.{key} must be a string or null"
        raise ValueError(msg)
    return value


def require_int(mapping: Mapping[str, object], key: str, context: str) -> int:
    """Extract a required integer (excluding booleans) from a parsed JSON object."""
    value = mapping.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        msg = f"{context}.{key} must be an integer"
        raise ValueError(msg)
    return value


def optional_str_tuple(
    mapping: Mapping[str, object],
    key: str,
    context: str,
) -> tuple[str, ...]:
    """Extract an optional list of strings as an immutable tuple."""
    if key not in mapping or mapping[key] is None:
        return ()
    raw = mapping[key]
    if not isinstance(raw, list):
        msg = f"{context}.{key} must be a list of strings"
        raise ValueError(msg)
    items: list[str] = []
    for index, item in enumerate(cast("list[object]", raw)):
        if not isinstance(item, str):
            msg = f"{context}.{key}[{index}] must be a string"
            raise ValueError(msg)
        items.append(item)
    return tuple(items)


def format_utc_iso(value: datetime) -> str:
    """Serialize a datetime as an ISO-8601 UTC timestamp string."""
    utc_value = value.astimezone(UTC) if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return utc_value.isoformat()


def parse_iso_datetime(value: object, context: str) -> datetime:
    """Parse an ISO-8601 timestamp string that includes timezone information."""
    if not isinstance(value, str):
        msg = f"{context} must be an ISO-8601 timestamp string"
        raise ValueError(msg)
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        msg = f"{context} is not a valid ISO-8601 timestamp: {value!r}"
        raise ValueError(msg) from exc
    if parsed.tzinfo is None:
        msg = f"{context} must include a timezone offset: {value!r}"
        raise ValueError(msg)
    return parsed


def optional_iso_datetime(
    mapping: Mapping[str, object],
    key: str,
    context: str,
) -> datetime | None:
    """Extract an optional timezone-aware ISO-8601 timestamp from a JSON object."""
    if key not in mapping or mapping[key] is None:
        return None
    return parse_iso_datetime(mapping[key], f"{context}.{key}")


__all__: tuple[str, ...] = (
    "as_json_object",
    "atomic_write_text",
    "format_utc_iso",
    "is_valid_id",
    "optional_iso_datetime",
    "optional_str",
    "optional_str_tuple",
    "parse_iso_datetime",
    "read_json_object",
    "require_int",
    "require_str",
    "resolve_job_json_path",
    "resolve_jobs_dir",
    "resolve_mcp_dir",
    "resolve_project_dir",
    "resolve_state_json_path",
    "validate_job_id",
    "validate_project_id",
)
