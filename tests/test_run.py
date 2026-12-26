"""Tests of a run through argue.py, formalize.py, and gates.py with the sessions and Lean replaced."""

import json
import os
import re
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import pypdf

from prover import utils
from prover.lean import gates, lean, library
from prover.models import models
from prover.stages import argue, run

STATEMENT = "import Mathlib\n\n-- SOURCE-MARKER\ndef f (n : Nat) : Nat := n\n\ntheorem solution (n : Nat) : f n = n := by sorry\n"
DEFINITIONS, HEADER = lean.split_statement(STATEMENT)
LEMMAS = "theorem a : True := by sorry\n\ntheorem b : True := by sorry\n\n"
SKETCH = DEFINITIONS + LEMMAS + HEADER + "\n  rfl\n"


def referee_report(outcome: str) -> str:
    return f"Outcome: {outcome}\n\nProof."


class RunTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "20260101_000000"
        self.folder.mkdir()
        self.state = {"id": "20260101_000000", "statement": "SOURCE-MARKER", "notes": "", "usd": 100.0,
                      "model": {"provider": "claude", "model": "m", "effort": ""}, "steps": []}  # fmt: skip
        self.calls, self.prompts, self.options = [], {}, {}
        self.outcomes, self.failing, self.cost = {"1": "open", "2": "open"}, set(), 1.0
        self.statements, self.verdicts, self.sketches, self.plan = [], [], [], {}
        self.barrier, self.seen, self.broken = None, [], set()
        self.false, self.escalations, self.checks, self.easy = [], [], [], False
        self.reviews, self.limited = [], set()
        for patch in (mock.patch.object(models, "session", self.session),
                      mock.patch.object(lean, "check", lambda text, **kw: ("BAD" not in text, "error: bad proof")),
                      mock.patch.object(lean, "messages", lambda text, **kw: self.messages(text)),
                      mock.patch.object(lean, "verify", self.verify)):  # fmt: skip
            patch.start()
            self.addCleanup(patch.stop)

    def messages(self, text):
        """One error for each theorem named in `false`, as random testing gives it."""
        return [{"severity": "error", "pos": {"line": i}, "data": "Found a counter-example!\nn := 7"}
                for i, line in enumerate(text.split("\n"), 1) for name in self.false if line.startswith(f"theorem {name} ")] \
            + [{"severity": "error", "pos": {"line": i}, "data": "unsolved"} for i, line in enumerate(text.split("\n"), 1)
               if re.match(r"theorem probe_(trivial|false)", line) and not self.easy]  # fmt: skip

    def verify(self, statement, solution, library=None, negate=False):
        if negate:
            self.claim = statement
            return ("GOOD" in solution, "Classical.choice") if "GOOD" in solution else (False, "not a refutation")
        self.verified = solution
        return ("FAIL" not in solution, "propext") if "FAIL" not in solution else (False, "it failed")

    def lemma_answer(self, name, folder):
        task = (folder / "task.lean").read_text()
        kind = self.plan.get(name, []).pop(0) if self.plan.get(name) else "ok"
        proof = {"ok": "\n  trivial\n", "bad": "\n  BAD\n"}.get(kind, "\n  trivial\n")
        answer = task[: task.rindex("sorry")] + proof
        (folder / "answer.lean").write_text(answer.replace("theorem a", "theorem aa", 1) if kind == "alter" else answer)

    def session(self, choice, prompt, folder, usd, tools=None):
        name = folder.name
        self.calls.append(name)
        self.prompts[name], self.options[name] = prompt, (tools or {}) | {"tools": tools, "usd": usd}
        if self.barrier and re.fullmatch(r"2-1-agent_\d", name):
            self.barrier.wait(5)
            steps = json.loads((self.folder / "state.json").read_text())["steps"]
            self.seen.append(sum(s["name"].startswith("2-1-agent") for s in steps))
        if name in self.failing:
            raise RuntimeError("agent failed")
        if name in self.broken:
            self.broken.discard(name)
            raise models.SessionError("usage limit reached", 0.5)
        if name.startswith("3-statement"):
            (folder / "statement.lean").write_text(self.statements.pop(0) if self.statements else STATEMENT)
        elif name.startswith("3-sketch"):
            sketch = self.sketches.pop(0) if self.sketches else SKETCH
            for filename, content in (sketch if isinstance(sketch, dict) else {"sketch.lean": sketch}).items():
                (folder / filename).write_text(content)
        elif name.startswith("4-informal_") and name != "4-informal_check":
            (folder / "informal.md").write_text(f"## Setting\nDraft of {name}.")
        elif name.startswith("3-lemma_"):
            self.lemma_answer(name.split("_")[1], folder)
        elif name.startswith("3-escalation"):
            action, files = self.escalations.pop(0) if self.escalations else ("none", {})
            for filename, content in files.items():
                (folder / filename).write_text(content)
            return f"Action: {action}\n\nThe diagnosis.", self.cost, ""
        text = "Verdict: FAITHFUL" if name.startswith(("3-review", "3-judge")) else "agent report"
        if name == "4-informal_check":
            text = self.checks.pop(0)
        if name.startswith("3-review") and self.reviews:
            text = self.reviews.pop(0)
        if name.startswith("3-judge") and self.verdicts:
            text = self.verdicts.pop(0)
        if name.endswith("referee"):
            text = referee_report(self.outcomes[name[0]])
        if name in self.limited:
            return "partial", self.cost, "turns"
        return text, self.cost, ""

    def start(self):
        (self.folder / "state.json").write_text(json.dumps(self.state))
        run.main(str(self.folder))
        return json.loads((self.folder / "state.json").read_text())

    def resume(self):
        self.state, self.calls = json.loads((self.folder / "state.json").read_text()), []
        return self.start()

    def stage3(self, prefix):
        return [c for c in self.calls if c.startswith(prefix)]

    def test_argument_of_stage_1_is_formalized(self):
        self.outcomes["1"] = "argument"
        state = self.start()
        self.assertEqual((state["status"], state["error"], state["axioms"]), ("proved", "", "propext"))
        self.assertEqual(self.calls[:2], ["1-1-agent_1", "1-1-referee"])
        self.assertFalse([c for c in self.calls if c.startswith("2-")])
        self.assertEqual(self.verified, (self.folder / "solution.lean").read_text())
        names = [s["name"] for s in state["steps"] if s["stage"] == 3]
        self.assertEqual(sorted(names), ["3-judge_1", "3-lemma_a_1", "3-lemma_b_1", "3-readback_1",
                                         "3-review_1", "3-sketch_1", "3-statement_1"])  # fmt: skip
        self.assertEqual([s["label"] for s in state["steps"] if s["name"] == "3-lemma_a_1"], ["Lemma a, attempt 1"])
        self.assertIsNone(self.options["3-readback_1"]["tools"])
        self.assertNotIn("SOURCE-MARKER", self.prompts["3-readback_1"])
        self.assertIn("SOURCE-MARKER", self.prompts["3-judge_1"])

    def test_open_stage_1_uses_stage_2_with_ledger(self):
        self.outcomes["2"] = "argument"
        self.plan["b"] = ["bad"] * 30
        state = self.start()
        self.assertEqual((state["status"], state["error"]), ("argued", "lemmas unproved: b"))
        self.assertEqual(self.calls.count("1-3-referee"), 1)
        self.assertIn("2-1-agent_3", self.calls)
        self.assertEqual(len(self.stage3("3-sketch")), 5)
        self.assertFalse((self.folder / "solution.lean").exists())
        self.assertEqual(self.options["2-1-agent_1"]["ledger"], self.folder / "ledger.jsonl")
        self.assertEqual((self.options["2-1-agent_1"]["author"], self.options["2-1-agent_1"]["post"]), ("2-1-agent_1", True))
        self.assertFalse(self.options["2-1-referee"]["post"])
        self.assertNotIn("ledger", self.options["1-1-agent_1"])

    def test_resume_repeats_no_done_step(self):
        self.failing = {"1-1-referee"}
        self.assertEqual(self.start()["status"], "error")
        self.failing, self.outcomes["1"] = set(), "argument"
        self.assertEqual(self.resume()["status"], "proved")
        self.assertEqual(self.calls[0], "1-1-referee")
        self.assertNotIn("1-1-agent_1", self.calls)
        (self.folder / "solution.lean").unlink()
        self.assertEqual(self.resume()["status"], "proved")  # every step is done
        self.assertEqual(self.calls, [])
        self.assertTrue((self.folder / "solution.lean").exists())

    def test_failed_agent_does_not_end_the_round_and_refutation_ends_the_run(self):
        self.failing = {"2-1-agent_1"}
        self.outcomes["2"] = "refuted"
        state = self.start()
        self.assertEqual(state["status"], "refuted")
        agents = [s for s in state["steps"] if s["name"].startswith("2-1-agent")]
        self.assertEqual(sorted(s["status"] for s in agents), ["done", "done", "failed"])
        self.assertEqual(self.calls[-1], "2-1-referee")

    def test_parallel_agents_catch_up_on_later_findings(self):
        self.barrier, self.outcomes["2"] = threading.Barrier(3), "refuted"
        later = {"kind": "positive", "title": "LATE-MARKER", "body": "b", "author": "2-1-agent_2", "time": time.time() + 99}
        late = lambda name: name == "2-1-agent_2" and (self.folder / "ledger.jsonl").write_text(json.dumps(later) + "\n")
        session = self.session
        with mock.patch.object(models, "session", lambda c, p, f, u, t=None: (late(f.name), session(c, p, f, u, t))[1]), \
                mock.patch.object(argue, "ROUNDS", {1: 1, 2: 1}):  # fmt: skip
            self.start()
        self.assertEqual(self.seen, [3, 3, 3])  # each agent's step is recorded while the others run
        catchups = sorted(c for c in self.calls if c.endswith("-catchup"))
        self.assertEqual(catchups, ["2-1-agent_1-catchup", "2-1-agent_3-catchup"])
        self.assertIn("LATE-MARKER", self.prompts["2-1-agent_1-catchup"])
        self.assertEqual(self.options["2-1-agent_1-catchup"]["author"], "2-1-agent_1")
        self.assertAlmostEqual(self.options["2-1-agent_1-catchup"]["usd"] * 4, self.options["2-1-agent_1"]["usd"])

    def test_session_error_records_its_cost_and_resumption_continues_stage_3(self):
        self.outcomes["1"], self.broken = "argument", {"3-lemma_b_1"}
        state = self.start()
        self.assertEqual((state["status"], state["error"]), ("error", "usage limit reached"))
        broken = next(s for s in state["steps"] if s["name"] == "3-lemma_b_1")
        self.assertEqual((broken["status"], broken["cost_usd"]), ("failed", 0.5))
        events = [json.loads(line) for line in (self.folder / "log.jsonl").read_text().splitlines()]
        failure = next(e for e in events if e["event"] == "step failed")
        self.assertEqual((failure["step"], failure["kind"], failure["cost_usd"]), ("3-lemma_b_1", "SessionError", 0.5))
        self.assertIn("Traceback", failure["traceback"])
        self.assertEqual(self.resume()["status"], "proved")
        self.assertEqual(self.calls, ["3-lemma_b_1", "3-review_1"])
        lemma = next(s for s in json.loads((self.folder / "state.json").read_text())["steps"] if s["name"] == "3-lemma_b_1")
        self.assertEqual(lemma["cost_usd"], 1.5)  # the failed attempt's cost is kept

    def test_open_run_continues_stage_2_and_no_stage_exceeds_its_limit(self):
        self.state["mode"] = "prove"
        self.assertEqual(self.start()["status"], "open")
        self.state = json.loads((self.folder / "state.json").read_text()) | {"continued": 1}
        self.calls, self.outcomes["2"] = [], "argument"
        self.assertEqual(self.start()["status"], "argued")
        self.assertEqual(sorted(self.calls), ["2-3-agent_1", "2-3-agent_2", "2-3-agent_3", "2-3-referee"])
        self.assertIn(referee_report("open"), self.prompts["2-3-agent_1"])  # from the referee of round 2
        self.assertAlmostEqual(self.options["2-3-agent_1"]["usd"], self.options["2-1-agent_1"]["usd"])
        self.folder, self.state["steps"], self.cost = self.folder.with_name("20260101_000001"), [], 30.0
        self.folder.mkdir()
        state = self.start()  # each session spends more than it was given
        self.assertEqual((state["status"], state["error"]), ("error", "stage 1 has spent its limit of $100.00"))
        self.assertEqual(self.options["1-2-referee"]["usd"], 10.0)  # what stage 1 had left
        # A step cut off with its process keeps its cost, and the budget of a running step is reserved.
        cut = {"name": "1-1-agent_1", "stage": 1, "status": "running", "cost_usd": 3.0, "budget": 9.0, "label": "",
               "outcome": "", "started": 0, "ended": None, "error": ""}  # fmt: skip
        self.folder, self.cost = self.folder.with_name("20260101_000002"), 1.0
        self.folder.mkdir()
        self.state |= {"steps": [cut], "mode": "prove"}
        self.outcomes["1"] = "argument"
        steps = {s["name"]: s for s in self.start()["steps"]}
        self.assertEqual((steps["1-1-agent_1"]["status"], steps["1-1-agent_1"]["cost_usd"]), ("done", 4.0))
        running = run.Run(self.folder)
        running.state["steps"] = [cut | {"budget": 95.0}]
        running.ask("1-9-referee", "label", "prompt", 50.0)
        self.assertEqual(self.options["1-9-referee"]["usd"], 2.0)  # 100 - 3 spent - 95 reserved

    def test_rejected_statements_are_retried(self):
        self.outcomes["1"], self.verdicts = "argument", ["Verdict: REVISE\nthe bound is missing", "Verdict: FAITHFUL"]
        self.assertEqual(self.start()["status"], "proved")
        self.assertEqual(self.stage3("3-judge"), ["3-judge_1", "3-judge_2"])
        self.assertIn("the bound is missing", self.prompts["3-statement_2"])
        self.setUp()
        self.outcomes["1"], self.statements = "argument", [STATEMENT.replace("n", "n sorry", 1)]  # a second sorry
        self.assertEqual(self.start()["status"], "proved")
        self.assertEqual(self.stage3("3-statement"), ["3-statement_1", "3-statement_2"])

    def test_failed_and_altered_lemma_answers_are_retried(self):
        self.outcomes["1"], self.plan = "argument", {"a": ["bad", "alter"]}
        self.assertEqual(self.start()["status"], "proved")
        self.assertEqual(self.stage3("3-lemma_a"), ["3-lemma_a_1", "3-lemma_a_2", "3-lemma_a_3"])
        self.assertIn("error: bad proof", self.prompts["3-lemma_a_2"])
        self.assertNotIn("theorem aa", self.verified)

    def escalated(self, *escalations, failures=3, name="b"):
        """A run whose lemma `name` fails that often and whose escalations answer in turn."""
        self.outcomes["1"], self.plan, self.escalations = "argument", {name: ["bad"] * failures}, list(escalations)
        return self.start()

    def test_advice_reaches_the_next_attempt_and_escalation_proves(self):
        proof = {"answer.lean": DEFINITIONS + LEMMAS.rstrip()[: -len("sorry")] + "exact True.intro\n"}
        state = self.escalated(("retry", {}), ("retry", {}), ("prove", proof), failures=6)
        self.assertEqual(state["status"], "proved")
        self.assertIn("The diagnosis.", self.prompts["3-lemma_b_4"])
        self.assertIn("error: bad proof", self.prompts["3-escalation_b_1"])
        self.assertIn("retried before", self.prompts["3-escalation_b_3"])
        self.assertIn("exact True.intro", self.verified)
        self.assertEqual((len(self.stage3("3-lemma_a")), len(self.stage3("3-lemma_b")), len(self.stage3("3-sketch"))), (1, 6, 1))

    def test_escalation_splits_keeps_proofs_and_is_not_repeated(self):
        self.broken = {"3-lemma_c_1"}
        split = SKETCH.replace("theorem a", "theorem c : True := by sorry\n\ntheorem a").replace("b : True", "b : 1 = 1")
        self.assertEqual(self.escalated(("revise", {"sketch.lean": split}))["status"], "error")
        first = self.calls
        self.assertEqual(self.resume()["status"], "proved")
        self.assertEqual(self.stage3("3-escalation") + self.stage3("3-sketch"), [])
        calls = first + self.calls
        self.assertEqual([sum(c.startswith(f"3-lemma_{n}") for c in calls) for n in "acb"], [1, 2, 4])
        self.assertIn("theorem c", self.verified)

    def test_refuted_lemma_leads_to_a_new_sketch(self):
        self.sketches = [SKETCH, SKETCH.replace("b : True", "b : 1 = 1")]
        self.assertEqual(self.escalated(("refute", {"refutation.lean": "GOOD"}))["status"], "proved")
        self.assertEqual(self.claim, DEFINITIONS + "theorem solution : True := by sorry\n\n")
        self.assertIn("Lemma b is false", self.prompts["3-sketch_2"])
        self.setUp()
        self.assertEqual(self.escalated(("refute", {"refutation.lean": "BAD"}))["status"], "proved")
        self.assertIn("not a refutation", self.prompts["3-escalation_b_2"])
        self.assertEqual(self.stage3("3-lemma_a"), ["3-lemma_a_1"])
        self.assertIn("Lemma b could not be proved", self.prompts["3-sketch_2"])

    def test_refutation_of_the_statement_ends_the_run(self):
        self.outcomes["1"] = "argument"
        self.sketches = [{"refutation.lean": "BAD"}, {"refutation.lean": "GOOD"}]
        state = self.start()
        self.assertEqual((state["status"], state["error"], state["axioms"]), ("disproved", "", "Classical.choice"))
        self.assertIn("refutation.lean was not accepted: not a refutation", self.prompts["3-sketch_2"])
        self.assertEqual((self.folder / "refutation.lean").read_text(), "GOOD")
        self.assertFalse((self.folder / "solution.lean").exists())
        self.assertFalse(self.stage3("3-lemma"))

    def test_an_accepted_refutation_is_verified_in_lean(self):
        for refutation, status in (("GOOD", "disproved"), ("BAD", "refuted")):
            with self.subTest(refutation):
                self.setUp()
                self.outcomes["1"] = "refuted"
                self.assertEqual(self.start()["status"], "refuted")
                self.assertFalse(self.stage3("3-"))
                self.state = json.loads((self.folder / "state.json").read_text()) | {"mode": "formalize"}
                self.false, self.sketches = ["probe_tested"], [{"refutation.lean": refutation}] * 9
                state = self.start()
                self.assertEqual(state["status"], status, state["error"])
                self.assertIn("never its\nnegation", self.prompts["3-statement_1"])
                for prompt in ("3-judge_1", "3-sketch_1"):  # the counterexample does not reject the statement
                    self.assertIn("n := 7", self.prompts[prompt])

    def test_counterexamples_to_a_lemma_and_to_the_statement(self):
        self.outcomes["1"], self.false = "argument", ["b"]
        state = self.start()
        self.assertIn("lemma b is false", state["error"])
        self.assertIn("n := 7", self.prompts["3-sketch_2"])
        self.assertEqual(self.stage3("3-lemma"), [])
        self.setUp()
        self.outcomes["1"], self.false = "argument", ["probe_tested"]
        self.assertIn("The formal statement is false", self.start()["error"])
        self.assertEqual(self.stage3("3-judge"), [])

    def test_modes(self):
        self.outcomes["1"], self.state["mode"] = "argument", "prove"
        self.assertEqual(self.start()["status"], "argued")
        self.assertEqual(self.stage3("3-"), [])
        self.state = json.loads((self.folder / "state.json").read_text()) | {"mode": "formalize"}  # as the page skips
        self.state["steps"].append({"name": "1-2-agent_1", "stage": 1, "status": "running", "cost_usd": 0, "ended": None})
        state = self.start()
        self.assertEqual((state["status"], [s for s in state["steps"] if s["status"] == "running"]), ("proved", []))
        self.assertIn("Proof.", self.prompts["3-statement_1"])
        self.setUp()
        self.state |= {"mode": "formalize", "notes": "NOTES-MARKER"}
        self.assertEqual(self.start()["status"], "proved")
        self.assertEqual(self.calls[0], "3-statement_1")
        self.assertIn("NOTES-MARKER", self.prompts["3-statement_1"])

    def test_lean_release_reaches_the_environment_and_the_log(self):
        self.outcomes["1"] = "argument"
        (self.folder / "lean-toolchain").write_text("leanprover/lean4:v4.28.0\n")
        with mock.patch.dict(os.environ):
            self.start()
            self.assertEqual(os.environ["AIPROVER_LEAN"], "")  # a run without a release uses the pinned one
            self.state["lean"] = "v4.28.0"
            with mock.patch.object(lean, "lean_dir", lambda release=None: self.folder):
                self.start()
            self.assertEqual(os.environ["AIPROVER_LEAN"], "v4.28.0")
        events = [json.loads(line) for line in (self.folder / "log.jsonl").read_text().splitlines()]
        started = [e["versions"]["lean"] for e in events if e["event"] == "run started"]
        self.assertEqual(started, [f"leanprover/lean4:{lean.PINNED}", "leanprover/lean4:v4.28.0"])

    def test_library(self):
        self.outcomes["1"], self.state["library"] = "argument", "algebra"
        (self.folder / "algebra.lean").write_text("import Mathlib\n\ndef base := 1\n")
        with mock.patch.object(utils, "LIBRARIES", self.folder), \
                mock.patch.multiple(library, create=True, build=lambda text: Path("/build"), note=lambda f: f"NOTE {f}",
                                 flatten=lambda f, text: "FLAT " + text, extend=mock.Mock(side_effect=ValueError("clash"))):
            state = self.start()
            library.extend.assert_called_once_with("algebra", self.state["id"], "SOURCE-MARKER", self.verified)
        self.assertEqual((state["status"], state["error"]), ("proved", "the library was not extended: clash"))
        self.assertEqual((self.folder / "solution.lean").read_text(), self.verified)
        self.assertEqual((self.folder / "standalone.lean").read_text(), "FLAT " + self.verified)
        for name in ("1-1-agent_1", "3-readback_1", "3-lemma_a_1"):
            self.assertEqual(self.options[name]["library"], "/build")
            self.assertIn("NOTE /build", self.prompts[name])

    def test_library_that_fails_to_build(self):
        """A library of another release is read as text; one of the run's release must build."""
        self.outcomes["1"], self.state["library"] = "argument", "algebra"
        (self.folder / "algebra.lean").write_text("import Mathlib\n\ndef base := 1\n")
        (self.folder / "algebra.release").write_text("v4.28.0")
        with mock.patch.object(utils, "LIBRARIES", self.folder), \
                mock.patch.multiple(library, build=mock.Mock(side_effect=ValueError("syntax")), extend=mock.DEFAULT):
            self.assertEqual(self.start()["status"], "proved")
            library.extend.assert_not_called()
            self.assertEqual((self.folder / "context" / "algebra.library.txt").read_text(), "import Mathlib\n\ndef base := 1\n")
            self.assertIsNone(self.options["3-readback_1"].get("library"))
            self.assertIn("cannot be imported", self.prompts["1-1-agent_1"])
            (self.folder / "algebra.release").unlink()
            self.state |= {"steps": [], "library_text": None}
            (self.folder / "context" / "algebra.library.txt").unlink()
            state = self.start()
        self.assertEqual(state["status"], "error")
        self.assertIn("does not build", state["error"])

    def test_context(self):
        """The files reach the prompts and the tools of every stage, and the Lean ones the library."""
        self.outcomes["1"] = "argument"
        context = self.folder / "context"
        context.mkdir()
        writer = pypdf.PdfWriter()
        writer.add_blank_page(72, 72)
        writer.write(context / "paper.pdf")
        (context / "damaged.pdf").write_bytes(b"not a PDF")
        (context / "Defs.lean").write_text("import Mathlib\n\ndef extra := 2\n")
        built = []
        with mock.patch.multiple(library, build=lambda text: built.append(text) or Path("/build"), note=lambda f: "",
                                 flatten=lambda f, text: text):
            state = self.start()
        self.assertEqual((state["status"], state["library_build"]), ("proved", "/build"))
        self.assertEqual(built, ["import Mathlib\n\ndef extra := 2\n"])
        self.assertEqual((context / "paper.pdf.txt").read_text(), "")
        self.assertIn("could not be read", (context / "damaged.pdf.txt").read_text())
        for name in ("1-1-agent_1", "3-statement_1", "3-lemma_a_1"):
            self.assertIn(str(context / "paper.pdf.txt"), self.prompts[name])
        self.assertEqual(self.options["3-lemma_a_1"]["reads"], [context])
        self.assertEqual(self.options["1-1-agent_1"]["reads"], [self.folder])

    def test_informalization(self):
        self.outcomes["1"] = "argument"
        self.assertEqual(self.start()["status"], "proved")
        for checks, written, last in ((["Verdict: REVISE\nLemma 1 is too weak."], "4-informal_2", "4-informal_2"),
                                      (["Verdict: ACCURATE"], "4-informal_1", "4-informal_check")):  # fmt: skip
            for step in [s for s in self.state["steps"] if s["stage"] == 4]:
                (self.folder / step["name"] / "report.md").unlink()  # asks anew
            self.state = json.loads((self.folder / "state.json").read_text()) | {"informal": "running"}
            self.state["steps"] = [s for s in self.state["steps"] if s["stage"] != 4]
            self.checks, self.calls = checks, []
            state = self.start()
            self.assertEqual((state["status"], state["informal"]), ("proved", "done"))
            self.assertEqual(self.calls[-1], last)
            text = (self.folder / "informal.md").read_text()
            self.assertIn(f"Draft of {written}.", text)
            self.assertIn("| Lemma 1 | `a` |", text)
        self.assertIn("Lemma 1 is too weak.", self.prompts["4-informal_2"])
        self.assertIn("Lemma 1: a\nLemma 2: b", self.prompts["4-informal_1"])
        self.assertFalse([c for c in self.calls if c.startswith(("1-", "3-"))])

    def test_gates(self):
        task = "theorem a : True := by sorry"
        with mock.patch.object(gates, "compiled", return_value=""):  # a proof may start on a new line
            self.assertEqual(gates.lemma_problem("theorem a : True := by\n  trivial\n", task), "")
            self.assertEqual(gates.lemma_problem("theorem a : True := by trivial\n", task), "")
            self.assertTrue(gates.lemma_problem("theorem a : True := bytrivial\n", task))
        self.assertIn("attribute", gates.lemma_problem("theorem a : True := by\n  attribute [simp] b in\n  trivial\n", task))
        self.assertIn("notation", gates.statement_problem(STATEMENT.replace("def f", 'notation "x" => 1\ndef f')))
        for bad in (SKETCH.replace("def f", "def g"), SKETCH.replace("theorem b", "lemma b"),
                    SKETCH.replace("theorem a", "theorem solution"), SKETCH.replace("theorem b", "theorem a"),
                    SKETCH.replace("rfl", "sorry"), SKETCH.replace("\n  rfl", "\naxiom x : False")):  # fmt: skip
            self.assertTrue(gates.sketch_problem(bad, DEFINITIONS, HEADER), bad)
        self.assertEqual(gates.sketch_problem(SKETCH, DEFINITIONS, HEADER), "")
        self.assertTrue(gates.parse_sketch(SKETCH.replace("theorem b", "theorem a.b'"), DEFINITIONS, HEADER))
        self.assertRaises(ValueError, gates.parse_sketch, SKETCH.replace("theorem b", "theorem a/b"), DEFINITIONS, HEADER)
        self.assertRaises(ValueError, gates.parse_sketch, SKETCH.replace("theorem b", "theorem a.b").replace("theorem a ", "theorem a_b "), DEFINITIONS, HEADER)

    def test_faults_and_refusals_are_not_results(self):
        self.outcomes["1"] = "undecided"  # no word of a referee
        state = self.start()
        self.assertEqual((state["status"], self.calls), ("error", ["1-1-agent_1", "1-1-referee", "1-1-referee"]))
        self.assertIn("does not state its outcome", state["error"])
        self.outcomes["1"], self.plan["b"] = "argument", ["bad", "ok"]
        self.broken = {"3-review_1"}
        self.resume()
        step = next(s for s in json.loads((self.folder / "state.json").read_text())["steps"] if s["name"] == "3-lemma_b_1")
        self.assertEqual((step["status"], step["outcome"], step["error"]), ("done", "rejected", "error: bad proof"))
        self.assertEqual(self.resume()["status"], "proved")
        self.assertEqual((self.folder / "log.jsonl").read_text().count('"attempt rejected"'), 1)

    def test_a_given_proof_is_not_an_accepted_argument(self):
        self.state["mode"], self.sketches = "formalize", ["BAD"] * 3
        self.assertEqual(self.start()["status"], "unproved")

    def test_a_verdict_is_a_word_or_missing(self):
        """A doubt of the judge reaches the next attempt, whereas a verdict that is missing twice decides nothing."""
        self.outcomes["1"] = "argument"
        self.verdicts = ["no verdict", "Verdict: UNCERTAIN\nDoes N hold 0?", "Verdict: FAITHFUL"]
        self.assertEqual(self.start()["status"], "proved")
        self.assertEqual(self.stage3("3-judge"), ["3-judge_1", "3-judge_1", "3-judge_2"])
        self.assertIn("Does N hold 0?", self.prompts["3-statement_2"])
        for reviews, status, reason in ((["Verdict: UNCERTAIN"], "flagged", "could not decide"),
                                        (["Verdict: REVISE"], "flagged", "found a discrepancy"),
                                        (["?", "?"], "error", "does not state its verdict")):  # fmt: skip
            self.setUp()
            self.outcomes["1"], self.reviews = "argument", reviews
            state = self.start()
            self.assertEqual((state["status"], (self.folder / "solution.lean").exists()), (status, True))
            self.assertIn(reason, state["error"])
        self.assertEqual(self.resume()["status"], "proved")
        self.assertEqual(self.calls, ["3-review_1"])
        self.setUp()
        self.outcomes["1"], self.limited = "argument", {"3-review_1"}
        state = self.start()
        self.assertEqual((state["status"], state["steps"][-1]["limit"]), ("flagged", "turns"))
        self.assertIn("reached its limit without a verdict", state["error"])

    def test_automation_and_a_given_statement(self):
        self.outcomes["1"], self.easy = "argument", True  # an audited statement that automation proves needs no sketch
        self.assertEqual(self.start()["status"], "proved")
        self.assertEqual(self.calls[2:], ["3-statement_1", "3-readback_1", "3-judge_1", "3-review_1"])
        self.assertIn("aesop", self.verified)
        self.setUp()
        self.state["formal"], self.easy = STATEMENT, True
        state = self.start()  # the fake Lean also derives False from the hypotheses
        self.assertEqual((state["status"], self.calls, "vacuous" in state["error"]), ("proved", [], True))
        self.assertEqual(self.verified, (self.folder / "solution.lean").read_text())
        self.setUp()
        self.state |= {"formal": STATEMENT, "turns": 7}
        self.outcomes["1"] = "argument"
        with mock.patch.object(models, "session", side_effect=self.session) as session:
            self.assertEqual(self.start()["status"], "proved")
        self.assertEqual(session.call_args.args[0]["turns"], 7)
        self.assertIn(STATEMENT, self.prompts["1-1-agent_1"])
        self.assertEqual(sorted(self.calls[2:]), ["3-lemma_a_1", "3-lemma_b_1", "3-sketch_1"])
        self.setUp()
        self.state["formal"], self.false = STATEMENT, ["probe_tested"]
        self.sketches = [{"refutation.lean": "GOOD"}]
        self.assertEqual((self.start()["status"], self.calls), ("disproved", ["3-sketch_1"]))
        self.assertIn("n := 7", self.prompts["3-sketch_1"])
        self.setUp()
        self.state["formal"] = STATEMENT.replace("def f", "def BAD")
        state = self.start()
        self.assertEqual((state["status"], self.calls), ("error", []))
        self.assertIn("does not compile", state["error"])

    def test_spending_limit_ends_stage_3(self):
        self.outcomes["1"], self.state["usd"] = "argument", 1.5
        state = self.start()
        self.assertEqual((state["status"], state["error"]), ("argued", "spending limit"))
        self.assertEqual(self.stage3("3-judge"), [])
        self.assertLessEqual(self.options["3-statement_1"]["usd"], 1.5)


if __name__ == "__main__":
    unittest.main()
