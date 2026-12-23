# prompts

Each file is the instruction of one kind of session. `utils.py` reads `<name>.md` and fills its fields with Python's `str.format`; therefore, a literal brace is doubled, and a new field must be supplied by the module that uses the prompt.

The prompts are used in the following order. A dashed arrow marks a step that occurs only when it is needed.

```mermaid
flowchart TB
    subgraph Argument
        direction LR
        A[agent] -.-> CU[catchup] --> R[referee]
        A --> R
        R -.->|open| A
    end
    subgraph Formalization
        direction LR
        S[statement] --> RB[readback] --> J[judge]
        J -.->|revise or uncertain| S
        J --> SK[sketch] --> L[lemma] --> RV[review]
        L -.->|resists| E[escalation] -.-> L
        E -.->|revises| SK
    end
    subgraph Informalization
        direction LR
        I[informal] --> IC[informal_check]
        IC -.->|revise| I
    end
    Argument -->|accepted| Formalization
    Formalization -.->|on request| Informalization
```

| Prompt | Session |
| --- | --- |
| `agent.md`, `catchup.md` | An agent of stage 1 or 2, and its revision on the findings of the others |
| `referee.md` | The referee of stages 1 and 2 |
| `statement.md`, `readback.md`, `judge.md` | The Lean statement, its reading without the source, and the comparison of the two |
| `sketch.md`, `lemma.md`, `escalation.md` | The plan of lemmas, the proof of one lemma, and the treatment of a lemma that resists |
| `review.md` | The final review of a proved statement |
| `informal.md`, `informal_check.md` | The mathematical text of a Lean proof, and its check |

A session that decides something ends its reply with a verdict line, which the program parses; a change to the wording of such a line requires the same change in the code. The reader of the Lean statement must never receive the source, since its independence is the purpose of the audit.
