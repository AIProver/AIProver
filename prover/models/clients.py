"""What the sessions of all models share."""

import json
import os
import re
import sys
import time
from pathlib import Path

from prover.utils import SOURCE, write_json

SESSION_SECONDS = 3 * 3600  # of a session, unless its run sets another limit
# Longer than the wait for the Lean lock (1200 s) plus a check (600 s).
TOOL_SECONDS = 2100
# The variables the tool server needs from its client.
SERVER_ENV = ("PATH", "HOME", "AIPROVER_RUNS", "AIPROVER_LIBRARIES", "AIPROVER_LEAN", "LEAN_MEMORY_GB", "LEAN_SLOTS",
              "AIPROVER_PAPERS_BEFORE")
# Credentials: provider keys and tokens, kept only for their own provider.
SECRET = re.compile(r"(API_KEY|_TOKEN|SECRET|PASSWORD)$|^(ANTHROPIC|OPENAI)_")
OWN_PREFIXES = {"claude": ("ANTHROPIC_", "CLAUDE_"), "codex": ("OPENAI_", "CODEX_")}


class SessionError(Exception):
    """A client that failed or an account that reached its usage limit."""

    def __init__(self, message: str, cost: float = 0.0):
        super().__init__(message)
        self.cost = cost


def seconds_of(choice: dict) -> float:
    """The time limit of a session of `choice`."""
    return 60 * choice["minutes"] if choice.get("minutes") else SESSION_SECONDS


def files_of(folder: Path) -> set[str]:
    """The files of a session's folder, without its transcript; new ones are results of the session."""
    return {path.name for path in folder.iterdir()} - {"events.jsonl"}


def reply_file(folder: Path) -> Path:
    """Where the reply that the model of a session is writing is shown: beside the folder of the session, in which its
    scripts could place a link under this name."""
    return folder.with_name(f".{folder.name}.reply.json")


class Progress:
    """The reply that a model is writing, of which a file shows the length and the end to the page."""

    def __init__(self, folder: Path):
        self.path = reply_file(folder)
        self.end()

    def add(self, piece: str) -> None:
        self.length += len(piece)
        self.text = (self.text + piece)[-160:]
        if time.monotonic() - self.saved >= 1:
            write_json(self.path, {"length": self.length, "text": self.text})
            self.saved = time.monotonic()

    def end(self) -> None:
        """The reply is whole, and the transcript holds it."""
        self.length, self.text, self.saved = 0, "", 0.0
        self.path.unlink(missing_ok=True)


def child_env(provider: str) -> dict:
    """This process's environment without credentials but the provider's own."""
    keep = OWN_PREFIXES.get(provider, ())
    return {k: v for k, v in os.environ.items() if k.startswith(keep) or not SECRET.search(k)}


def hidden_env(provider: str) -> dict:
    """The variables that blank, in a client that adds them to this process's environment, the others' credentials."""
    kept = child_env(provider)
    return {name: "" for name in os.environ if name not in kept}


def tool_server(tools: dict) -> dict:
    """The command of tools.py as a server of `Tools(**tools)`."""
    return {"command": sys.executable, "args": [str(SOURCE / "tools" / "tools.py"), json.dumps(tools, default=str)]}
