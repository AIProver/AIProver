"""Sign-in to Claude and Codex from the page.

Each service's own program runs under the user's account, and its login stays where the program
keeps it. Claude shows an address on Anthropic's site and takes the code displayed there back
through `finish`; Codex shows an address and a code to enter there, so nothing returns. No sign-in
code is stored or logged.
"""

import atexit
import contextlib
import fcntl
import json
import os
import pty
import re
import select
import struct
import subprocess
import termios
import threading
import time
from pathlib import Path

from prover.models.clients import child_env
from prover.utils import kill_tree

INSTALL_CLAUDE = "curl -fsSL https://claude.ai/install.sh | bash"
ADDRESS = re.compile(rb"https://\S+/oauth/authorize\?\S+")
COLOR = re.compile(rb"\x1b\[[0-9;]*m")
STATUS_SECONDS = 300
START_SECONDS = 30
FINISH_SECONDS = 60
# Wide enough that a program does not wrap an address.
WINDOW = struct.pack("HHHH", 50, 4000, 0, 0)

lock = threading.Lock()
waiting = None  # the waiting sign-in: Codex's client, or Claude's program and its terminal
statuses: dict[str, tuple[float, str | None]] = {}


class AccountError(Exception):
    """A sign-in that failed, with what the user should read."""


def claude_program() -> str:
    """The program of the SDK, so that sign-in and sessions share one version."""
    from prover.models.claude import PROGRAM

    return str(PROGRAM) if PROGRAM.exists() else "claude"


def read_account(service: str) -> str | None:
    """The account a service's program is signed in to, as text."""
    try:
        if service == "codex":
            from prover.models.codex import connect

            with connect() as codex:
                account = codex.account().account
            return account and (getattr(account.root, "email", None) or account.root.type)
        done = subprocess.run([claude_program(), "auth", "status", "--json"], capture_output=True, text=True, timeout=30)
        status = json.loads(done.stdout)
    except Exception:  # a missing or failing program is an account that is not signed in
        return None
    return (status.get("email") or status.get("authMethod")) if status.get("loggedIn") else None


def account(service: str, fresh: bool = False) -> str | None:
    """The signed-in account, read again every few minutes."""
    read, value = statuses.get(service, (-STATUS_SECONDS, None))
    if fresh or time.monotonic() - read > STATUS_SECONDS:
        value = read_account(service)
        statuses[service] = (time.monotonic(), value)
    return value


@atexit.register
def close() -> None:
    """End the waiting sign-in, if any."""
    global waiting
    if isinstance(waiting, tuple):
        process, terminal = waiting
        kill_tree(process.pid)
        process.wait()
        os.close(terminal)
    elif waiting:
        waiting.close()
    waiting = None


def said(terminal: int) -> bytes:
    """What the program of a sign-in writes within a second; nothing once it has ended, which Linux reports as an error."""
    with contextlib.suppress(OSError):
        if select.select([terminal], [], [], 1)[0]:
            return os.read(terminal, 65536)
    return b""


def start(service: str) -> dict:
    """Start a sign-in; return the address, and for Codex the code to enter."""
    global waiting
    with lock:
        close()
        if service == "codex":
            from prover.models.codex import connect

            waiting = connect()
            try:
                login = waiting.login_chatgpt_device_code()
            except Exception as error:
                close()
                raise AccountError(f"Codex gave no sign-in address: {error}") from error
            return {"url": login.verification_url, "code": login.user_code}
        terminal, program_side = pty.openpty()
        fcntl.ioctl(program_side, termios.TIOCSWINSZ, WINDOW)
        try:
            waiting = subprocess.Popen(
                [claude_program(), "auth", "login"], stdin=program_side, stdout=program_side, stderr=program_side,
                cwd=Path.home(), env=child_env("claude") | {"BROWSER": "/bin/true", "TERM": "dumb"},
                start_new_session=True,
            ), terminal  # fmt: skip
        except FileNotFoundError:
            os.close(terminal)
            raise AccountError(f"`claude` is not installed; install it with: {INSTALL_CLAUDE}") from None
        finally:
            os.close(program_side)
        output, deadline = b"", time.monotonic() + START_SECONDS
        while time.monotonic() < deadline and waiting[0].poll() is None:
            output += said(terminal)
            if address := ADDRESS.search(COLOR.sub(b"", output)):
                return {"url": address[0].decode(), "code": ""}
        close()
        raise AccountError("claude gave no sign-in address")


def finish(code: str) -> None:
    """Give Claude's code to the waiting program, which completes the sign-in."""
    with lock:
        if not isinstance(waiting, tuple):
            raise AccountError("no sign-in is waiting; start again")
        process, terminal = waiting
        os.write(terminal, code.strip().encode() + b"\r")
        deadline = time.monotonic() + FINISH_SECONDS
        while time.monotonic() < deadline and process.poll() is None:
            if b"successful" in said(terminal).lower():  # the program asks for a key once it has signed in
                os.write(terminal, b"\r")
        succeeded = process.poll() == 0
        close()
    if not succeeded:
        raise AccountError("the code was not accepted; start again")
    account("claude", fresh=True)
