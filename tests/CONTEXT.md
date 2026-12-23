# tests

Each file `test_<module>.py` tests the module of that name in `prover/`. The file `test_install.py` tests the script `install`. In addition, `test_server.py` covers the routes and `lifecycle.py`, `test_models.py` covers `claude.py`, `codex.py`, `hosted.py`, and `accounts.py`, `test_run.py` covers `argue.py` and `formalize.py`, and `test_utils.py` covers the memory limits of `sandbox.py`. All tests run by the following command.

```bash
.venv/bin/python -m unittest discover -s tests -t .
```

The following diagram shows which parts are real in a test and which are replaced.

```mermaid
flowchart LR
    F[Logic of the program<br/>run, models, server, releases] --> X[Models, Lean, and online<br/>services are replaced]
    L[Checks and computation<br/>lean, library, gates, compute, utils] --> Y[Real Lean and sandbox]
    P[Application<br/>window, processes] --> Q[Real local processes]
    I[Tests of the search<br/>search, embed] --> Z[Small indexes and<br/>a replaced model]
```

No test calls a model, spends money, or writes to the real runs and libraries; sessions and the network are replaced. In contrast, several tests start the real Lean and the real sandbox, and therefore need the installation of `./setup` and a few gigabytes of free memory.

The workflow `.github/workflows/tests.yml` runs the lint rules of `pyproject.toml` and the tests that need neither the sandbox nor a desktop on every push, on Linux and macOS; the tests that need Lean skip themselves there. Once a week and on request, it also installs the program by `./setup` on Linux, which ends with all tests. The workflow `release.yml`, started by hand on the main branch, runs the same jobs and then creates the tag and the release of the version in `pyproject.toml`, which must be raised first, followed by `uv lock`. A failed job prevents the release, whereas a macOS job for which GitHub has no free machine does not, and the notes of the release then state that macOS was not tested. The command `uvx ruff check .` applies the lint rules locally.
