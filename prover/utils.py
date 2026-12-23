"""What the other modules share: locations, files, locks, prompts, verdict lines, and processes."""

import contextlib
import fcntl
import functools
import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parent.parent
RUNS = Path(os.environ.get("AIPROVER_RUNS") or ROOT / "runs")
LIBRARIES = Path(os.environ.get("AIPROVER_LIBRARIES") or ROOT / "libraries")
LEAN_DIR = ROOT / "lean"
WEB = ROOT / "web"
SOURCE = Path(__file__).resolve().parent


def write_atomic(path: Path, text: str, mode: int = 0o644) -> None:
    """Write through a temporary file of permissions `mode`, so that a crash leaves the previous content."""
    temporary = path.with_name(path.name + ".tmp")
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w") as file:
        file.write(text)
    os.replace(temporary, path)


def tail(text: str, limit: int) -> str:
    """The end of a long output, which holds its result or its last error."""
    return text if len(text) <= limit else f"[the first {len(text) - limit} characters are cut]\n" + text[-limit:]


def reported(function):
    """`function` with a refusal, an unreadable file, or a program that failed given to the model as an error."""

    @functools.wraps(function)
    def call(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (OSError, ValueError, RuntimeError) as error:
            return f"error: {error}"

    return call


def read_json(path: Path):
    return json.loads(path.read_text())


def write_json(path: Path, value, mode: int = 0o644) -> None:
    write_atomic(path, json.dumps(value, indent=1), mode)


def json_lines(text: str) -> list[dict]:
    """The JSON objects among the lines of a text; other lines are skipped."""
    found = []
    for line in text.splitlines():
        with contextlib.suppress(ValueError):
            found.append(json.loads(line))
    return [value for value in found if isinstance(value, dict)]


@contextlib.contextmanager
def locked(paths, seconds: float = float("inf")):
    """The exclusive lock among all processes of one path, or of the first free of several, so that as many
    holders as paths run at once; TimeoutError after `seconds`."""
    paths = [paths] if isinstance(paths, (str, os.PathLike)) else paths
    descriptors = [os.open(path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600) for path in paths]

    def take(descriptor: int) -> bool:
        with contextlib.suppress(BlockingIOError):
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        return False

    try:
        deadline = time.monotonic() + seconds
        while not any(map(take, descriptors)):
            if time.monotonic() > deadline:
                raise TimeoutError(f"no turn within {seconds:.0f} s")
            time.sleep(0.2)
        yield
    finally:
        for descriptor in descriptors:
            os.close(descriptor)  # closing releases the lock


def log(folder, event: str, **fields) -> None:
    """Append an event to the log of a run, log.jsonl, which the run and the server write and nothing rewrites."""
    with open(Path(folder) / "log.jsonl", "a") as file:
        file.write(json.dumps({"time": time.time(), "event": event} | fields, default=str) + "\n")


def prompt(name: str, /, **fields) -> str:
    """The text of prompts/<name>.md with its fields filled in."""
    return (ROOT / "prompts" / f"{name}.md").read_text().format(**fields)


def answer(text: str, key: str, words: tuple[str, ...]) -> str:
    """The word that the line `<key>: <word>` of a report gives, in lower case, or "" if there is none."""
    found = re.search(rf"(?im)^\W*{key}\W*({'|'.join(words)})\b", text)
    return found[1].lower() if found else ""


def run_group(command: list[str], timeout: float, watch=None, **options) -> tuple[int, str, str]:
    """Run a program; its exit code, output with errors, and why it was stopped, or "". It and everything it
    started are killed, with exit code -1, at the timeout, once `watch(process)`, called twice a second, gives
    a reason, and when the program that this one serves (see `end_children_on_exit`) is gone."""
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True, errors="replace", start_new_session=True, **options)  # fmt: skip
    deadline, stopped = time.monotonic() + timeout, ""
    try:
        while not stopped:
            try:
                output = process.communicate(timeout=0.5)[0]  # it keeps the output read so far across calls
                return process.returncode, output or "", ""
            except subprocess.TimeoutExpired:
                pass
            if time.monotonic() >= deadline:
                stopped = f"it took more than {timeout:.0f} s"
            elif PARENT and os.getppid() != PARENT:
                stopped = "the program that asked for it is gone"
            elif watch:
                stopped = watch(process)
    finally:
        if process.returncode is None:
            kill_tree(process.pid)
            process.wait()
        with contextlib.suppress(ProcessLookupError, PermissionError):  # what the program left behind
            os.killpg(process.pid, signal.SIGKILL)
    try:
        output = process.communicate(timeout=10)[0]
    except subprocess.TimeoutExpired:  # a process that escaped still holds the pipes
        output = ""
    return -1, output or "", stopped


def process_tree(pid: int) -> list[psutil.Process]:
    """A process and all its descendants, or none if it has ended."""
    try:
        root = psutil.Process(pid)
        return [root, *root.children(recursive=True)]
    except psutil.Error:
        return []


def kill_tree(pid: int, grace: float = 0) -> None:
    """End a process and all its descendants, which may lie in groups of their own; with `grace`, they
    are asked to end first, and killed after so many seconds."""
    tree = process_tree(pid)
    for signal_, seconds in ([(signal.SIGTERM, grace)] if grace else []) + [(signal.SIGKILL, 5)]:
        for process in tree:
            with contextlib.suppress(psutil.Error):
                process.send_signal(signal_)
        tree = psutil.wait_procs(tree, timeout=seconds)[1]


PARENT = 0  # the process whose end also ends the programs of this one


def end_children_on_exit(serve_parent: bool = False, note=None) -> None:
    """On a request to end, kill every descendant first, so that none is left behind. With `serve_parent`,
    the programs that this process runs also end with its parent; `note(signal name)` records the request."""
    global PARENT
    PARENT = os.getppid() if serve_parent else 0

    def leave(number, _) -> None:
        if note:
            note(signal.Signals(number).name)
        for child in psutil.Process().children():
            kill_tree(child.pid)
        os._exit(143)

    for signal_ in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signal_, leave)
