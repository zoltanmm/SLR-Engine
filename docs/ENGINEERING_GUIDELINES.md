# Engineering Guidelines (`SLR-Engine` & `slr_bridge`)

These guidelines govern all new development on this repository (especially `slr_bridge/` and any supporting tooling). Existing upstream `slr_engine/` and `scripts/` code should remain untouched whenever possible to avoid fork drift; apply these rules strictly to all new modules and any code we introduce.

---

## 1. Strict Component Boundaries

Every module has a single, explicit responsibility and communicates across well-defined interfaces.

### 1.1 Unidirectional Dependency Graph
Dependencies flow strictly inward toward pure domain logic, never upward or sideways across layers:

```text
slr_bridge/server.py      (MCP Transport & OAuth Shell)
        │
        ▼
slr_bridge/application    (Use-case orchestration: jobs, sync coordination)
        │
        ▼
slr_bridge/domain         (Pure types, state derivation, batch projections)
        │
        ▼
slr_engine/ & scripts/    (Upstream engine — treated as an external dependency)
```

* **Zero reverse imports:** `domain` never imports from `application`, `storage`, `jobs`, or `server`. Upstream `slr_engine/` must never import from `slr_bridge/`.
* **Ports & Adapters (`Protocol`):** Define `typing.Protocol` interfaces for every external boundary (e.g., `StorageBackend`, `SubprocessRunner`, `Clock`). Application code depends only on the `Protocol`, never on concrete SDKs (GCS, boto3, FastMCP, `subprocess`).
* **No framework leakage:** FastMCP `Context`, HTTP request objects, cloud SDK blobs, and raw `subprocess.CompletedProcess` objects must not cross out of their adapter module. Convert them into domain types immediately at the boundary.
* **Explicit public APIs:** Define `__all__` in each module. Callers must only import exported symbols—never reach into `_private` functions or attributes of another component.
* **Filesystem ownership boundary:**
  * `SLR-Engine` owns `projects/<id>/` domain files (`project.yaml`, `seeds/`, `queries/`, store DB, `exports/`).
  * `slr_bridge` owns **only** `projects/<id>/_mcp/` and never mutates `SLR-Engine` internal files directly (all domain mutations go through `SLR-Engine`'s scripts or public store APIs).

---

## 2. Type-Driven Development

Design data shapes and function signatures first. Let the static type checker prove invariants before writing runtime logic.

### 2.1 Make Illegal States Unrepresentable
* **Domain primitives (`NewType`):** Distinguish bare strings that represent different concepts (`ProjectId`, `RecordId`, `JobId`) so arguments cannot be accidentally swapped.
* **Closed sets (`StrEnum` / `Literal`):** Model stages, statuses, and screening decisions as `StrEnum` or `Literal` types—never raw strings.
* **Discriminated unions for state variants:** Instead of a single bloated struct with many `Optional` fields, model distinct states as separate frozen types combined in a union:
  ```python
  @dataclass(frozen=True, slots=True)
  class JobRunning:
      kind: Literal["running"] = "running"
      job_id: JobId
      started_at: datetime
      log_tail: tuple[str, ...]

  @dataclass(frozen=True, slots=True)
  class JobFinished:
      kind: Literal["finished"] = "finished"
      job_id: JobId
      exit_code: int
      summary: str

  JobState = JobRunning | JobFinished
  ```
* **Exhaustiveness checking:** Branch on unions and enums with `match` and terminate the fallback arm with `typing.assert_never(x)` so adding a new variant produces a static type error everywhere it is unhandled.

### 2.2 Parse, Don't Validate
* Parse untrusted boundary data (MCP arguments, `project.yaml`, `_mcp/jobs/*.json`, script stdout) **once** at the entry point into strict typed models (Pydantic v2 `BaseModel` with `ConfigDict(frozen=True, extra="forbid")` or validated frozen dataclasses).
* Inside the core, accept only parsed domain types. **Never pass `dict[str, Any]`** between internal functions.

### 2.3 Explicit Error & Outcome Modeling
* Prefer typed outcome unions (e.g., `SyncResult = SyncOk | SyncConflict | SyncFailed`) for expected failure modes instead of returning `None`, boolean flags, or raising generic exceptions.
* Reserve exceptions for truly unrecoverable infrastructure/programmer errors, and catch/translate them at the outermost boundary (`server.py`).

### 2.4 Static Checking Standards
* Use Python 3.11+ typing syntax (`X | Y`, `tuple[...]`, `Mapping[...]`, `from __future__ import annotations`).
* Every function, method, and fixture must have complete parameter and return annotations.
* **No `Any`** in domain or application code. If an untyped third-party library requires a boundary cast, isolate it in the adapter, narrow immediately, and document why.
* All new code must pass strict static checking (`mypy --strict` or `pyright` in `strict` mode) and `ruff check`.

---

## 3. Functional Paradigms & Immutability

Default to pure functions and immutable values. Confine side effects and mutation to the thinnest possible outer shell.

### 3.1 Functional Core, Imperative Shell
* **Pure core:** Status derivation (`derive_project_status(snapshot)`), screening batch projection, PRISMA/sanity report formatting, and path resolution must be pure functions:
  * Deterministic: same inputs always produce the exact same output.
  * No hidden I/O: never read the filesystem, environment variables, or system clock inside pure logic—pass `ProjectSnapshot`, `BridgeConfig`, and `now: datetime` explicitly as parameters.
* **Thin imperative shell:** Only adapter modules (`storage.py`, `jobs.py`, `server.py`) perform disk I/O, spawn subprocesses, read `os.environ`, or call `datetime.now(UTC)`.

### 3.2 Immutability by Default
* **Frozen records:** Every domain model and DTO must be immutable (`@dataclass(frozen=True, slots=True)` or Pydantic `ConfigDict(frozen=True)`).
* **Immutable collections:**
  * Prefer `tuple[T, ...]` over `list[T]`, `frozenset[T]` over `set[T]`, and `Mapping[K, V]` (or `MappingProxyType`) over `dict[K, V]` in function signatures and dataclass fields.
  * Never mutate a parameter passed into a function. Return a new object via `dataclasses.replace(...)`, comprehensions, or constructor calls.
* **No mutable global or session state:**
  * Do not store mutable caches, active-project pointers, or job maps in module globals or in-memory server state.
  * Derive current state deterministically from the persisted snapshot on every request.

### 3.3 Atomic, Contained Side Effects
* When the imperative shell writes bridge files (`_mcp/state.json`, `_mcp/jobs/<id>.json`, temporary decision JSONLs), write to a temp file in the same directory and swap atomically with `os.replace(...)` so crashes never leave partial or corrupted files.
* Keep I/O orchestration pipelines flat and readable: **Load snapshot → Pure transform → Persist result**.

---

## 4. Testing & Verification

* **Pure core tests:** Test `domain` functions directly with constructed immutable inputs—no mocks, no `monkeypatch`, no temporary directories, and no network calls.
* **Boundary tests:** Test `application` orchestration against lightweight in-memory `Protocol` fakes (e.g., `FakeStorage`, `FakeRunner`, fixed `Clock`). Test real filesystem/subprocess adapters with `pytest`'s `tmp_path` fixture.
* **Definition of Done for any PR/commit:**
  1. Strict type check passes with zero errors (`mypy --strict` / `pyright`).
  2. Linter/formatter passes (`ruff check`).
  3. Unit and boundary tests pass (`pytest`).
  4. No boundary violations (no upward imports, no `dict[str, Any]` across modules, no mutable domain structs).
