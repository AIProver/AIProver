# tests

Each file `test_<module>.py` tests the module of that name in `prover/`. In addition, `test_server.py` covers the routes and `lifecycle.py`, `test_models.py` covers `claude.py`, `codex.py`, `hosted.py`, and `accounts.py`, `test_run.py` covers `argue.py` and `formalize.py`, and `test_utils.py` covers the memory limits of `sandbox.py`. All tests run by the following command.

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
