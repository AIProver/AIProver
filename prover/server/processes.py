"""The processes of the app as a tree under their roots: this server, each run, the embedding service, and the
installers of Lean releases; with their CPU, memory, threads, and age, and the totals of the machine."""

import contextlib
import os
import threading
import time
from collections import defaultdict
from pathlib import Path

import psutil

from prover.utils import LEAN_DIR, RUNS, SOURCE, read_json

RUN_PY = str(SOURCE / "stages" / "run.py")
EMBED_PID = LEAN_DIR / ".lake" / "embeddings" / "embed.pid"  # written by embed.serve
INTERPRETERS = ("python", "node", "bun", "deno")
SCRIPTS = (".py", ".js", ".mjs", ".cjs")

# The Process objects of earlier snapshots, kept so that cpu_percent measures the time since the last snapshot;
# the lock keeps two snapshots of concurrent requests from pruning them at once.
_seen: dict[tuple[int, float], psutil.Process] = {}
_lock = threading.Lock()


def label(name: str, command: list[str]) -> str:
    """A short name: the program, and for an interpreter the script it runs."""
    script = next((Path(part).name for part in command[1:] if part.endswith(SCRIPTS)), "")
    return f"{name} {script}" if name.startswith(INTERPRETERS) and script else name


def run_title(folder: Path) -> str:
    """The run id and the steps that run now."""
    steps = []
    with contextlib.suppress(OSError, ValueError, KeyError):
        steps = [s.get("label") or s["name"] for s in read_json(folder / "state.json")["steps"] if s["status"] == "running"]
    return f"Run {folder.name}" + (f": {', '.join(steps)}" if steps else "")


def find_roots(info: dict[int, dict]) -> list[dict]:
    """The groups of the app, each with its root process; a run counts only if its folder lies in RUNS."""
    roots = [{"kind": "server", "title": "Server", "pid": os.getpid()}]
    service = 0
    with contextlib.suppress(OSError, ValueError):
        service = int(EMBED_PID.read_text())
    for pid, entry in info.items():
        command = entry["cmdline"] or []
        if command[-2:-1] == [RUN_PY] and Path(command[-1]).parent == RUNS:
            name = Path(command[-1]).name
            roots.append({"kind": "run", "title": run_title(RUNS / name), "pid": pid, "run": name})
        elif pid == service and "--serve" in command:
            roots.append({"kind": "embed", "title": "Embedding service", "pid": pid})
        elif len(command) > 2 and Path(command[1]).name == "releases.py":  # an interpreter that runs the installer
            roots.append({"kind": "installer", "title": f"Installer of {command[-1]}", "pid": pid})
    return roots


def measure(pid: int, depth: int, command: list[str], now: float) -> dict | None:
    try:
        process = psutil.Process(pid)
        key = (pid, process.create_time())
        process = _seen.setdefault(key, process)
        with process.oneshot():
            # The private memory: resident memory less the file and shared pages, from the counters of statm on
            # Linux, which equal the Anonymous sum of smaps_rollup at a thousandth of its cost. The .olean files of
            # Mathlib that each Lean process maps lie once in the page cache, so they are left out.
            resident = process.memory_info()
            shared = getattr(resident, "shared", 0)
            return {"pid": pid, "depth": depth, "label": label(process.name(), command), "command": " ".join(command)[:300],
                    "cpu": process.cpu_percent(), "memory": resident.rss - shared, "threads": process.num_threads(),
                    "seconds": now - key[1], "key": key, "shared": shared}  # fmt: skip
    except psutil.Error:
        return None


def snapshot() -> dict:
    """The groups of the app's processes, each listing its root first and its descendants in depth-first order, and
    the totals of the machine. A process belongs to its nearest root, so a run is not listed under the server. The
    memory of a process is its private memory; the files mapped by the processes, which they share, are given once
    as the largest that one process maps."""
    info, children, shared = {}, defaultdict(list), 0
    for process in psutil.process_iter(["ppid", "cmdline", "status"]):
        if process.info["status"] != psutil.STATUS_ZOMBIE:
            info[process.pid] = process.info
            children[process.info["ppid"]].append(process.pid)
    roots, now, seen = find_roots(info), time.time(), set()
    root_pids = {root["pid"] for root in roots}
    with _lock:
        for root in roots:
            root["processes"], stack = [], [(root["pid"], 0)]
            while stack:
                pid, depth = stack.pop()
                if row := measure(pid, depth, (info.get(pid) or {}).get("cmdline") or [], now):
                    seen.add(row.pop("key"))
                    shared = max(shared, row.pop("shared"))
                    root["processes"].append(row)
                    stack += [(child, depth + 1) for child in reversed(children[pid]) if child not in root_pids]
        for key in set(_seen) - seen:
            del _seen[key]
    memory, swap = psutil.virtual_memory(), psutil.swap_memory()
    totals = {"memory_total": memory.total, "memory_available": memory.available, "swap_total": swap.total,
              "swap_used": swap.used, "cpus": psutil.cpu_count(), "load": os.getloadavg()[0], "shared_files": shared}  # fmt: skip
    return {"groups": [root for root in roots if root["processes"]], "totals": totals}


def find(view: dict, pid: int) -> dict | None:
    """The group of a snapshot that lists `pid`."""
    return next((group for group in view["groups"] if any(row["pid"] == pid for row in group["processes"])), None)
