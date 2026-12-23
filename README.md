# AIProver

AIProver takes a theorem in ordinary mathematical language, optionally with a proof or ideas, and returns a proof that the [Lean 4](https://lean-lang.org/) proof assistant has verified. No knowledge of Lean is required.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="web/guide/architecture-dark.webp">
  <img src="web/guide/architecture-white.webp" alt="A statement passes through stage 1 with one agent, stage 2 with three agents if stage 1 ends open, and stage 3, the formalization in Lean, to the result. A referee judges the first two stages, a library may be imported, and every step is recorded in the folder of the run.">
</picture>

First, one agent works on the statement, and a referee judges whether its argument is complete. If no argument is accepted, three agents then work in parallel and share their findings. Finally, the accepted argument is written in Lean, compared with the original statement, and proved lemma by lemma. A run may also end with a refutation of the statement. A theorem that is already stated in Lean is proved exactly as written, and one that the automation of Lean settles needs no model.

## Installation

The following command, entered in a terminal, installs the application and everything it needs. The same command updates it to the latest release.

```bash
curl -fsSL https://raw.githubusercontent.com/AIProver/AIProver/main/install | sh
```

The installation occupies about 20 GB and consists mostly of downloads. It supports macOS 14 or later on Apple silicon, and Linux distributions with glibc 2.34 or later, such as Ubuntu 22.04, Debian 12, and Fedora; on ARM processors, Linux requires glibc 2.39, as in Ubuntu 24.04. Windows is not supported. On Linux, the installer may ask for the administrator password in order to install missing system packages and, on Ubuntu 24.04, to activate the security profile that the sandbox requires.

## Use

1. Open AIProver from the application menu, or from `~/Applications` on macOS.
2. Select the gear in the header, and sign in to a Claude or Codex subscription or add another model. A local model, for example in Ollama, LM Studio, or vLLM, needs only its address.
3. On the Runs page, open New run, enter the statement in words or in Lean, and select Start run.

Lean proofs demand a capable model; small local models often fail even on simple theorems. The limit in US dollars applies to each of the three stages, so that a run may spend up to three times that amount. The Guide page of the application explains how to write a precise statement, follow a run, and read its result.

Lean guarantees the proof of the formal statement. The formal statement should therefore be read once to confirm that it expresses the intended theorem.

## Development

The workflow `release` on GitHub tests the version in `pyproject.toml` with a complete installation and then publishes it, and the installer follows the latest release. A checkout is prepared by `./setup` and served to a browser by `./serve` at http://127.0.0.1:8450. The command `./install --uninstall` removes the application and keeps its runs and libraries. The `CONTEXT.md` file of each folder describes its contents and the rules that a change must preserve.

| Folder | Contents |
| --- | --- |
| [`prover/`](prover/CONTEXT.md) | The stages of a run, the models, the tools, the Lean checks, and the server |
| [`prompts/`](prompts/CONTEXT.md) | The instructions of the agents |
| [`web/`](web/CONTEXT.md) | The pages of the application |
| [`lean/`](lean/CONTEXT.md) | The Lean project, which pins Lean and Mathlib |
| [`app/`](app/CONTEXT.md) | The launcher of the application |
| [`tests/`](tests/CONTEXT.md) | The tests |

## Research and citation

AIProver originates in the work of Jana et al. ([paper](https://arxiv.org/abs/2610.05367), [project page](https://aiprover.github.io/#harness)), whose [prover model](https://huggingface.co/prithwish-jana/aiprover-119b) and [harness](https://github.com/AIProver/AIProver-Harness) are published separately. The earlier version of this repository, an orchestration that also runs that model and carries projects from exploration to a written paper, continues as [aiprover-v1](https://github.com/Logan-Cole-Luna/aiprover-v1). Work that uses AIProver cites the paper:

```bibtex
@inproceedings{jana2026aiprover,
  title     = {{AIProver}: Agentic Auto-Formalization of Mathematical Research via
               Certificate-Driven Evolving Harness},
  author    = {Jana, Prithwish and Hoang, Viet Bach and Luna, Logan and Pati, Viresh and
               Singirikonda, Akash and Xie, Cy and Carbone, Lisa and Chen, Wuyang and
               Moreira, Walter and Stubbs, Joe and Vishwanath, Sriram and Ganesh, Vijay},
  booktitle = {International Conference on Learning Representations (ICLR)},
  year      = {2027},
  url       = {https://arxiv.org/abs/2610.05367}
}
```

## License

AIProver is available under the [Apache License 2.0](LICENSE). The fonts in `web/fonts/` keep their own SIL Open Font License.
