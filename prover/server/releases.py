"""The installation of Lean releases from the page: the releases offered, an installer that runs apart from the
server, its status, and the removal of a release.

    python releases.py RELEASE    installs a release and the indexes of its declarations, recording its status

The installer records its phase (project, download, check, index, embeddings, done, or failed), error, and pid in
`install.json` of the release's project, so that the status outlives a server restart, and its output in `install.log`.
"""

import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import psutil

from prover.lean import lean
from prover.tools import embed, search
from prover.utils import LEAN_DIR, SOURCE, locked, read_json, tail, write_json

INSTALLER = str(SOURCE / "server" / "releases.py")
RELEASES = LEAN_DIR / "releases"
INSTALL_LOCK = RELEASES / ".install.lock"
RELEASE_BYTES = int(8.3 * 2**30)  # the compiled Mathlib of a release, about 7 GB, and its indexes, about 1.3 GB
FINAL = ("done", "failed")
LIST_SECONDS = 8  # longest wait for the list of tags of one repository
LIST_TTL = 6 * 3600
REPOSITORIES = ("https://github.com/leanprover-community/mathlib4", "https://github.com/leanprover/lean4")
_offered: dict = {}  # the releases offered, and when they were listed


def _tags(repository: str) -> set[str]:
    """The stable release tags of a git repository."""
    output = subprocess.run(["git", "ls-remote", "--tags", repository], capture_output=True, text=True,
                            timeout=LIST_SECONDS, check=True).stdout  # fmt: skip
    names = (line.rsplit("refs/tags/", 1)[-1] for line in output.splitlines())
    return {name for name in names if lean.RELEASE.fullmatch(name)}


def offered() -> dict:
    """The releases of Mathlib that also exist as Lean releases, newest first, listed at most every LIST_TTL
    seconds; with `error` when the list could not be fetched."""
    if time.time() - _offered.get("time", 0) > LIST_TTL:
        try:
            mathlib, toolchains = (_tags(repository) for repository in REPOSITORIES)
        except (OSError, subprocess.SubprocessError) as error:
            return {"releases": _offered.get("releases", []), "error": f"the list of releases is unavailable: {error}"}
        key = lambda name: tuple(map(int, name[1:].split(".")))
        _offered.update(time=time.time(), releases=sorted(mathlib & toolchains, key=key, reverse=True))
    return {"releases": _offered["releases"], "error": ""}


def _alive(pid: int) -> bool:
    """Whether `pid` is an installer that still runs; a pid reused by another program does not count."""
    try:
        process = psutil.Process(pid)  # ./setup starts the installer by a relative path
        named = any(Path(part).name == "releases.py" for part in process.cmdline())
        return process.status() != psutil.STATUS_ZOMBIE and named
    except psutil.Error:
        return False


def status(release: str) -> dict:
    """The status of the installation of `release`; an installation whose process is gone has failed."""
    path = RELEASES / release / "install.json"
    ready = (RELEASES / release / "ready").exists()  # a release installed by an earlier version has no status
    state = read_json(path) if path.exists() else {"phase": "done" if ready else "failed", "error": "incomplete"}
    if state["phase"] not in FINAL and not _alive(state.get("pid", 0)):
        state |= {"phase": "failed", "error": "the installation was interrupted"}
    log = RELEASES / release / "install.log"
    return {"release": release, "log": tail(log.read_text(errors="replace"), 400) if log.exists() else ""} | state


def overview() -> dict:
    """The installed releases with their indexes, the installations that are not done, and the space for more."""
    installations = [status(path.name) for path in sorted(RELEASES.glob("v*")) if path.is_dir()]
    return {"pinned": lean.PINNED,
            "installed": [{"name": name, "indexed": search.indexed(lean.lean_dir(name))} for name in lean.installed()],
            "installations": [state for state in installations if state["phase"] != "done"],
            "free_bytes": shutil.disk_usage(LEAN_DIR).free, "release_bytes": RELEASE_BYTES}  # fmt: skip


def installing() -> str | None:
    """The release being installed, if any."""
    folders = sorted(RELEASES.glob("v*"))
    return next((p.name for p in folders if p.is_dir() and status(p.name)["phase"] not in FINAL), None)


def start(release: str) -> subprocess.Popen:
    """Start the installer of `release` in a session of its own, so that it outlives the server; the caller
    holds the guard against a second installation. ValueError if the release cannot be installed now."""
    if not lean.RELEASE.fullmatch(release) or release in lean.installed():
        raise ValueError(f"{release!r} is not a release such as v4.28.0 that is not installed yet")
    if (other := installing()) is not None:
        raise ValueError(f"the release {other} is being installed; one installation runs at a time")
    if shutil.disk_usage(LEAN_DIR).free < RELEASE_BYTES:
        raise ValueError(f"a release needs about {RELEASE_BYTES / 2**30:.1f} GB of free disk space")
    folder = RELEASES / release
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "install.json"
    path.unlink(missing_ok=True)
    with open(folder / "install.log", "wb") as log:
        process = subprocess.Popen([sys.executable, INSTALLER, release], cwd=LEAN_DIR.parent, stdin=subprocess.DEVNULL,
                                   stdout=log, stderr=subprocess.STDOUT, start_new_session=True)  # fmt: skip
    # The first status is created exclusively, so that it never replaces a status the installer wrote already.
    with contextlib.suppress(FileExistsError), open(path, "x") as file:
        json.dump({"phase": "project", "error": "", "pid": process.pid, "started": time.time()}, file)
    return process


def remove(release: str, live_releases: set[str], library_releases: set[str]) -> None:
    """Delete the project of `release` unless it is pinned, being installed, or used by a live run or a library."""
    if release == lean.PINNED:
        raise ValueError(f"the pinned release {release} cannot be removed")
    if not lean.RELEASE.fullmatch(release) or not (RELEASES / release).is_dir():
        raise ValueError(f"there is no release {release!r} to remove")
    reasons = {"it is being installed": installing() == release, "a running run uses it": release in live_releases,
               "a library belongs to it": release in library_releases}  # fmt: skip
    if reason := next((reason for reason, refused in reasons.items() if refused), None):
        raise ValueError(f"the release {release} cannot be removed: {reason}")
    shutil.rmtree(RELEASES / release)


def install(release: str) -> None:
    """Install `release` and index its declarations, recording each phase; one installation runs at a time."""
    folder, started = RELEASES / release, {"pid": os.getpid(), "started": time.time()}
    report = lambda phase, error="": write_json(folder / "install.json", started | {"phase": phase, "error": error})
    RELEASES.mkdir(parents=True, exist_ok=True)
    with locked(INSTALL_LOCK, 0):  # TimeoutError while another installation runs
        try:
            lean.install(release, phase=report)  # which validates the name before it writes the folder
            report("index")
            search.build_index(lean.lean_dir(release))  # under the Lean lock and memory limit of Lean checks
            report("embeddings")
            try:  # without them, search_mathlib ranks by keywords alone
                if not embed.download(lean.lean_dir(release), release):
                    print(f"The dataset has no embedding index of {release}.")
            except OSError as error:
                print(f"The embedding index of {release} was not downloaded: {error}", file=sys.stderr)
            (folder / "ready").touch()  # runs are offered the release only with its index
        except BaseException as error:
            if folder.is_dir():
                report("failed", str(error) or type(error).__name__)
            raise
        report("done")


if __name__ == "__main__":
    install(sys.argv[1])
