"""The routes of the runs: submit, watch, stop, resume, and delete them, and read their files."""

import contextlib
import functools
import json
import os
import re
import shutil
import tempfile
import time
from datetime import datetime
from pathlib import Path

import starlette.formparsers
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from starlette.background import BackgroundTask

from prover import utils
from prover.lean import lean, library
from prover.models import accounts, clients, models
from prover.server import lifecycle
from prover.server.submission import Submission, refused, release
from prover.stages import run
from prover.utils import json_lines, log, read_json

router = APIRouter()
CONTEXT_BYTES = int(float(os.environ.get("AIPROVER_CONTEXT_GB") or 2) * 2**30)
TAIL_BYTES = 2**18  # of the end of a transcript, read for the live tail of a step
# Starlette spools an uploaded file above 1 MB to a temporary file in /tmp, which may lie in memory; these files go
# to the disk beside the runs instead (starlette/formparsers.py, MultiPartParser.on_headers_finished).
UPLOADS = utils.RUNS / ".uploads"
UPLOADS.mkdir(parents=True, exist_ok=True)
starlette.formparsers.SpooledTemporaryFile = functools.partial(tempfile.SpooledTemporaryFile, dir=UPLOADS)


@router.get("/api/runs")
def list_runs():
    live, rows = lifecycle.live_runs(), []
    for path in sorted(utils.RUNS.glob("*/state.json"), reverse=True):
        state = lifecycle.read_state(path.parent, live)
        steps = state.pop("steps")
        rows.append(state | {"id": path.parent.name, "cost_usd": sum(s["cost_usd"] for s in steps if s["stage"] < 4),
                             "stage": max((s["stage"] for s in steps if s["stage"] < 4), default=0),
                             "stages": len({s["stage"] for s in steps if s["stage"] < 4}),
                             "last": lifecycle.modified(path)})  # fmt: skip
    return rows


@router.post("/api/runs")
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
    folder = utils.RUNS / now.strftime("%Y%m%d_%H%M%S_%f")
    state = body.model_dump() | {"id": folder.name, "model": choice, "lean": release(body.lean),
                                 "created": now.timestamp(), "status": "running", "error": "", "steps": []}  # fmt: skip
    folder.mkdir(parents=True)
    try:
        return lifecycle.launch(folder, state | {"context": add_context(folder / "context")})
    except BaseException:  # a run that did not start leaves no folder
        shutil.rmtree(folder, ignore_errors=True)
        raise


@router.post("/api/runs/{run_id}/rerun")
def rerun(run_id: str):
    """A new run with the settings and the context files of this one."""
    folder = lifecycle.folder_of(run_id)
    state = lifecycle.saved_state(folder)
    state["mode"] = state.get("submitted_mode") or state.get("mode", "full")
    with refused(409):  # settings that a newer version no longer accepts
        body = Submission.model_validate({field: state[field] for field in Submission.model_fields if field in state})

    def copy_context(target) -> list[str]:
        if (folder / "context").is_dir():  # links, since context files are never changed
            shutil.copytree(folder / "context", target, copy_function=os.link)
        return state.get("context", [])

    return start(body, copy_context)


@router.delete("/api/runs/{run_id}")
def delete_run(run_id: str):
    folder = lifecycle.folder_of(run_id)
    with lifecycle.LAUNCHES:  # never between the check and the start of a run
        if str(folder) in lifecycle.live_runs():
            raise HTTPException(409, "stop the run before deleting it")
        shutil.rmtree(folder)
    return {"deleted": run_id}


@router.get("/api/runs/{run_id}")
def get_run(run_id: str):
    """The state, with the Lean release that the run used and, for an interrupted run, the reason."""
    folder = lifecycle.folder_of(run_id)
    state = lifecycle.read_state(folder)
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


@router.get("/api/runs/{run_id}/archive")
def archive(run_id: str):
    """The whole folder of the run as a zip file: its state, log, reports, transcripts, and Lean files."""
    lifecycle.folder_of(run_id)
    # Written beside the uploads rather than in memory, since transcripts can be large, and removed once sent.
    path = shutil.make_archive(str(UPLOADS / f"{run_id}-{time.time_ns()}"), "zip", utils.RUNS, run_id)
    return FileResponse(path, filename=f"run-{run_id}.zip", background=BackgroundTask(os.remove, path))


@router.get("/api/runs/{run_id}/{name}")
def get_file(run_id: str, name: str):
    """The text of a result file of the run, or the report of one step."""
    folder = lifecycle.folder_of(run_id)
    paths = {file: folder / file for file in ("solution.lean", "refutation.lean", "standalone.lean", "informal.md")}
    paths |= {step["name"]: folder / step["name"] / "report.md" for step in lifecycle.read_state(folder, {})["steps"]}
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


@router.get("/api/runs/{run_id}/{name}/tail")
def tail(run_id: str, name: str):
    """The last actions of a step's agent, read from the end of its transcript, events.jsonl, and the end of the
    reply that it is writing."""
    folder = lifecycle.folder_of(run_id)
    if name not in {step["name"] for step in lifecycle.read_state(folder, {})["steps"]}:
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


@router.post("/api/runs/{run_id}/stop")
def stop(run_id: str):
    folder = lifecycle.folder_of(run_id)
    lifecycle.end(folder, "stop requested")
    return lifecycle.read_state(folder)


@router.post("/api/runs/{run_id}/resume")
def resume(run_id: str):
    folder = lifecycle.folder_of(run_id)
    if (state := lifecycle.saved_state(folder))["status"] not in ("interrupted", "error"):
        raise HTTPException(409, "only a stopped or failed run can be resumed")
    lifecycle.end(folder, "resume requested")
    return lifecycle.launch(folder, state | {"status": "running", "error": ""})


@router.post("/api/runs/{run_id}/continue")
def continue_run(run_id: str):
    """Adds a round to the stage 2 of a run that ended open, on the same ledger and from its last referee's report."""
    folder = lifecycle.folder_of(run_id)
    if (state := lifecycle.saved_state(folder))["status"] != "open":
        raise HTTPException(409, "only a run whose stage 2 ended open can continue")
    log(folder, "continue requested")
    return lifecycle.launch(folder, state | {"status": "running", "error": "", "continued": state.get("continued", 0) + 1})


@router.post("/api/runs/{run_id}/skip")
def skip(run_id: str):
    """Starts the run again in formalization mode, from the argument or the accepted refutation at hand, once no stage 3
    step exists."""
    folder = lifecycle.folder_of(run_id)
    state = lifecycle.saved_state(folder)
    if state["status"] not in ("running", "interrupted", "error", "open", "argued", "refuted") or any(
            step["stage"] == 3 for step in state["steps"]):  # fmt: skip
        raise HTTPException(409, "the run cannot skip to formalization")
    lifecycle.end(folder, "skip requested")
    # The submitted mode is kept for a run that starts again with the settings of this one.
    return lifecycle.launch(folder, {"submitted_mode": state.get("mode", "full")} | lifecycle.saved_state(folder)
                  | {"status": "running", "error": "", "mode": "formalize"})  # fmt: skip


@router.post("/api/runs/{run_id}/informalize")
def informalize(run_id: str):
    """Starts the informalization of a proved or disproved run; the result stays as it is."""
    folder = lifecycle.folder_of(run_id)
    if (state := lifecycle.saved_state(folder))["status"] not in ("proved", "disproved"):
        raise HTTPException(409, "only a finished run with a result in Lean can be informalized")
    log(folder, "informalization requested")
    return lifecycle.launch(folder, state | {"informal": "running", "informal_error": ""})
