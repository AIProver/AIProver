"""AIProver v2 web server: submit a statement, watch, stop, skip, and resume its run.

There is no authentication, so only the local machine may address it.
"""
import contextlib
import functools
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Literal

import psutil
import starlette.formparsers
from fastapi import Body, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from starlette.background import BackgroundTask
from starlette.middleware.trustedhost import TrustedHostMiddleware

from prover.utils import (
    ROOT,
    RUNS,
    SOURCE,
    WEB,
    json_lines,
    kill_tree,
    log,
    read_json,
    write_json,
)


def load_env(path):
    """Sets the variables of a NAME=value file that are not set already."""
    for line in path.read_text().splitlines() if path.is_file() else []:
        name, equals, value = line.strip().partition("=")
        if equals and not name.startswith("#"):
            os.environ.setdefault(name.strip(), value.strip().strip("'\""))


load_env(ROOT / ".env")

from prover import sandbox
from prover.lean import gates, lean, library
from prover.models import accounts, clients, models
from prover.server import processes, releases
from prover.stages import run

RUN_PY, TOOLS = processes.RUN_PY, SOURCE / "tools" / "tools.py"
TERMINATE_SECONDS = 20
MAX_USD = 1000  # the most that the page may set as the limit of one stage
MAX_RUNS = int(os.environ.get("AIPROVER_MAX_RUNS") or 4)  # runs in progress at once
LAUNCHES = threading.Lock()  # one check and start of a run process at a time, so that a run never runs twice
CONTEXT_BYTES = int(float(os.environ.get("AIPROVER_CONTEXT_GB") or 2) * 2**30)
TAIL_BYTES = 2**18  # of the end of a transcript, read for the live tail of a step
INSTALLS = threading.Lock()  # one check and start of an installation at a time
Service = Literal["claude", "codex"]


@contextlib.asynccontextmanager
async def lifespan(_):
    threading.Thread(target=sweep, daemon=True).start()
    yield


app = FastAPI(title="AIProver v2", lifespan=lifespan)
# Starlette compares the host without its port.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
app.mount("/static", StaticFiles(directory=WEB))
# Starlette spools an uploaded file above 1 MB to a temporary file in /tmp, which may lie in memory; these files go
# to the disk beside the runs instead (starlette/formparsers.py, MultiPartParser.on_headers_finished).
UPLOADS = RUNS / ".uploads"
UPLOADS.mkdir(parents=True, exist_ok=True)
starlette.formparsers.SpooledTemporaryFile = functools.partial(tempfile.SpooledTemporaryFile, dir=UPLOADS)


@app.middleware("http")
async def guard(request, call_next):
    """Refuses a change requested by another web site, since a page that the browser shows may send requests to
    this address, and a request larger than the context files allow before its body is read."""
    origin = request.headers.get("origin")
    if request.method not in ("GET", "HEAD") and origin and origin != f"{request.url.scheme}://{request.headers.get('host')}":
        return JSONResponse({"detail": "requests from other sites are refused"}, status_code=403)
    if int(request.headers.get("content-length") or 0) > CONTEXT_BYTES + 2**20:
        return JSONResponse({"detail": f"the files exceed {CONTEXT_BYTES / 2**30:g} GB"}, status_code=413)
    return await call_next(request)


@app.exception_handler(FileNotFoundError)
def run_deleted(request, error):  # a run deleted while a request on it was answered
    return JSONResponse({"detail": "no such run"}, status_code=404)


@app.exception_handler(accounts.AccountError)
def account_failed(request, error):
    return JSONResponse({"detail": str(error)}, status_code=400)


@contextlib.contextmanager
def refused(status: int):
    """Answers a ValueError of the block, which gives the reason of a refusal, with the HTTP status `status`."""
    try:
        yield
    except ValidationError as error:  # its own text names each field with a link to the documentation
        raise HTTPException(status, "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors()))
    except ValueError as error:
        raise HTTPException(status, str(error))


class Submission(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    title: str = Field("", max_length=120)  # by default the page shows the statement's first words
    statement: str = ""  # by default the theorem of `formal`
    formal: str = ""  # the statement in Lean, which is then proved as it is
    notes: str = ""
    model: dict[str, str]
    usd: float = Field(gt=0, le=MAX_USD, strict=True)
    mode: str = "full"
    library: str = ""
    lean: str = ""  # a Lean release; by default the pinned one
    turns: int | None = Field(None, ge=2, le=10_000)  # of a session: replies of the model, and for Codex tool calls
    minutes: int | None = Field(None, ge=1, le=1440)  # of a session

    @model_validator(mode="after")
    def complete(self):
        """A statement of spaces or invisible characters, such as U+200B, would start a run on nothing."""
        visible = lambda text: any(c.isprintable() and not c.isspace() for c in text)
        if visible(self.formal):
            if self.mode == "prove":
                raise ValueError("a Lean statement needs a mode that formalizes")
            try:
                self.formal, theorem = gates.given_statement(self.formal)
            except ValueError as error:
                raise ValueError(f"the Lean statement cannot be used: {error}") from None
            self.statement = self.statement if visible(self.statement) else theorem
        elif not visible(self.statement):
            raise ValueError("the statement is empty")
        return self


class Model(BaseModel):
    name: str
    model: str
    api_base: str = ""
    api_key: str = ""
    input_price: float | None = Field(None, ge=0, allow_inf_nan=False)  # US dollars per million tokens
    output_price: float | None = Field(None, ge=0, allow_inf_nan=False)
    max_tokens: int | None = Field(None, ge=1)  # of one reply
    context: int | None = Field(None, ge=1)  # tokens; by default what the server tells
    replace: bool = False  # the model of this name


class Endpoint(BaseModel):
    api_base: str
    api_key: str = ""
    name: str = ""  # of the model that is edited, whose key serves at the same address


def release(name: str) -> str:
    """The installed Lean release `name`, by default the pinned one."""
    if (name := name or lean.PINNED) not in lean.installed():
        raise HTTPException(400, f"the Lean release {name!r} is not installed; Setup installs it")
    return name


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
    if not re.fullmatch(r"[0-9_]+", run_id) or not (RUNS / run_id).is_dir():
        raise HTTPException(404, "no such run")
    return RUNS / run_id


def saved_state(folder) -> dict:
    """The state of a run that is to start again, as `read_state` shows it; 409 if it cannot be read."""
    if (state := read_state(folder)).get("unreadable"):
        raise HTTPException(409, state["error"])
    return state


def launch(folder, state: dict | None = None) -> dict | None:
    """Save the run's `state`, if given, and start the run in a session of its own, so that it outlives this server;
    409 if it runs already, 429 if as many runs as allowed are in progress."""
    with LAUNCHES:  # Popen returns after the program started, so the next check sees it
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
        if (str(TOOLS) in command or Path(command[0] if command else "").name == "claude") and RUNS.resolve() in place.parents:
            sessions.append((process, RUNS / place.relative_to(RUNS.resolve()).parts[0]))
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


PAGES = {"/": "landing.html", "/runs": "index.html", "/guide": "guide.html"}


@app.get("/")
@app.get("/runs")
@app.get("/guide")
def page(request: Request):
    return FileResponse(WEB / PAGES[request.url.path])


@app.get("/api/models")
def get_models():
    return models.catalog()


@app.post("/api/models")
def add_model(body: Model):
    """Checks and stores a model of another provider; the check waits for replies, so this route is not async."""
    with refused(400):
        models.add_model(body.model_dump(exclude={"replace"}), body.replace)
    return models.catalog()


@app.post("/api/models/find")
def find_models(body: Endpoint):
    """The models that the server at an address lists."""
    with refused(400):
        return models.find_models(body.api_base, body.api_key, body.name)


@app.post("/api/models/test")
def test_model(name: str):
    with refused(400):
        models.test_model(models.entry_of(name))
    return {}


@app.delete("/api/models")
def remove_model(name: str):  # in the query, since a name may hold a slash
    with refused(400):
        models.remove_model(name)
    return models.catalog()


@app.get("/api/releases/state")
def release_state():
    return releases.overview()


@app.get("/api/releases/offered")
def offered_releases():
    """The releases that can be installed; the list waits for GitHub at most a few seconds, so this route is not async."""
    return releases.offered()


@app.post("/api/releases/{name}")
def install_release(name: str):
    """Starts the installer of a release in the background; the page then polls the state."""
    with INSTALLS, refused(409):
        process = releases.start(name)
    threading.Thread(target=process.wait, daemon=True).start()  # a child that nobody waits for stays as a zombie
    return releases.overview()


@app.delete("/api/releases/{name}")
def remove_release(name: str):
    live = {read_json(Path(folder) / "state.json").get("lean") or lean.PINNED for folder in live_runs()}
    with INSTALLS, refused(409):
        releases.remove(name, live, {library.release_of(n) for n in library.names()})
    return releases.overview()


@app.get("/api/libraries")
def list_libraries():
    return library.names()


@app.post("/api/libraries")
def add_library(name: str = Body(), text: str = Body(), version: str = Body("", alias="lean")):
    """Checks and stores a library; the check compiles its Lean file, so this route is not async."""
    with refused(400):
        library.add(name, text, release(version))
    return library.names()


@app.get("/api/runs")
def list_runs():
    live, rows = live_runs(), []
    for path in sorted(RUNS.glob("*/state.json"), reverse=True):
        state = read_state(path.parent, live)
        steps = state.pop("steps")
        rows.append(state | {"id": path.parent.name, "cost_usd": sum(s["cost_usd"] for s in steps if s["stage"] < 4),
                             "stage": max((s["stage"] for s in steps if s["stage"] < 4), default=0),
                             "stages": len({s["stage"] for s in steps if s["stage"] < 4}),
                             "last": modified(path)})  # fmt: skip
    return rows


@app.post("/api/runs")
def submit(submission: str = Form(), context: list[UploadFile] = File(default=[])):
    """A run of the JSON `submission`, with the context files as parts of the same form, streamed to disk under safe
    names."""
    with refused(422):
        body = Submission.model_validate_json(submission)
    if sum(upload.size or 0 for upload in context) > CONTEXT_BYTES:
        raise HTTPException(413, f"the files exceed {CONTEXT_BYTES / 2**30:g} GB")
    files = {}
    for upload in context:  # safe names of at most 100 bytes, numbered when two coincide
        stem, suffix = os.path.splitext(re.sub(r"[^\w.+-]", "_", Path(upload.filename or "").name).lstrip("."))
        # Cut by bytes, the measure of the file system's limit of 255.
        stem, suffix = (part.encode()[:size].decode(errors="ignore") for part, size in ((stem, 90), (suffix, 10)))
        name = stem + suffix or "file"
        for number in range(2, len(context) + 2):
            if name.lower() not in map(str.lower, files):
                break
            name = f"{stem}-{number}{suffix}"
        files[name] = upload

    def save(target) -> list[str]:
        for name, upload in files.items():
            target.mkdir(exist_ok=True)
            with open(target / name, "wb") as output:
                shutil.copyfileobj(upload.file, output)
        return sorted(files)

    return start(body, save)


def start(body: Submission, add_context) -> dict:
    """Starts a run of `body` once its settings are valid; `add_context(folder)` writes the context files there
    and returns their names."""
    with refused(400):
        choice = models.validate(body.model)
    if choice["provider"] != "litellm" and not accounts.account(choice["provider"]):
        # On a 401, the page opens Setup with the reason.
        raise HTTPException(401, f"The run did not start: sign in to {choice['provider'].title()} to use this model.")
    if body.mode not in run.MODES:
        raise HTTPException(400, f"unknown mode {body.mode!r}")
    if body.library and body.library not in library.names():
        raise HTTPException(400, f"unknown library {body.library!r}")
    now = datetime.now()
    folder = RUNS / now.strftime("%Y%m%d_%H%M%S_%f")
    state = body.model_dump() | {"id": folder.name, "model": choice, "lean": release(body.lean),
                                 "created": now.timestamp(), "status": "running", "error": "", "steps": []}  # fmt: skip
    folder.mkdir(parents=True)
    try:
        return launch(folder, state | {"context": add_context(folder / "context")})
    except BaseException:  # a run that did not start leaves no folder
        shutil.rmtree(folder, ignore_errors=True)
        raise


@app.post("/api/runs/{run_id}/rerun")
def rerun(run_id: str):
    """A new run with the settings and the context files of this one."""
    folder = folder_of(run_id)
    state = saved_state(folder)
    state["mode"] = state.get("submitted_mode") or state.get("mode", "full")
    with refused(409):  # settings that a newer version no longer accepts
        body = Submission.model_validate({field: state[field] for field in Submission.model_fields if field in state})

    def copy_context(target) -> list[str]:
        if (folder / "context").is_dir():  # links, since context files are never changed
            shutil.copytree(folder / "context", target, copy_function=os.link)
        return state.get("context", [])

    return start(body, copy_context)


@app.delete("/api/runs/{run_id}")
def delete_run(run_id: str):
    folder = folder_of(run_id)
    with LAUNCHES:  # never between the check and the start of a run
        if str(folder) in live_runs():
            raise HTTPException(409, "stop the run before deleting it")
        shutil.rmtree(folder)
    return {"deleted": run_id}


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    """The state, with the Lean release that the run used and, for an interrupted run, the reason."""
    folder = folder_of(run_id)
    state = read_state(folder)
    logged = json_lines((folder / "log.jsonl").read_text()) if (folder / "log.jsonl").is_file() else []
    starts = [i for i, e in enumerate(logged) if e.get("event") in ("run started", "informalization started")]
    if not state.get("lean"):  # a run from before releases were recorded used the pinned one of its day
        toolchain = logged[starts[-1]].get("versions", {}).get("lean", "") if starts else ""
        state["lean"] = toolchain.split(":")[-1] or lean.PINNED
    if "interrupted" in (state["status"], state.get("informal")):
        found = {e.get("event"): e for e in logged[starts[-1] if starts else 0:]}  # since the run last started
        signal = found.get("run ended by signal", {}).get("signal")
        state["interruption"] = (
            "stopped from the page" if "stop requested" in found
            else f"ended by the signal {signal}, sent from outside the page or at a shutdown of the machine" if signal
            else "the process ended without finishing, for example at a restart of the machine or when memory ran out")
    return state


@app.get("/api/runs/{run_id}/archive")
def archive(run_id: str):
    """The whole folder of the run as a zip file: its state, log, reports, transcripts, and Lean files."""
    folder_of(run_id)
    # Written beside the uploads rather than in memory, since transcripts can be large, and removed once sent.
    path = shutil.make_archive(str(UPLOADS / f"{run_id}-{time.time_ns()}"), "zip", RUNS, run_id)
    return FileResponse(path, filename=f"run-{run_id}.zip", background=BackgroundTask(os.remove, path))


@app.get("/api/runs/{run_id}/{name}")
def get_file(run_id: str, name: str):
    """The text of a result file of the run, or the report of one step."""
    folder = folder_of(run_id)
    paths = {file: folder / file for file in ("solution.lean", "refutation.lean", "standalone.lean", "informal.md")}
    paths |= {step["name"]: folder / step["name"] / "report.md" for step in read_state(folder, {})["steps"]}
    if name not in paths or not paths[name].is_file():
        raise HTTPException(404, "not available")
    return PlainTextResponse(paths[name].read_text(errors="replace"))


def actions(event: dict) -> list[str]:
    """What an agent said and which tools it called in one event of a transcript, as written by the clients of
    Claude (claude.py), Codex (codex.py), and other models (hosted.py)."""
    def call(name, arguments) -> str:  # a path argument shows as its file name
        with contextlib.suppress(TypeError, ValueError):  # other models give the arguments as JSON text
            arguments = json.loads(arguments)
        values = arguments.values() if isinstance(arguments, dict) else [arguments]
        return " ".join([str(name)] + [Path(v).name if str(v).startswith("/") else str(v) for v in values])

    if event.get("type") == "AssistantMessage":
        return [call(b["name"].split("__")[-1], b.get("input")) if "name" in b else b.get("text", "") for b in event["content"]]
    if event.get("role") == "assistant":
        return [event.get("content") or ""] + [call(c["function"]["name"], c["function"]["arguments"])
                                               for c in event.get("tool_calls") or []]  # fmt: skip
    return {"agentMessage": [event.get("text", "")], "mcpToolCall": [call(event.get("tool"), event.get("arguments"))],
            "commandExecution": [event.get("command", "")]}.get(event.get("type"), [])  # fmt: skip


@app.get("/api/runs/{run_id}/{name}/tail")
def tail(run_id: str, name: str):
    """The last actions of a step's agent, read from the end of its transcript, events.jsonl, and the end of the
    reply that it is writing."""
    folder = folder_of(run_id)
    if name not in {step["name"] for step in read_state(folder, {})["steps"]}:
        raise HTTPException(404, "no such step")
    lines = []
    with contextlib.suppress(FileNotFoundError), open(folder / name / "events.jsonl", "rb") as file:
        file.seek(max(0, file.seek(0, os.SEEK_END) - TAIL_BYTES))
        for event in json_lines(file.read().decode(errors="replace")):  # a cut first or last line is skipped
            with contextlib.suppress(TypeError, KeyError, AttributeError):  # an event of an unexpected shape
                lines += [" ".join(text.split())[:200] for text in actions(event) if text.strip()]
    with contextlib.suppress(OSError, ValueError):  # no reply is being written
        written = read_json(clients.reply_file(folder / name))
        lines.append(f"Writing, {written['length']:,} characters so far: …{' '.join(written['text'].split())}")
    return lines[-6:]


@app.post("/api/runs/{run_id}/stop")
def stop(run_id: str):
    folder = folder_of(run_id)
    end(folder, "stop requested")
    return read_state(folder)


@app.get("/api/processes")
def list_processes():
    return processes.snapshot()


@app.post("/api/processes/{pid}/kill")
def kill_process(pid: int):
    """Kill a process of the app and its descendants; the root of a run is stopped as the Stop button does."""
    if pid == os.getpid():
        raise HTTPException(409, "the server cannot be killed from its own page")
    if not (found := processes.find(processes.snapshot(), pid)):
        raise HTTPException(404, "no such process of the app")
    if found["kind"] == "run" and found["pid"] == pid:
        return stop(found["run"])
    kill_tree(pid, grace=2)
    return {"killed": pid}


@app.post("/api/runs/{run_id}/resume")
def resume(run_id: str):
    folder = folder_of(run_id)
    if (state := saved_state(folder))["status"] not in ("interrupted", "error"):
        raise HTTPException(409, "only a stopped or failed run can be resumed")
    end(folder, "resume requested")
    return launch(folder, state | {"status": "running", "error": ""})


@app.post("/api/runs/{run_id}/continue")
def continue_run(run_id: str):
    """Adds a round to the stage 2 of a run that ended open, on the same ledger and from its last referee's report."""
    folder = folder_of(run_id)
    if (state := saved_state(folder))["status"] != "open":
        raise HTTPException(409, "only a run whose stage 2 ended open can continue")
    log(folder, "continue requested")
    return launch(folder, state | {"status": "running", "error": "", "continued": state.get("continued", 0) + 1})


@app.post("/api/runs/{run_id}/skip")
def skip(run_id: str):
    """Starts the run again in formalization mode, from the argument at hand, once no stage 3 step exists."""
    folder = folder_of(run_id)
    state = saved_state(folder)
    if state["status"] not in ("running", "interrupted", "error", "open", "argued") or any(
            step["stage"] == 3 for step in state["steps"]):  # fmt: skip
        raise HTTPException(409, "the run cannot skip to formalization")
    end(folder, "skip requested")
    # The submitted mode is kept for a run that starts again with the settings of this one.
    return launch(folder, {"submitted_mode": state.get("mode", "full")} | saved_state(folder)
                  | {"status": "running", "error": "", "mode": "formalize"})  # fmt: skip


@app.post("/api/runs/{run_id}/informalize")
def informalize(run_id: str):
    """Starts the informalization of a proved or disproved run; the result stays as it is."""
    folder = folder_of(run_id)
    if (state := saved_state(folder))["status"] not in ("proved", "disproved"):
        raise HTTPException(409, "only a finished run with a result in Lean can be informalized")
    log(folder, "informalization requested")
    return launch(folder, state | {"informal": "running", "informal_error": ""})


@app.get("/api/accounts/{service}")
def get_account(service: Service):
    return {"account": accounts.account(service, fresh=True)}


@app.post("/api/accounts/{service}")
def sign_in(service: Service):
    return accounts.start(service)


@app.post("/api/accounts/claude/code")
def finish_sign_in(value: str = Body(embed=True)):
    accounts.finish(value)
    return {"account": accounts.account("claude")}
