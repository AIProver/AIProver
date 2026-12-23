"""The routes of Setup: the models, the Lean releases, the libraries, the accounts, and the processes of the app."""

import os
import threading
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Body, HTTPException

from prover.lean import lean, library
from prover.models import accounts, models
from prover.server import lifecycle, processes, releases, runs
from prover.server.submission import Endpoint, Model, refused, release
from prover.utils import kill_tree, read_json

router = APIRouter()
INSTALLS = threading.Lock()  # one check and start of an installation at a time
Service = Literal["claude", "codex"]


@router.get("/api/models")
def get_models():
    return models.catalog()


@router.post("/api/models")
def add_model(body: Model):
    """Checks and stores a model of another provider; the check waits for replies, so this route is not async."""
    with refused(400):
        models.add_model(body.model_dump(exclude={"replace"}), body.replace)
    return models.catalog()


@router.post("/api/models/find")
def find_models(body: Endpoint):
    """The models that the server at an address lists."""
    with refused(400):
        return models.find_models(body.api_base, body.api_key, body.name)


@router.post("/api/models/test")
def test_model(name: str):
    with refused(400):
        models.test_model(models.entry_of(name))
    return {}


@router.delete("/api/models")
def remove_model(name: str):  # in the query, since a name may hold a slash
    with refused(400):
        models.remove_model(name)
    return models.catalog()


@router.get("/api/releases/state")
def release_state():
    return releases.overview()


@router.get("/api/releases/offered")
def offered_releases():
    """The releases that can be installed; the list waits for GitHub at most a few seconds, so this route is not async."""
    return releases.offered()


@router.post("/api/releases/{name}")
def install_release(name: str):
    """Starts the installer of a release in the background; the page then polls the state."""
    with INSTALLS, refused(409):
        process = releases.start(name)
    threading.Thread(target=process.wait, daemon=True).start()  # a child that nobody waits for stays as a zombie
    return releases.overview()


@router.delete("/api/releases/{name}")
def remove_release(name: str):
    live = {read_json(Path(folder) / "state.json").get("lean") or lean.PINNED for folder in lifecycle.live_runs()}
    with INSTALLS, refused(409):
        releases.remove(name, live, {library.release_of(n) for n in library.names()})
    return releases.overview()


@router.get("/api/libraries")
def list_libraries():
    return library.names()


@router.post("/api/libraries")
def add_library(name: str = Body(), text: str = Body(), version: str = Body("", alias="lean")):
    """Checks and stores a library; the check compiles its Lean file, so this route is not async."""
    with refused(400):
        library.add(name, text, release(version))
    return library.names()


@router.get("/api/accounts/{service}")
def get_account(service: Service):
    return {"account": accounts.account(service, fresh=True)}


@router.post("/api/accounts/{service}")
def sign_in(service: Service):
    return accounts.start(service)


@router.post("/api/accounts/claude/code")
def finish_sign_in(value: str = Body(embed=True)):
    accounts.finish(value)
    return {"account": accounts.account("claude")}


@router.get("/api/processes")
def list_processes():
    return processes.snapshot()


@router.post("/api/processes/{pid}/kill")
def kill_process(pid: int):
    """Kill a process of the app and its descendants; the root of a run is stopped as the Stop button does."""
    if pid == os.getpid():
        raise HTTPException(409, "the server cannot be killed from its own page")
    if not (found := processes.find(processes.snapshot(), pid)):
        raise HTTPException(404, "no such process of the app")
    if found["kind"] == "run" and found["pid"] == pid:
        return runs.stop(found["run"])
    kill_tree(pid, grace=2)
    return {"killed": pid}
