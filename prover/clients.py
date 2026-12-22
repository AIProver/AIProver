"""What the sessions of all models share."""

import json
import os
import re
import sys

from utils import SOURCE

SESSION_SECONDS = 3 * 3600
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
    return {"command": sys.executable, "args": [str(SOURCE / "tools.py"), json.dumps(tools, default=str)]}
