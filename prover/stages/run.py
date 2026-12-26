"""One run of the prover: its recorded steps, and its stages in order.

Usage: python run.py FOLDER, which also resumes a run. The folder holds state.json and one
folder per step. The mode of a run is `full`; `prove`, which ends with an accepted argument
(argue.py); or `formalize`, which starts from the argument at hand (formalize.py).
"""

import contextlib
import os
import platform
import shutil
import sys
import threading
import time
import traceback
from importlib import metadata
from pathlib import Path

import pypdf

from prover import utils
from prover.lean import lean, library
from prover.models import models
from prover.models.clients import SessionError
from prover.stages import argue, formalize, informalize

MODES = ("full", "prove", "formalize")
ERROR_CHARS = 4000  # of an error in the state; the log keeps all of it


class Undecided(SessionError):
    """A report that does not state the outcome that it was asked for."""


class Run:
    def __init__(self, folder: Path):
        self.folder, self.lock = folder, threading.Lock()
        self.state = utils.read_json(folder / "state.json")
        self.library, self.library_note = None, ""

    def save(self, **changes) -> None:
        with self.lock:
            self.state |= changes
            utils.write_json(self.folder / "state.json", self.state)

    @property
    def source(self) -> str:
        """The statement as the prompts show it, with the Lean statement that the user gave, if any."""
        formal = self.state.get("formal")
        return self.state["statement"] + (f"\n\nThis Lean theorem states it and decides its meaning:\n```lean\n{formal}```" if formal else "")

    def accepted(self, outcome: str) -> bool:
        """Whether a referee accepted an "argument" for the statement or found it "refuted"."""
        return any(s.get("outcome") == outcome for s in self.state["steps"])

    def finished(self, name: str) -> str | None:
        """The report of a step done earlier, if any."""
        report = self.folder / name / "report.md"
        done = any(s["name"] == name and s["status"] == "done" for s in self.state["steps"])
        return report.read_text() if done and report.exists() else None

    def build_library(self) -> Path | None:
        """The chosen library, joined by the Lean files of the context. A library of another release that does not
        compile on the run's release joins the context as text instead, since its ideas may still serve."""
        name = self.state.get("library")
        text = (utils.LIBRARIES / f"{name}.lean").read_text() if name else "import Mathlib"
        context = [path.read_text() for path in sorted((self.folder / "context").glob("*.lean"))]
        try:
            return library.build(library.combine([text, *context]))
        except ValueError as error:
            if not name or library.release_of(name) == lean.release_name():
                raise ValueError(f"the library with the Lean files of the context does not build: {error}") from None
        self.log("library read as text", library=name, release=library.release_of(name))
        (self.folder / "context").mkdir(exist_ok=True)
        utils.write_atomic(self.folder / "context" / f"{name}.library.txt", text)
        try:
            built = library.build(library.combine(["import Mathlib", *context])) if context else None
        except ValueError as error:
            raise ValueError(f"the Lean files of the context do not build: {error}") from None
        self.save(library_text=f"{name}.library.txt")  # only once the run's own library is settled
        return built

    def prepare_context(self) -> None:
        """Write beside each PDF of the context its text, once; build the library at the run's start; and
        describe both in `library_note`, a paragraph of the prompts."""
        context = self.folder / "context"
        for pdf in context.glob("*.pdf"):
            text = pdf.with_name(pdf.name + ".txt")
            if text.exists():
                continue
            try:
                utils.write_atomic(text, "\n\n".join(page.extract_text() or "" for page in pypdf.PdfReader(pdf).pages))
            except Exception as error:  # a damaged PDF stays without text
                text.write_text(f"[the text of this PDF could not be read: {error}]")
        state = self.state
        if not state.get("library_build") and not state.get("library_text") and (state.get("library") or [*context.glob("*.lean")]):
            self.save(library_build=str(self.build_library() or ""))
        self.library = state.get("library_build") or None
        self.library_note = library.note(self.library) if self.library else ""
        if state.get("library_text"):
            self.library_note += (f"\nThe library {state['library']} was written for Lean {library.release_of(state['library'])} "
                                  "and does not compile on this run's release, so it cannot be imported; its text, the "
                                  f"file `{context / state['library_text']}`, may still guide the work, but its "
                                  "declarations must be restated in any Lean file that needs them.\n")
        if files := sorted(path for path in context.rglob("*") if path.is_file()):
            self.library_note += ("\nThe user gave these files for this run, which `read_file` and `list_files` read; a "
                                  "`.txt` file beside a PDF holds its text, and the Lean files are part of the library:\n"
                                  + "".join(f"- {path} ({path.stat().st_size} bytes)\n" for path in files))

    def log(self, event: str, **fields) -> None:
        with self.lock:
            utils.log(self.folder, event, **fields)

    def reject(self, name: str, problem: str) -> None:
        """Record, once also across resumptions, that the checks refused the result of a finished step."""
        step = next(s for s in self.state["steps"] if s["name"] == name)
        if step["outcome"] != "rejected":
            self.log("attempt rejected", step=name, problem=problem)
            step.update(outcome="rejected", error=problem)
            self.save()

    def spent(self, stage: int) -> float:
        return sum(s["cost_usd"] for s in self.state["steps"] if s["stage"] == stage)

    def limit(self, stage: int) -> float:
        """The most that `stage` may spend: the limit per stage, and one round's share for each continued round."""
        return self.state["usd"] * argue.rounds(self, stage) / argue.ROUNDS[stage] if stage in argue.ROUNDS \
            else self.state["usd"]

    def ask(self, name: str, label: str, prompt: str, usd: float, tools: dict | None = None,
            files: dict | None = None, verdict: tuple[str, tuple[str, ...]] | None = None) -> str:
        """The report of the step `name`: one session of the run's model, or what it left earlier.
        With `verdict`, a key and its words, the report must have a line `<key>: <word>`; a session that ends without
        one is asked once more, and the step then fails, whereas one stopped at a limit has no outcome.
        `files` are written to its folder first; the first character of `name` is its stage."""
        if (report := self.finished(name)) is not None:
            return report
        try:
            return self.step(name, label, prompt, usd, tools, files, verdict)
        except Undecided:
            return self.step(name, label, prompt, usd, tools, files, verdict)

    def step(self, name: str, label: str, prompt: str, usd: float, tools, files, verdict) -> str:
        """One session of `ask`, recorded as the step `name`."""
        folder = self.folder / name
        stage = int(name[0])
        entry = {"name": name, "stage": stage, "label": label, "status": "running", "outcome": "",
                 "cost_usd": 0.0, "started": time.time(), "ended": None, "error": "", "limit": ""}  # fmt: skip
        with self.lock:  # agents of a round add their steps at once
            # A step that runs again keeps the cost of its earlier attempts and gets at most what its stage has left.
            earlier = sum(s["cost_usd"] for s in self.state["steps"] if s["name"] == name)
            # The budgets of the stage's running steps are reserved, so that parallel agents stay within the limit.
            reserved = sum(s.get("budget", 0) for s in self.state["steps"] if s["stage"] == stage and s["status"] == "running")
            usd = min(usd, self.limit(stage) - self.spent(stage) - reserved)
            if usd < 0.01:
                raise RuntimeError(f"stage {stage} has spent its limit of ${self.limit(stage):.2f}")
            entry.update(cost_usd=earlier, budget=usd)
            self.state["steps"] = [s for s in self.state["steps"] if s["name"] != name] + [entry]
        self.save()
        self.log("step started", step=name, usd=usd)
        try:
            shutil.rmtree(folder, ignore_errors=True)
            folder.mkdir()
            for filename, content in (files or {}).items():
                (folder / filename).write_text(content)
            choice = self.state["model"] | {k: self.state[k] for k in models.LIMITS if self.state.get(k)}
            report, cost, limit = models.session(choice, prompt, folder, usd, tools)
            (folder / "report.md").write_text(report)
            outcome = utils.answer(report, *verdict) if verdict else ""
            if verdict and not outcome and not limit:
                raise Undecided(f"the report does not state its {verdict[0]}, so that it decides nothing", cost)
            self.log("step done", step=name, cost_usd=cost, limit=limit)
            entry.update(status="done", cost_usd=earlier + cost, outcome=outcome, limit=limit)
            return report
        except Exception as error:
            entry.update(status="failed", error=utils.tail(str(error), ERROR_CHARS),
                         cost_usd=earlier + getattr(error, "cost", 0.0))
            self.log("step failed", step=name, error=str(error), kind=type(error).__name__,
                     cost_usd=entry["cost_usd"], traceback=traceback.format_exc())  # fmt: skip
            raise
        finally:
            entry.update(ended=time.time())
            self.save()

    def go(self) -> None:
        # The Lean release of the run, which its tool servers inherit; a run without one uses the pinned release.
        os.environ["AIPROVER_LEAN"] = self.state.get("lean", "")
        # A step still marked as running was cut off with the process that ran it; its record keeps the cost of its
        # earlier attempts, which a further attempt adds to.
        steps = [s | {"status": "interrupted"} if s["status"] == "running" else s for s in self.state["steps"]]
        if self.state.get("informal") == "running":  # the result stands; only its informalization is asked for
            self.save(steps=steps)
            self.log("informalization started", versions=versions())
            informalize.informalize(self)
            self.save(informal="done")
            self.log("informalization ended")
            return
        mode = self.state.get("mode", "full")
        self.save(status="running", error="", steps=steps)
        self.log("run started", mode=mode, model=models.described(self.state["model"]), usd=self.state["usd"],
                 library=self.state.get("library"), versions=versions())  # fmt: skip
        self.prepare_context()
        outcome, reason = formalize.settle(self) if self.state.get("formal") else ("", "")
        if outcome != "proved":
            # A statement that testing refutes needs no argument, but a refutation in Lean.
            outcome, argument = ("argument", argue.latest(self) or self.state["notes"]) if mode == "formalize" or outcome \
                else argue.argue(self)  # fmt: skip
        if outcome == "argument" and mode != "prove":
            outcome, reason = formalize.formalize(self, argument)
        if outcome in ("", "argument"):  # without a result in Lean, what a referee accepted counts
            outcome = "argued" if self.accepted("argument") else "refuted" if self.accepted("refuted") else "unproved"
        self.save(status=outcome, error=reason)
        self.log("run ended", status=self.state["status"], reason=reason)


def versions() -> dict:
    """What a report of a failure needs to reproduce it."""
    found = {"system": platform.platform(), "python": platform.python_version(),
             "lean": (lean.lean_dir() / "lean-toolchain").read_text().strip()}  # fmt: skip
    for package in ("claude-agent-sdk", "openai-codex", "litellm", "mcp"):
        with contextlib.suppress(metadata.PackageNotFoundError):
            found[package] = metadata.version(package)
    return found


def main(folder: str) -> None:
    run = Run(Path(folder).resolve())
    try:
        run.go()
    except Exception as error:
        if run.state.get("informal") == "running":
            run.save(informal="error", informal_error=utils.tail(str(error), ERROR_CHARS))
        else:
            run.save(status="error", error=utils.tail(str(error), ERROR_CHARS))
        run.log("run failed", error=str(error), kind=type(error).__name__, traceback=traceback.format_exc())


if __name__ == "__main__":
    utils.end_children_on_exit(note=lambda name: utils.log(sys.argv[1], "run ended by signal", signal=name))
    main(sys.argv[1])
