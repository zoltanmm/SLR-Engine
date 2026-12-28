# Gemini MCP Bridge Architecture (`SLR-Engine`)

## 1. Overview & Goals

This document defines the architecture for exposing `SLR-Engine` to **Gemini (Desktop & iOS)** via a native **Streamable HTTP MCP server** added as a Gemini Custom App.

### Primary Goals
* **Cross-device interactive workflows:** Drive the full `SLR-Engine` pipeline (`scripts/00`–`09` + custom report rendering) conversationally from Gemini on both desktop and iOS.
* **Zero fork drift on core engine:** Wrap existing `SLR-Engine` scripts and `slr_engine/` modules without altering their on-disk formats or breaking local CLI usage.
* **Near-zero operating cost (~$0/month):** Scale-to-zero compute and free-tier object storage suited for a few review sessions per month.
* **Low token overhead:** Keep raw API payloads, PDFs, and full-text corpora on the server; return only compact structured summaries, batches, and clickable report URLs to Gemini.
* **Single-user security:** Authenticate Gemini via OAuth 2.0 and isolate all API credentials (LLM, academic APIs, storage) server-side.

---

## 2. High-Level Architecture

```text
[Gemini Desktop / iOS + Custom Gem]
        │
        │  Streamable HTTP (MCP over HTTPS + OAuth 2.0)
        ▼
[FastMCP Bridge Server]  (Cloud Run or Local + Cloudflare Tunnel)
   ├── Tool Layer (slr_*)
   ├── Derived State Inspector (reads SLR-Engine artifacts + _mcp/)
   ├── Subprocess / Async Job Runner (scripts/00–09 + custom renderer)
   └── Sync Adapter (GCS / R2 <-> local /tmp/projects/<id>)
        │
        ├──► [Private Object Storage (GCS or Cloudflare R2)]
        │       └── projects/<project_id>/  (persistent state & PDFs)
        │
        └──► [Report Hosting (Cloudflare R2 + Access, or GCS Signed URL)]
                └── Rendered HTML / Catch-Up Guide for human reading
```

### Runtime Topologies
| Environment | Compute | State Storage | Use Case |
| :--- | :--- | :--- | :--- |
| **Prototype / Local** | Local devcontainer + `cloudflared` tunnel | Local disk (`projects/`) | Fast iteration & iOS testing with zero cloud setup |
| **Production (~$0/mo)** | Google Cloud Run (`--min-instances=0`) | Private GCS bucket (or R2) synced to `/tmp` | Always-available remote execution with laptop closed |

---

## 3. Authentication & Security

* **Client-to-Server Auth (OAuth 2.0):** Gemini Custom Apps require OAuth 2.0 for remote MCP servers. Use FastMCP's OAuth proxy/provider backed by a single-user GitHub or Google OAuth app (allowlisting only the owner's account ID/email), or static OAuth Client ID/Secret configured in Gemini's Custom App advanced settings.
* **Secret Isolation:** Academic database keys, Unpaywall email, LLM API keys (`04c_llm_screen.py` / `07c_llm_fulltext.py`), and storage credentials live strictly in server environment variables / Cloud Run Secret Manager—never in prompts or MCP tool arguments.
* **Tool Safety Annotations:**
  * Read/inspection tools (`slr_status`, `slr_screen_batch`, `slr_read_paper`) declare `readOnlyHint: true` for frictionless execution.
  * State-mutating or network-heavy tools (`slr_run_search`, `slr_screen_commit`, `slr_fetch_fulltext`, `slr_export_and_render`) declare `readOnlyHint: false` so Gemini prompts for confirmation where appropriate.

---

## 4. MCP Tool Surface

Tools are intentionally coarse-grained to minimize round-trips and keep chat context clean.

| MCP Tool | Wraps | Mode | Returns to Gemini |
| :--- | :--- | :--- | :--- |
| `slr_status(project_id?)` | Inspects `projects/` + `_mcp/jobs/` | Sync (`readOnly`) | Active projects, derived stage, counts, active job status, `next_step` |
| `slr_init_and_seeds(...)` | `00_init_project.py`, `00b_read_seeds.py`, `00c_extract_vocabulary.py` | Sync (`write`) | Seed metadata, parse warnings, KeyBERT vocabulary candidates |
| `slr_save_protocol(...)` | Writes `project.yaml` + `01_generate_queries.py` | Sync (`write`) | Validation status and generated per-source query files |
| `slr_run_search(project_id)` | `02_search_open.py` + `03_dedup.py` | Async-capable (`write`) | Post-search sanity report (hits/source, dedup totals, failures) |
| `slr_screen_batch(project_id, n, sort)` | `04_screen_prep.py` | Sync (`readOnly`) | Compact JSON array of `{record_id, title, year, venue, score, abstract}` |
| `slr_screen_commit(project_id, decisions)` | `04b_screen_commit.py` | Sync (`write`) | Updated screening counts and remaining queue size |
| `slr_screen_bulk(project_id)` | `04c_llm_screen.py` | Async-capable (`write`) | Summary counts + borderline/`unsure` records only |
| `slr_fetch_fulltext(project_id)` | `05_resolve_oa.py`, `06_download.py`, `07_fulltext_prep.py` | Async-capable (`write`) | Download counts, `not_downloaded` summary, full-text excerpts |
| `slr_read_paper(project_id, record_id, max_chars)` | Reads extracted Markdown on disk | Sync (`readOnly`) | Bounded text slice for borderline full-text inspection |
| `slr_fulltext_commit(project_id, decisions)` | `07b_fulltext_commit.py` | Sync (`write`) | Final inclusion/exclusion counts |
| `slr_export_and_render(project_id, opts)` | `09_export.py` + custom renderer | Sync (`write`) | PRISMA summary + clickable URL to rendered report |

---

## 5. Project State, Derived Status & Persistence

### 5.1 On-Disk Layout
The MCP server holds **no durable state in RAM**. `SLR-Engine`'s project directory remains the single source of truth; bridge-specific metadata lives in a small `_mcp/` sidecar directory per project:

```text
projects/
└── <project_id>/
    ├── project.yaml          # Owned by SLR-Engine
    ├── seeds/                # Owned by SLR-Engine
    ├── queries/              # Owned by SLR-Engine
    ├── ...                   # Owned by SLR-Engine (store DB, raw hits, fulltext, exports)
    └── _mcp/                 # Owned by MCP Bridge
        ├── state.json        # Last activity timestamp, latest render URL
        ├── pending_batch.json# Last served screening batch (diagnostic)
        ├── jobs/
        │   └── <job_id>.json # Async subprocess status, exit code, log tail, summary
        └── renders/          # Custom-rendered HTML/MD artifacts before upload
```

### 5.2 Deterministic Status Derivation
Never persist a mutable `current_stage` flag that can drift from disk. `slr_status(project_id)` derives stage on every call:

1. If any file in `_mcp/jobs/` has `status == "running"`, return `RUNNING_JOB` with `job_id`, elapsed time, and the last ~15 lines of stdout/stderr.
2. Otherwise inspect `SLR-Engine` artifacts and store counts:
   * Missing `project.yaml` or seeds → `INIT`
   * Seeds present, no `queries/` → `PROTOCOL_DRAFT`
   * Queries present, 0 harvested records → `READY_TO_SEARCH`
   * Unscreened title/abstract records > 0 → `SCREENING_TA`
   * TA includes > 0, OA resolution/downloads incomplete → `READY_FOR_FULLTEXT`
   * Downloaded full texts pending decision > 0 → `SCREENING_FT`
   * All decisions committed → `READY_TO_EXPORT`

### 5.3 Cloud Run & SQLite Persistence Constraint
> **Important:** Do **not** run SQLite directly over a Cloud Run GCS FUSE volume mount. GCS FUSE does not provide reliable POSIX byte-range locking (`flock`/`fcntl`), risking database corruption across container lifecycles.

**Safe Cloud Run Sync Pattern:**
1. Store each project under `gs://<bucket>/projects/<project_id>/` (or an R2 prefix).
2. On tool invocation (or cold start), sync `projects/<project_id>/` to local ephemeral disk (`/tmp/projects/<project_id>/`).
3. Execute `SLR-Engine` scripts natively against local disk.
4. On write completion, sync modified files back to GCS/R2 using object generation checks (optimistic concurrency) to prevent clobbering.
5. In local / VPS mode, skip the sync adapter and point `DATA_DIR` directly at local disk.

---

## 6. Async Job Execution Model

Remote MCP HTTP tool calls typically enforce a ~30–60s client timeout, whereas `02_search_open.py`, `04c_llm_screen.py`, and `06_download.py` can take several minutes.

### Execution Flow
1. Spawn the target script as a subprocess writing stdout/stderr to a log file and updating `_mcp/jobs/<job_id>.json`:
   ```json
   {
     "job_id": "search_20261228_1705",
     "script": "02_search_open.py",
     "status": "running",
     "started_at": "2026-12-28T17:05:12Z",
     "finished_at": null,
     "exit_code": null,
     "log_tail": ["OpenAlex: 142 hits", "Crossref: 89 hits"],
     "result_summary": null
   }
   ```
2. The tool handler waits up to **15–20 seconds** for completion.
3. **Fast path:** If the script finishes within the window, sync state and return `result_summary` immediately.
4. **Async path:** If still running, return `{"status": "running", "job_id": "...", "hint": "Call slr_status to check progress"}`. Gemini checks progress on the next user turn.
5. **Cloud Run configuration:** Enable `--no-cpu-throttling` so background threads continue executing after the HTTP response returns (or dispatch multi-minute harvests to Cloud Run Jobs if sessions regularly exceed a few minutes).

---

## 7. Intermediate Data & Context Discipline

* **Screening batches:** `slr_screen_batch` returns only the minimal fields required for inclusion/exclusion judgments. `slr_screen_commit` writes decisions to a temporary JSONL and invokes `04b_screen_commit.py`. Because commits are atomic per batch, a dropped mobile session never leaves partial state—re-calling `slr_screen_batch` simply serves uncommitted records.
* **Full-text review:** Full-text Markdown stays on disk. Bulk prep returns bounded excerpts; `slr_read_paper` fetches targeted slices on demand for borderline records.
* **Human-readable deliverables:** `slr_export_and_render` uploads custom-rendered HTML/Markdown reports to a private Cloudflare R2 bucket behind Cloudflare Access (or generates a time-limited GCS signed URL) and returns the clickable link in the tool output.

---

## 8. Custom Gem Pairing

Pair the MCP server with a dedicated **Custom Gem** containing a streamlined adaptation of `skills/slr-engine/SKILL.md`:
* Maps each workflow phase to the corresponding `slr_*` MCP tool instead of shell commands.
* Instructs Gemini to call `slr_status()` at the start of every new session to rehydrate project context in one turn.
* Enforces human-in-the-loop checkpoints (protocol approval, borderline screening review, final export).

---

## 9. Implementation Plan (`feat/gemini-bridge`)

1. **Phase 1 — Core Bridge Modules (`slr_bridge/`):**
   * `state.py`: Deterministic status derivation from `projects/<id>/` and `_mcp/jobs/`.
   * `jobs.py`: Subprocess runner with 15–20s inline wait + JSON job tracking.
   * `storage.py`: Pluggable local-disk vs. GCS/R2 sync backend.
2. **Phase 2 — FastMCP Server (`slr_bridge/server.py`):**
   * Implement the `slr_*` tool surface over Streamable HTTP + single-user OAuth 2.0.
   * Verify end-to-end from Gemini Desktop & iOS via local `cloudflared` tunnel.
3. **Phase 3 — Cloud Run Packaging & Custom Renderer:**
   * Add `Dockerfile.mcp` and Cloud Run deployment config (Secret Manager, `--no-cpu-throttling`, GCS bucket).
   * Wire custom report renderer into `slr_export_and_render` with private URL delivery.
4. **Phase 4 — Custom Gem Prompt:**
   * Add `docs/gemini-custom-gem-prompt.md` adapted from `skills/slr-engine/SKILL.md`.
