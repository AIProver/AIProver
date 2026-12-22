# tests

Each file `test_<module>.py` tests the module of that name in `prover/`. In addition, `test_models.py` covers `claude.py`, `codex.py`, `hosted.py`, and `accounts.py`, `test_run.py` covers `argue.py` and `formalize.py`, and `test_utils.py` covers the memory limits of `sandbox.py`. All tests run by the following command.

```bash
.venv/bin/python -m unittest discover -s tests -t .
```

No test calls a model, spends money, or writes to the real runs and libraries; sessions and the network are replaced. In contrast, several tests start the real Lean and the real sandbox, and therefore need the installation of `./setup` and a few gigabytes of free memory.
