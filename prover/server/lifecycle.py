"""The state and the processes of the runs: each run is a process of its own, whose state lies on disk."""

import contextlib
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil
from fastapi import HTTPException

from prover import sandbox, utils
from prover.server import processes
from prover.stages import run
from prover.utils import ROOT, SOURCE, kill_tree, log, read_json, write_json

RUN_PY, TOOLS = processes.RUN_PY, SOURCE / "tools" / "tools.py"
TERMINATE_SECONDS = 20
START_SECONDS = 10  # until the command line of a new process is visible, which takes longer when memory is short
MAX_RUNS = int(os.environ.get("AIPROVER_MAX_RUNS") or 4)  # runs in progress at once
LAUNCHES = threading.Lock()  # one check and start of a run process at a time, so that a run never runs twice


def live_runs() -> dict[str, psutil.Process]:
    """The running run processes by folder, found by command line since no pid is stored."""
    return {process.info["cmdline"][-1]: process for process in psutil.process_iter(["cmdline", "status"])
            if (process.info["cmdline"] or [])[-2:-1] == [RUN_PY] and process.info["status"] != psutil.STATUS_ZOMBIE}


def modified(path) -> float:
    """When a file or folder last changed, or 0 for one deleted meanwhile, which the next reading leaves out."""
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


def well_formed(state) -> bool:
    """Whether a state has the fields that the list and the page of a run read, with values they can show."""
    def number(value) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)

    return (isinstance(state, dict) and isinstance(state.get("status"), str) and isinstance(state.get("steps"), list)
            and isinstance(state.get("statement"), str) and isinstance(state.get("model"), dict)
            and state.get("mode", "full") in run.MODES and number(state.get("usd")) and number(state.get("created"))
            and all(isinstance(s, dict) and isinstance(s.get("name"), str) and s.get("stage") in (1, 2, 3, 4)
                    and number(s.get("cost_usd")) for s in state["steps"]))


def read_state(folder, live: dict | None = None) -> dict:
    """The saved state, shown as interrupted when its process is gone."""
    # Processes are listed first, so that a run that ends meanwhile is not taken for interrupted.
    live = live_runs() if live is None else live
    try:
        state = read_json(folder / "state.json")
        json.dumps(state, allow_nan=False)  # an answer in JSON holds neither NaN nor infinity
        if not well_formed(state):
            raise ValueError
    except (OSError, ValueError, OverflowError):  # a file cut short or edited by hand, which the page can still delete
        return {"id": folder.name, "statement": "", "status": "error", "error": "the state of the run is unreadable",
                "created": modified(folder), "usd": 0, "mode": "", "model": {}, "steps": [], "unreadable": True}
    if str(folder) not in live:
        for key in ("status", "informal"):
            if state.get(key) == "running":
                state[key] = "interrupted"
    return state


def folder_of(run_id: str):
    if not re.fullmatch(r"[0-9_]+", run_id) or not (utils.RUNS / run_id).is_dir():
        raise HTTPException(404, "no such run")
    return utils.RUNS / run_id


def saved_state(folder) -> dict:
    """The state of a run that is to start again, as `read_state` shows it; 409 if it cannot be read."""
    if (state := read_state(folder)).get("unreadable"):
        raise HTTPException(409, state["error"])
    return state


def launch(folder, state: dict | None = None) -> dict | None:
    """Save the run's `state`, if given, and start the run in a session of its own, so that it outlives this server;
    409 if it runs already, 429 if as many runs as allowed are in progress."""
    with LAUNCHES:
        live = live_runs()
        if str(folder) in live:
            raise HTTPException(409, "the run is running already")
        if len(live) >= MAX_RUNS:
            raise HTTPException(429, f"{len(live)} runs are in progress, the most at once (AIPROVER_MAX_RUNS); "
                                     "wait for one to end or stop one")  # fmt: skip
        if state:
            write_json(folder / "state.json", state)
        with open(folder / "run.log", "ab") as output:
            process = subprocess.Popen([sys.executable, RUN_PY, str(folder)], cwd=ROOT,
                                       stdin=subprocess.DEVNULL, stdout=output, stderr=output, start_new_session=True)  # fmt: skip
        deadline = time.monotonic() + START_SECONDS
        while str(folder) not in live_runs() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)  # so that the next check sees the run
    threading.Thread(target=process.wait, daemon=True).start()  # a child that nobody waits for stays as a zombie
    return state


def end(folder, event: str) -> None:
    """Record the request `event`, then end the run, all its descendants, and what an earlier process left behind."""
    log(folder, event)
    if process := live_runs().get(str(folder)):
        kill_tree(process.pid, TERMINATE_SECONDS)
    end_leftovers()


def end_leftovers() -> None:
    """End the sessions in the folders of runs whose process is gone, and the sandboxes of macOS that lost their
    program: a run that is killed cannot end them."""
    sessions = []
    for process in psutil.process_iter(["cmdline", "cwd", "ppid"]):
        command, place = process.info["cmdline"] or [], Path(process.info["cwd"] or "/")
        if (str(TOOLS) in command or Path(command[0] if command else "").name == "claude") and utils.RUNS.resolve() in place.parents:
            sessions.append((process, utils.RUNS / place.relative_to(utils.RUNS.resolve()).parts[0]))
        elif str(sandbox.SRT) in command and process.info["ppid"] == 1:  # bubblewrap ends with its parent by itself
            kill_tree(process.pid)
    live = live_runs()  # after the sessions, so that a run that starts meanwhile keeps its own
    for process, folder in sessions:
        if str(folder) not in live:
            with contextlib.suppress(FileNotFoundError):  # a run deleted meanwhile
                log(folder, "leftover ended", pid=process.pid, command=" ".join(process.info["cmdline"])[:300])
            kill_tree(process.pid)


def sweep() -> None:
    while True:
        with contextlib.suppress(OSError):  # a folder deleted meanwhile
            end_leftovers()
        time.sleep(30)
