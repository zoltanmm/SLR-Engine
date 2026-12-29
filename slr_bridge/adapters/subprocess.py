from __future__ import annotations

import os
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING

from slr_bridge.ports import ProcessCompleted, ProcessTimedOut

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from slr_bridge.ports import CommandSpec, ProcessOutcome


def _build_env(env_overrides: tuple[tuple[str, str], ...]) -> dict[str, str]:
    env = dict(os.environ)
    for key, value in env_overrides:
        env[key] = value
    return env


def _decode_timeout_output(data: str | bytes | None) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return data


def _tail_lines_from_text(text: str, max_lines: int = 15) -> tuple[str, ...]:
    if max_lines < 1:
        return ()
    lines = [line for line in text.splitlines() if line.strip()]
    return tuple(lines[-max_lines:])


def _read_log_tail_from_file(log_path: Path, max_lines: int = 15) -> tuple[str, ...]:
    if max_lines < 1 or not log_path.is_file():
        return ()
    tail: deque[str] = deque(maxlen=max_lines)
    try:
        with log_path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                cleaned = line.rstrip("\r\n")
                if cleaned.strip():
                    tail.append(cleaned)
    except FileNotFoundError:
        return ()
    return tuple(tail)


class LocalBackgroundProcess:
    """Thread-monitored handle to a subprocess streaming output into a log file."""

    def __init__(self, process: subprocess.Popen[bytes], log_path: Path) -> None:
        self._process = process
        self._log_path = log_path
        self._lock = threading.Lock()
        self._done = threading.Event()
        self._completed: ProcessCompleted | None = None
        self._callbacks: list[Callable[[ProcessCompleted], None]] = []
        self._watcher = threading.Thread(
            target=self._watch_exit,
            name=f"slr-bridge-watch-{process.pid}",
            daemon=True,
        )
        self._watcher.start()

    @property
    def pid(self) -> int:
        """Return the OS process identifier."""
        return self._process.pid

    def wait(self, timeout_seconds: float) -> ProcessOutcome:
        """Wait up to timeout_seconds for process exit without terminating it."""
        if timeout_seconds <= 0:
            msg = f"timeout_seconds must be positive, got {timeout_seconds}"
            raise ValueError(msg)
        started = time.monotonic()
        finished = self._done.wait(timeout=timeout_seconds)
        if not finished:
            elapsed = max(0.0, time.monotonic() - started)
            return ProcessTimedOut(
                elapsed_seconds=elapsed,
                stdout_tail=self.read_log_tail(),
            )
        with self._lock:
            if self._completed is None:
                msg = "Background process signaled exit without recording completion"
                raise RuntimeError(msg)
            return self._completed

    def on_exit(self, callback: Callable[[ProcessCompleted], None]) -> None:
        """Register a callback invoked once on exit (or immediately if already exited)."""
        completed_now: ProcessCompleted | None
        with self._lock:
            if self._completed is not None:
                completed_now = self._completed
            else:
                self._callbacks.append(callback)
                completed_now = None
        if completed_now is not None:
            callback(completed_now)

    def read_log_tail(self, max_lines: int = 15) -> tuple[str, ...]:
        """Read up to max_lines non-empty trailing lines from the process log file."""
        return _read_log_tail_from_file(self._log_path, max_lines)

    def _watch_exit(self) -> None:
        exit_code = self._process.wait()
        completed = ProcessCompleted(exit_code=exit_code, stdout="", stderr="")
        with self._lock:
            self._completed = completed
            pending = tuple(self._callbacks)
            self._callbacks.clear()
            self._done.set()
        for callback in pending:
            callback(completed)


@dataclass(frozen=True, slots=True)
class LocalSubprocessRunner:
    """SubprocessRunner executing SLR-Engine commands synchronously or in background."""

    def run(self, spec: CommandSpec, timeout_seconds: float) -> ProcessOutcome:
        """Execute spec synchronously, returning ProcessTimedOut if it exceeds timeout_seconds."""
        if timeout_seconds <= 0:
            msg = f"timeout_seconds must be positive, got {timeout_seconds}"
            raise ValueError(msg)
        started = time.monotonic()
        try:
            completed = subprocess.run(
                spec.argv,
                cwd=spec.cwd,
                env=_build_env(spec.env_overrides),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            elapsed = max(0.0, time.monotonic() - started)
            stdout_tail = _tail_lines_from_text(_decode_timeout_output(exc.stdout))
            stderr_tail = _tail_lines_from_text(_decode_timeout_output(exc.stderr))
            return ProcessTimedOut(
                elapsed_seconds=elapsed,
                stdout_tail=stdout_tail,
                stderr_tail=stderr_tail,
            )
        return ProcessCompleted(
            exit_code=completed.returncode,
            stdout=completed.stdout,
            stderr=completed.stderr,
        )

    def spawn_background(self, spec: CommandSpec, log_path: Path) -> LocalBackgroundProcess:
        """Spawn spec detached from pipes with stdout and stderr streamed into log_path."""
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("wb") as log_file:
            process = subprocess.Popen(
                spec.argv,
                cwd=spec.cwd,
                env=_build_env(spec.env_overrides),
                stdout=log_file,
                stderr=subprocess.STDOUT,
            )
        return LocalBackgroundProcess(process=process, log_path=log_path)


__all__: tuple[str, ...] = (
    "LocalBackgroundProcess",
    "LocalSubprocessRunner",
)
