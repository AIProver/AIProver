# prover/tools

This package holds the tools that a session may call. `tools.py` offers them, and as a script it serves them over the Model Context Protocol.

```mermaid
flowchart LR
    T[tools.py] --> S[search.py<br/>Mathlib and arXiv]
    S --> E[embed.py<br/>embedding service]
    T --> C[compute.py<br/>computation]
    T --> L[lean/]
    C --> P[launch.py]
    T & P & L --> B[sandbox.py]
```

| File | Contents |
| --- | --- |
| `tools.py` | The files, scripts, Lean checks, and ledger of a session, and the list of all its tools |
| `search.py`, `declarations.lean` | The search of Mathlib and arXiv, and the extraction of the declarations that it indexes |
| `embed.py` | The embedding indexes, and the service that embeds queries |
| `compute.py`, `launch.py` | The computation tools, and their start in the sandbox |

`search_mathlib` ranks declarations by keywords (BM25) and, where an embedding index exists, by the meaning of the query as well. The indexes lie in `.lake/search/` and `.lake/embeddings/` of the project. Without a keyword index the tool is not offered, and without embeddings it ranks by keywords alone. `python prover/tools/search.py --describe [release]` indexes the extracted declarations again.

The keyword index of a release in `CHECKSUMS` is built from a published list of its declarations, which the dataset of the embedding indexes holds in `declarations/`; otherwise, Lean extracts them. For a new release, `python prover/tools/search.py --export [release]` writes this list from the index and prints the checksum that belongs in `CHECKSUMS`.

The working directory of the tool server is the folder of the session, in which a model may write any file. The server must therefore start by the absolute path of `tools.py`, since `python -m` would import modules from that folder outside the sandbox.
