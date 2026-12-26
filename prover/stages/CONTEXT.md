# prover/stages

This package runs one submission from its statement to its result. `run.py` is the program of the run; it records every step and calls the stages in order.

```mermaid
flowchart LR
    R[run.py] --> A[argue.py<br/>stages 1 and 2]
    A -->|accepted argument| F[formalize.py<br/>stage 3]
    F -.->|on request| I[informalize.py]
    A & F & I -->|Run.ask| M[models/]
    F --> G[lean/]
```

| Module | Contents |
| --- | --- |
| `run.py` | One run as a process: its recorded steps, modes, costs, and resumption |
| `argue.py` | Stages 1 and 2: rounds of agents, the shared ledger, and the referee |
| `formalize.py` | Stage 3: the statement, its audit, the sketch, the lemmas, and the final review |
| `informalize.py` | The mathematical text written from a verified Lean file |

## Rules

A run is a process of its own with the folder `runs/<id>/`, in which `state.json` holds the current state, `log.jsonl` the events, and one folder per step the files of that step. The limit in dollars applies to each stage. A step that runs again keeps the cost of its earlier attempts and receives at most what its stage has left. A run whose second stage ended without an accepted argument may continue it with another round on the same ledger, for half the limit per stage.

In stage 2, an agent claims a topic by posting a plan to the ledger. A result on a topic that another agent claims, or an alert, is appended to that agent's next tool result. Once all agents have ended, each revises its report on the findings posted after it ended.

In stage 3, the Lean statement is probed for contradictory hypotheses, triviality, and counterexamples, read back by a session that does not see the source, and compared with the source by another. If automation proves the audited statement, its proof is verified and no sketch is written. A lemma that resists three attempts is escalated to a session that proves it, revises the sketch, refutes it, or advises the next attempt.

A run ends once a referee accepts a refutation, and on request it then starts stage 3 with that refutation as its argument. A counterexample to the formal statement is then expected and passed to the sketch, whereas it otherwise rejects the statement, and a run whose refutation Lean does not accept remains `refuted`.

A submission may give the statement in Lean (`formal`). `gates.given_statement` renames its last theorem to `solution`, and `formalize.settle` compiles and probes it before any model works. If automation proves it, the run ends there; if testing refutes it, stage 3 starts at once in order to refute it in Lean; otherwise, the stages follow as usual. The given statement is authoritative, so its audit and the final review are omitted.

A judge or a reviewer answers `FAITHFUL`, `REVISE`, or `UNCERTAIN` with its reasons, and the step records the word as its outcome. A session that states no verdict is asked once more, after which the step fails, the run ends with an error, and Resume repeats only that step. Since `solution.lean` is saved before the final review, a review that doubts the statement leaves the proof in place; the run then has the status `flagged`, and the proof does not join the library.
