"""The sandbox of model-written code: no network, no home folder, no environment, and one writable folder.

It is the Anthropic Sandbox Runtime (https://github.com/anthropic-experimental/sandbox-runtime), which uses
bubblewrap on Linux and the built-in sandbox of macOS. In addition, `run` measures the memory of the program and
everything it started, and ends them at a limit or when the machine runs short.
"""

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psutil

from prover.utils import ROOT, process_tree, run_group, tail

OUTPUT_LIMIT = 20000  # characters of output kept, from the end
SYSTEM_FOLDERS = ["/usr", "/bin", "/lib", "/lib64", "/sbin", "/etc/ld.so.cache"]  # symlinks to /usr on most systems
TOTAL_GB = psutil.virtual_memory().total / 2**30
RESERVE_GB = TOTAL_GB / 20  # what the machine keeps free
MAPPED_GB = 0 if sys.platform == "linux" else 7  # the files of Mathlib, which only Linux counts apart
SRT = ROOT / "node_modules/@anthropic-ai/sandbox-runtime/dist/cli.js"
RIPGREP = ROOT / "node_modules/@vscode/ripgrep/bin/rg"  # which the runtime needs on Linux
# Linux shows only what is allowed; macOS needs much of its system, so there the private places are hidden.
HIDDEN = ["/"] if sys.platform == "linux" else ["/Users", "/Volumes", "/private/tmp", "/private/var/folders", "/tmp"]


def python_folders() -> list[str]:
    """The folders of the Python in use; a virtual environment may name its interpreter by a symlink."""
    link = os.readlink(sys.executable) if os.path.islink(sys.executable) else sys.executable
    folders = [sys.prefix, sys.base_prefix, os.path.dirname(os.path.dirname(link))]
    return [*folders, *map(os.path.realpath, folders)]


def sandboxed(command: list[str], folder: str, reads: list[str], env: dict, settings: Path) -> list[str]:
    """The command line that runs `command` in the sandbox that it describes in the file `settings`."""
    # Ubuntu refuses the runtime's filter of Unix sockets, so nothing that offers a socket is readable.
    settings.write_text(json.dumps({
        "ripgrep": {"command": str(RIPGREP)},
        "network": {"allowedDomains": [], "deniedDomains": [], "allowAllUnixSockets": True},
        "filesystem": {"denyRead": HIDDEN, "allowRead": [*SYSTEM_FOLDERS, folder, *reads, *python_folders()],
                       "allowWrite": [folder], "denyWrite": []}}))  # fmt: skip
    variables = [f"{key}={value}" for key, value in (env | {"CLAUDE_CODE_TMPDIR": folder}).items()]
    argv = ["/usr/bin/env", "-i", *variables, shutil.which("node") or "node", str(SRT), "--settings", str(settings),
            "--", *command]  # without `--`, the runtime reads a `-c` of the command as its own option
    if shutil.which("setpriv"):  # on Linux, the sandbox ends with the program that started it
        argv = ["setpriv", "--pdeathsig", "KILL", "--", *argv]
    if shutil.which("choom"):  # if memory runs out all the same, the kernel ends this program first
        argv = ["choom", "-n", "1000", "--", *argv]
    return argv


def available_gb() -> float:
    return psutil.virtual_memory().available / 2**30


def wait_for_memory(gb: float, seconds: float) -> None:
    """Return once the machine has `gb` available beyond the reserve; TimeoutError after `seconds`."""
    deadline = time.monotonic() + seconds
    while available_gb() < gb + RESERVE_GB:
        if time.monotonic() > deadline:
            raise TimeoutError(f"less than {gb + RESERVE_GB:.0f} GB of memory became available within {seconds:.0f} s")
        time.sleep(2)


def used_gb(process: subprocess.Popen) -> float:
    """The memory of a program and its descendants, without the files that Linux shares among programs."""
    total = 0
    for member in process_tree(process.pid):
        with contextlib.suppress(psutil.Error):  # it ended meanwhile
            memory = member.memory_info()
            total += memory.rss - getattr(memory, "shared", 0)
    return total / 2**30


def around(read: str, folder: str) -> list[str]:
    """What to mount so that `read` is readable: itself, or its entries if it contains the writable `folder`, which it would
    cover. Hidden and `.tmp` files, which the program replaces at any time, are then left out."""
    if not Path(folder).is_relative_to(read):
        return [read]
    if read == folder:
        return []
    entries = [e.path for e in os.scandir(read) if not e.name.startswith(".") and not e.name.endswith(".tmp")]
    return [path for entry in entries for path in around(entry, folder)]


def run(command: list[str], folder, reads=(), timeout: float = 120, memory_gb: float = 4,
        env: dict | None = None) -> tuple[int, str]:
    """Run `command` in the sandbox, where only `folder` is writable, and `reads`, the Python in use, and the
    system are readable; its exit code and output. At the timeout or a limit of memory, it and everything it
    started are ended, the code is -1, and the output names the reason."""
    folder = os.path.realpath(folder)
    reads = [path for read in reads for path in around(os.path.realpath(read), folder)]
    env = {"PATH": "/usr/bin:/bin", "HOME": folder, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"} | (env or {})
    limit = memory_gb + MAPPED_GB

    def watch(process) -> str:
        if (used := used_gb(process)) > limit:
            return f"it used {used:.1f} GB of memory, and the limit is {limit:.1f} GB"
        return "the machine runs out of memory" if available_gb() < RESERVE_GB else ""

    with tempfile.TemporaryDirectory(prefix="sandbox-") as outside:
        wrapped = sandboxed(command, folder, reads, env, Path(outside, "settings.json"))
        try:
            code, output, stopped = run_group(wrapped, timeout, watch=watch, cwd=folder)
        except FileNotFoundError as error:  # never run without the sandbox
            raise RuntimeError(f"the sandbox needs {error.filename}; run ./setup") from None
    return code, tail(output, OUTPUT_LIMIT) + (f"\n[stopped: {stopped}]" if stopped else "")
