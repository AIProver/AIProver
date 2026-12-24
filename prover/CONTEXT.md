# prover

This package contains the whole program. Each of its folders has a `CONTEXT.md` with its contents and rules.

The following diagram shows how a request passes through the package. An arrow means that one part calls or starts the other.

```mermaid
flowchart TD
    V[server/<br/>window, routes, processes] -->|starts a process per run| S[stages/<br/>argue, formalize, informalize]
    S --> M[models/<br/>sessions of the models]
    M --> T[tools/<br/>tools of a session]
    T --> L[lean/<br/>checks and libraries]
    S --> L
    T & L --> B[sandbox.py]
```

| Part | Contents |
| --- | --- |
| [`server/`](server/CONTEXT.md) | The web server, the application window, and the run processes |
| [`stages/`](stages/CONTEXT.md) | One run and its stages |
| [`models/`](models/CONTEXT.md) | The models, their sessions, and the sign-in |
| [`tools/`](tools/CONTEXT.md) | The tools of a session: files, search, and computation |
| [`lean/`](lean/CONTEXT.md) | The Lean checks and the libraries |
| `sandbox.py` | The sandbox of model-written code and its memory watchdog |
| `utils.py` | Locations, files, locks, prompts, verdict lines, and process groups |
| `ProverCompute/` | The Julia package behind three of the computation tools |

A folder imports only from those below it in the diagram, and every import names the full path, as in `from prover.lean import library`. `utils.py` imports no other module of the package, and `sandbox.py` depends only on it.

## Settings

| Variable | Meaning |
| --- | --- |
| `AIPROVER_RUNS`, `AIPROVER_LIBRARIES` | The folders of the runs and of the libraries |
| `AIPROVER_MAX_RUNS` | The number of runs in progress at once (4) |
| `AIPROVER_CONTEXT_GB` | The total size of the context files of a run (2) |
| `AIPROVER_PAPERS_BEFORE` | A date `YYYY-MM-DD` from which on papers are hidden from the search |
| `LEAN_SLOTS` | The number of Lean processes at once (by default a quarter of the cores and one per 4 GB, whichever is fewer) |
| `LEAN_MEMORY_GB` | The memory of one sandboxed program (by default 8 GB or half of the machine, whichever is less) |

## Invariants

A change must preserve the following invariants.

1. Model-written code and Lean run only through `sandbox.py`, without network access and with one writable folder. If a readable folder contains the writable one, as the folder of a run contains those of its agents, its entries are mounted one by one, without hidden and `.tmp` files, so that the writable folder is not covered. The program writes no file of its own into that folder while a script can run, and links in it are removed when the session ends. Without the sandbox, nothing runs.
2. Only `lean.verify` decides that a run is proved or disproved: the theorem has exactly the type of the audited statement and rests on the standard axioms alone.
3. The state of a run lies on disk, so that the run survives a restart of the server and resumes from its last finished step. Files of older runs must remain readable.
4. No process outlives its owner, and every Lean process waits for a slot and for free memory.
5. The server answers on the local machine only and accepts changes only from its own pages.
6. A model's API key stays in `models.json`, which only its owner can read, or in `.env`; neither is tracked.
