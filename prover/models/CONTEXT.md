# prover/models

This package holds the models that a run can use and the sessions in which they work.

```mermaid
flowchart LR
    S[models.session] --> C[claude.py]
    S --> X[codex.py]
    S --> H[hosted.py<br/>through LiteLLM]
    C & X -->|Model Context Protocol| T[tools/tools.py]
    H -->|direct calls| T
    S --> E[endpoints.py<br/>addresses and prices]
```

| Module | Contents |
| --- | --- |
| `models.py` | The list of models, and one session of any of them |
| `clients.py` | What the sessions of all models share |
| `claude.py`, `codex.py`, `hosted.py` | Sessions of Claude, of Codex, and of other models through LiteLLM |
| `endpoints.py` | The address of a model server, its key and prices, and the models that it lists |
| `accounts.py` | The sign-in to Claude and Codex |

The SDKs and LiteLLM take seconds to import and are therefore imported only when a session needs them.

## Rules

A session ends at its limit of spending, `turns`, or `minutes`, and the step records which one as `limit`. The last two apply to every session of a run and are optional fields of the submission. A turn is a reply of the model, except that Codex counts tool calls. In `hosted.py`, the model is told to write its files at 80 percent of a limit and again before the last reply, whose tool calls are still carried out. A reply that is cut off is explained to the model, and old tool results are shortened once the messages fill 60 percent of the context, whose size comes from the entry of the model. If the server refuses a request because the context is full and no tool result is left to shorten, the older half of the replies is removed together with their tool results, and the prompt then states this. The transcript in `events.jsonl` keeps everything, and the log of the run records each such refusal as `context full`.

A fault of a model or its server, such as five unusable replies or tool calls in succession before any file was written, or a referee's report without an outcome, fails the step and ends the run with an error. In contrast, a referee that stops at a limit without an outcome leaves the statement open, and the next round follows. A session that had written files when such a fault ended it keeps them, with `faults` as its limit, or with `context` if not even its last reply fits into the context. A Claude session that stops at its time limit is charged its whole budget, since its cost is then unknown. A step whose file the checks refuse is marked `rejected` with the reason. A model of another provider is stored only after `hosted.probe` accepts it, and it runs only if its price is known, given, or zero because its server is local.

While a model writes a reply, `clients.Progress` keeps its length and its end in a file beside the step's folder, which the page shows as the last action; the whole reply then goes to `events.jsonl`.
