from __future__ import annotations

import os
import sys
import threading
import time
from typing import TYPE_CHECKING

import pytest

from slr_bridge.ports import CommandSpec, ProcessCompleted, ProcessTimedOut

if TYPE_CHECKING:
    from pathlib import Path

    from slr_bridge.ports import SubprocessRunner

pytestmark = [pytest.mark.bridge, pytest.mark.integration]


def _python_spec(
    code: str,
    cwd: Path,
    env_overrides: tuple[tuple[str, str], ...] = (),
) -> CommandSpec:
    return CommandSpec(
        argv=(sys.executable, "-c", code),
        cwd=cwd,
        env_overrides=env_overrides,
    )


# ---------- SubprocessRunner.run ----------


def test_run_captures_stdout_stderr_and_exit_code(
    tmp_path: Path,
    subprocess_runner: SubprocessRunner,
) -> None:
    spec = _python_spec(
        "import sys; print('hello out'); print('hello err', file=sys.stderr)",
        cwd=tmp_path,
    )

    outcome = subprocess_runner.run(spec, timeout_seconds=5.0)

    assert isinstance(outcome, ProcessCompleted)
    assert outcome.exit_code == 0
    assert "hello out" in outcome.stdout
    assert "hello err" in outcome.stderr


def test_run_returns_nonzero_exit_without_raising(
    tmp_path: Path,
    subprocess_runner: SubprocessRunner,
) -> None:
    spec = _python_spec(
        "import sys; print('bad input', file=sys.stderr); sys.exit(7)",
        cwd=tmp_path,
    )

    outcome = subprocess_runner.run(spec, timeout_seconds=5.0)

    assert isinstance(outcome, ProcessCompleted)
    assert outcome.exit_code == 7
    assert "bad input" in outcome.stderr


def test_run_respects_cwd_and_env_overrides_without_leaking(
    tmp_path: Path,
    subprocess_runner: SubprocessRunner,
) -> None:
    workdir = tmp_path / "workdir"
    workdir.mkdir()
    env_key = "SLR_BRIDGE_TEST_TOKEN"
    assert env_key not in os.environ

    spec = _python_spec(
        f"import os, pathlib; print(pathlib.Path.cwd()); print(os.environ['{env_key}'])",
        cwd=workdir,
        env_overrides=((env_key, "scoped-value"),),
    )

    outcome = subprocess_runner.run(spec, timeout_seconds=5.0)

    assert isinstance(outcome, ProcessCompleted)
    assert outcome.exit_code == 0
    lines = [line.strip() for line in outcome.stdout.splitlines() if line.strip()]
    assert lines == [str(workdir.resolve()), "scoped-value"]
    assert env_key not in os.environ


def test_run_returns_timed_out_when_exceeding_timeout(
    tmp_path: Path,
    subprocess_runner: SubprocessRunner,
) -> None:
    spec = _python_spec("import time; print('started', flush=True); time.sleep(5)", cwd=tmp_path)

    started = time.monotonic()
    outcome = subprocess_runner.run(spec, timeout_seconds=0.2)
    elapsed = time.monotonic() - started

    assert isinstance(outcome, ProcessTimedOut)
    assert outcome.elapsed_seconds >= 0.0
    assert elapsed < 3.0


# ---------- SubprocessRunner.spawn_background & BackgroundProcess ----------


def test_spawn_background_fast_path_completes_and_writes_log(
    tmp_path: Path,
    subprocess_runner: SubprocessRunner,
) -> None:
    log_path = tmp_path / "_mcp" / "jobs" / "fast.log"
    spec = _python_spec(
        "import sys; print('OpenAlex: 12 hits', flush=True); "
        "print('stderr line', file=sys.stderr, flush=True)",
        cwd=tmp_path,
    )

    process = subprocess_runner.spawn_background(spec, log_path)
    outcome = process.wait(timeout_seconds=5.0)

    assert process.pid > 0
    assert isinstance(outcome, ProcessCompleted)
    assert outcome.exit_code == 0
    assert log_path.exists()
    tail = process.read_log_tail(max_lines=10)
    assert "OpenAlex: 12 hits" in tail
    assert "stderr line" in tail


def test_spawn_background_wait_timeout_keeps_process_running_and_fires_on_exit(
    tmp_path: Path,
    subprocess_runner: SubprocessRunner,
) -> None:
    log_path = tmp_path / "_mcp" / "jobs" / "slow.log"
    spec = _python_spec(
        "import time; print('step 1', flush=True); time.sleep(0.5); print('step 2', flush=True)",
        cwd=tmp_path,
    )

    process = subprocess_runner.spawn_background(spec, log_path)
    first_outcome = process.wait(timeout_seconds=0.15)
    assert isinstance(first_outcome, ProcessTimedOut)

    done = threading.Event()
    observed: list[ProcessCompleted] = []

    def _on_exit(completed: ProcessCompleted) -> None:
        observed.append(completed)
        done.set()

    process.on_exit(_on_exit)

    assert done.wait(timeout=5.0)
    assert len(observed) == 1
    assert observed[0].exit_code == 0
    tail = process.read_log_tail(max_lines=10)
    assert "step 1" in tail
    assert "step 2" in tail


def test_spawn_background_on_exit_fires_immediately_when_already_exited(
    tmp_path: Path,
    subprocess_runner: SubprocessRunner,
) -> None:
    log_path = tmp_path / "_mcp" / "jobs" / "race.log"
    spec = _python_spec("import sys; sys.exit(3)", cwd=tmp_path)

    process = subprocess_runner.spawn_background(spec, log_path)
    first = process.wait(timeout_seconds=5.0)
    assert isinstance(first, ProcessCompleted)
    assert first.exit_code == 3

    done = threading.Event()
    observed: list[ProcessCompleted] = []

    def _on_exit(completed: ProcessCompleted) -> None:
        observed.append(completed)
        done.set()

    process.on_exit(_on_exit)

    assert done.wait(timeout=2.0)
    assert len(observed) == 1
    assert observed[0].exit_code == 3


def test_spawn_background_read_log_tail_limits_lines_and_handles_utf8(
    tmp_path: Path,
    subprocess_runner: SubprocessRunner,
) -> None:
    log_path = tmp_path / "_mcp" / "jobs" / "tail.log"
    spec = _python_spec(
        "for i in range(1, 21): print(f'line {i} árvíztűrő', flush=True)",
        cwd=tmp_path,
    )

    process = subprocess_runner.spawn_background(spec, log_path)
    outcome = process.wait(timeout_seconds=5.0)

    assert isinstance(outcome, ProcessCompleted)
    assert outcome.exit_code == 0

    tail = process.read_log_tail(max_lines=3)
    assert tail == (
        "line 18 árvíztűrő",
        "line 19 árvíztűrő",
        "line 20 árvíztűrő",
    )


def test_spawn_background_read_log_tail_empty_when_log_missing(
    tmp_path: Path,
    subprocess_runner: SubprocessRunner,
) -> None:
    log_path = tmp_path / "_mcp" / "jobs" / "missing.log"
    spec = _python_spec("pass", cwd=tmp_path)

    process = subprocess_runner.spawn_background(spec, log_path)
    outcome = process.wait(timeout_seconds=5.0)
    assert isinstance(outcome, ProcessCompleted)

    log_path.unlink(missing_ok=True)
    assert process.read_log_tail(max_lines=5) == ()


def test_spawn_background_respects_cwd_and_env_overrides(
    tmp_path: Path,
    subprocess_runner: SubprocessRunner,
) -> None:
    workdir = tmp_path / "bg_workdir"
    workdir.mkdir()
    log_path = tmp_path / "_mcp" / "jobs" / "env.log"
    env_key = "SLR_BRIDGE_BG_ENV"

    spec = _python_spec(
        f"import os, pathlib; print(pathlib.Path.cwd(), flush=True); "
        f"print(os.environ['{env_key}'], flush=True)",
        cwd=workdir,
        env_overrides=((env_key, "bg-secret"),),
    )

    process = subprocess_runner.spawn_background(spec, log_path)
    outcome = process.wait(timeout_seconds=5.0)

    assert isinstance(outcome, ProcessCompleted)
    assert outcome.exit_code == 0
    assert process.read_log_tail(max_lines=5) == (str(workdir.resolve()), "bg-secret")
    assert env_key not in os.environ
