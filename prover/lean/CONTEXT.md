# prover/lean

This package compiles Lean files, decides whether a run has proved its theorem, and keeps the libraries. The Lake project itself lies in the folder `lean/` at the root of the repository.

```mermaid
flowchart LR
    F[stages/formalize.py] --> G[gates.py]
    F --> B[library.py]
    G --> L[lean.py]
    B --> L
    L -->|compiles in| S[sandbox.py]
    L -->|against| P[lean/<br/>or lean/releases/]
```

| Module | Contents |
| --- | --- |
| `lean.py` | The Lean checks, the final verification, and the releases that they use |
| `gates.py` | The checks on the Lean files that models write |
| `library.py` | The libraries of definitions and proved theorems |

Each Lean release is a Lake project, the pinned one in `lean/` and the others in `lean/releases/<release>/`. A run records its release and uses it for every check. A library is a Lean file that compiles without `sorry` or axioms on the release on which it was added. A run imports it as it was at the start, and a proof on it joins it in a namespace of its own. If it does not compile on the release of a run, the run receives its text as a context file instead.
