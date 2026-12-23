# lean

This folder is the Lake project of the pinned Lean release. `lean-toolchain` names the release, `lakefile.toml` requires Mathlib at the tag of the same name, and `lake-manifest.json` records the exact revisions. The two versions must always change together.

The following diagram shows what the folder holds and what uses it.

```mermaid
flowchart LR
    P[lean-toolchain, lakefile.toml,<br/>lake-manifest.json] -->|setup downloads| LK[.lake/<br/>compiled Mathlib and indexes]
    P -->|installation of a further release| RE[releases/&lt;release&gt;/<br/>a project of the same form]
    LK & RE --> L[prover/lean/lean.py<br/>checks in the sandbox]
    LK & RE --> S[prover/tools/search.py<br/>search_mathlib]
```

The remaining contents are not tracked. `.lake/` holds the compiled Mathlib, which `./setup` downloads and never builds, and the search indexes. `releases/<release>/` holds one project of the same form for every further release, installed from Setup or by `./setup --lean <release>`.

The files of a run are never written here; `prover/lean/lean.py` compiles them in the sandbox against this project. A change of the pinned release requires a run of the tests and, for the search by meaning, an index of that release in `prover/tools/embed.py`.
