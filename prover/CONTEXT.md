# prover

This package contains the whole program: the stages of a run, the sessions of the models, their tools, the Lean checks, and the web server. Its modules import one another by their bare names.

The following diagram shows how a request passes through the package. An arrow means that one part calls or starts the other.

```mermaid
flowchart TD
    W[window.py] --> S[server.py]
    S -->|starts a process per run| R[run.py]
    S --> A[accounts.py, releases.py,<br/>processes.py]
    R --> ST1[argue.py<br/>stages 1 and 2]
    R --> ST3[formalize.py<br/>stage 3]
    R --> INF[informalize.py]
    ST1 & ST3 & INF -->|Run.ask| M[models.py]
    M --> C[claude.py, codex.py,<br/>hosted.py]
    C --> T[tools.py]
    T --> SE[search.py, embed.py]
    T --> CO[compute.py]
    ST3 --> G[gates.py, library.py]
    G --> L[lean.py]
    T --> L
    L & CO & T --> SB[sandbox.py]
```

| Module | Responsibility |
| --- | --- |
| `run.py` | One run as a process: its recorded steps, modes, costs, and resumption |
| `argue.py` | Stages 1 and 2: rounds of agents, the shared ledger, and the referee |
| `formalize.py`, `gates.py` | Stage 3, and the checks on the Lean files that models write |
| `informalize.py` | The mathematical text written from a verified Lean file |
| `models.py`, `clients.py` | The list of models, and what the sessions of all models share |
| `claude.py`, `codex.py`, `hosted.py` | Sessions of Claude, of Codex, and of other models through LiteLLM |
| `endpoints.py` | The address of a model server and the models that it lists |
| `accounts.py` | The sign-in to Claude and Codex |
| `tools.py` | The tools of a session, also served over the Model Context Protocol |
| `search.py`, `embed.py`, `declarations.lean` | The search of Mathlib and arXiv, the indexes, and the embedding service |
| `compute.py`, `launch.py`, `ProverCompute/` | The computation tools, their start in the sandbox, and the Julia package behind three of them |
| `lean.py`, `releases.py`, `library.py` | The Lean checks and the final verification, the installation of Lean releases, and libraries |
| `sandbox.py` | The sandbox of model-written code and its memory watchdog |
| `server.py`, `window.py`, `processes.py` | The web server, the application window, and the list of the app's processes |
| `utils.py` | Locations, files, locks, prompts, verdict lines, and process groups |

`utils.py` imports no other module of the package. `sandbox.py` depends only on it, and `lean.py` only on these two. No module of a run imports `server.py`.

## Runs

A run is a process of its own with the folder `runs/<id>/`, in which `state.json` holds the current state, `log.jsonl` the events, and one folder per step the files of that step. The limit in dollars applies to each stage. A step that runs again keeps the cost of its earlier attempts and receives at most what its stage has left. A run whose second stage ended without an accepted argument may continue it with another round on the same ledger, for half the limit per stage.

In stage 2, an agent claims a topic by posting a plan to the ledger. A result on a topic that another agent claims, or an alert, is appended to that agent's next tool result. Once all agents have ended, each revises its report on the findings posted after it ended.

In stage 3, the Lean statement is probed for contradictory hypotheses, triviality, and counterexamples, read back by a session that does not see the source, and compared with the source by another. If automation proves the audited statement, its proof is verified and no sketch is written. A lemma that resists three attempts is escalated to a session that proves it, revises the sketch, refutes it, or advises the next attempt.

A submission may give the statement in Lean (`formal`). `gates.given_statement` renames its last theorem to `solution`, and `formalize.settle` compiles and probes it before any model works. If automation proves it, the run ends there; if testing refutes it, stage 3 starts at once in order to refute it in Lean; otherwise, the stages follow as usual. The given statement is authoritative, so its audit and the final review are omitted.

A judge or a reviewer answers `FAITHFUL`, `REVISE`, or `UNCERTAIN` with its reasons, and the step records the word as its outcome. A session that states no verdict is asked once more, after which the step fails, the run ends with an error, and Resume repeats only that step. Since `solution.lean` is saved before the final review, a review that doubts the statement leaves the proof in place; the run then has the status `flagged`, and the proof does not join the library.

A session ends at its limit of spending, `turns`, or `minutes`, and the step records which one as `limit`. The last two apply to every session of a run and are optional fields of the submission. A turn is a reply of the model, except that Codex counts tool calls. In `hosted.py`, the model is told to write its files at 80 percent of a limit and again before the last reply, whose tool calls are still carried out. A reply that is cut off is explained to the model, and old tool results are shortened once the messages fill 60 percent of the context, whose size comes from the entry of the model.

A fault of a model or its server, such as five unusable replies or tool calls in succession before any file was written, or a referee's report without an outcome, fails the step and ends the run with an error. In contrast, a referee that stops at a limit without an outcome leaves the statement open, and the next round follows. A session that had written files when such a fault ended it keeps them, with `faults` as its limit. A Claude session that stops at its time limit is charged its whole budget, since its cost is then unknown. A step whose file the checks refuse is marked `rejected` with the reason. A model of another provider is stored only after `hosted.probe` accepts it, and it runs only if its price is known, given, or zero because its server is local.

While a model writes a reply, `clients.Progress` keeps its length and its end in a file beside the step's folder, which the page shows as the last action; the whole reply then goes to `events.jsonl`.

## Lean, libraries, and search

Each Lean release is a Lake project, the pinned one in `lean/` and the others in `lean/releases/<release>/`. A run records its release and uses it for every check. A library is a Lean file that compiles without `sorry` or axioms on the release on which it was added. A run imports it as it was at the start, and a proof on it joins it in a namespace of its own. If it does not compile on the release of a run, the run receives its text as a context file instead.

`search_mathlib` ranks declarations by keywords (BM25) and, where an embedding index exists, by the meaning of the query as well. The indexes lie in `.lake/search/` and `.lake/embeddings/` of the project. Without a keyword index the tool is not offered, and without embeddings it ranks by keywords alone. `python prover/search.py --describe [release]` indexes the extracted declarations again.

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

1. Model-written code and Lean run only through `sandbox.py`, without network access and with one writable folder. The program writes no file of its own into that folder while a script can run, and links in it are removed when the session ends. Without the sandbox, nothing runs.
2. Only `lean.verify` decides that a run is proved or disproved: the theorem has exactly the type of the audited statement and rests on the standard axioms alone.
3. The state of a run lies on disk, so that the run survives a restart of the server and resumes from its last finished step. Files of older runs must remain readable.
4. No process outlives its owner, and every Lean process waits for a slot and for free memory.
5. The server answers on the local machine only and accepts changes only from its own pages.
6. A model's API key stays in `models.json`, which only its owner can read, or in `.env`; neither is tracked.
