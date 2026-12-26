"""Stage 3: the formalization of an argument in Lean, as steps of the run.

The statement is formalized, probed, and audited blind; the proof is sketched as lemmas, which
separate sessions prove; a lemma that resists is escalated; and the assembled file is verified
and reviewed. A statement that the user gave in Lean is taken as it is, and one that automation
proves needs no sketch. Models write whole files, and only what the gates (gates.py) accept is used.
"""

import re
from concurrent.futures import ThreadPoolExecutor
from itertools import accumulate

from prover.lean import gates, lean, library
from prover.utils import answer, prompt

ATTEMPTS, AUDITS, PARALLEL = 3, 3, 2
ESCALATIONS = 4  # rounds of proving the lemmas that end in escalations
REPAIRS = 2  # sessions of one escalation
VERDICTS = ("verdict", ("faithful", "revise", "uncertain"))
UNFINISHED = "it reached its limit without a verdict"
REFUTED = """A referee accepted the refutation below, so the statement is false. Formalize the statement itself, never its
negation, and then prove the negation of the Lean theorem in `refutation.lean`.

"""
FILES = {"prove": "answer.lean", "revise": "sketch.lean", "refute": "refutation.lean", "retry": "report.md"}
RETRY = "An earlier attempt was rejected or failed: {problem}\n\nIts file was:\n```lean\n{previous}\n```\n"


class Failed(Exception):
    """Stage 3 ends without a proof; the message is the reason."""


class Refuted(Exception):
    """Lean accepts a proof of the negation of the formal statement; the arguments are the proof and its axioms."""


def read(path) -> str:
    return path.read_text() if path.is_file() else ""


def written(folder, name: str, problem) -> tuple[str, str]:
    """The file `name` of a step and its problem, as the function `problem` finds it."""
    text = read(folder / name)
    return text, problem(text) if text else f"{name} was not written"


class Stage:
    def __init__(self, run, argument: str):
        self.run, self.library, self.counts = run, run.library, {}
        self.source = {"statement": run.source, "argument": argument or "(none given)",
                       "library": run.library_note, "rules": lean.RULES, "release": lean.release_name()}  # fmt: skip
        self.proofs = {}  # the task and proof of every proved lemma, by the text of the lemma
        self.trouble = {}  # the last problem and file of every failed lemma, by the text of the lemma
        self.automatic = ""  # the file with a proof by automation, if there is one
        self.retried = set()  # the lemmas that an escalation sent back unchanged

    def say(self, base: str, label: str, template: str, files: dict | None = None, tools: bool = True,
            verdict=None, **fields):
        """The folder and report of a step named base_<n>, with a fresh n each time; the spending limit
        is checked before it starts."""
        n = self.counts[base] = self.counts.get(base, 0) + 1
        name, total = f"{base}_{n}", self.run.state["usd"]
        left = total - self.run.spent(3)
        if left < 0.01 and self.run.finished(name) is None:
            raise Failed("spending limit")
        options = {"library": self.library} if tools or self.library else None
        if tools:
            options["reads"] = [self.run.folder / "context"]
        report = self.run.ask(name, label.format(n=n), prompt(template, **self.source | fields), min(total / 3, left), options, files, verdict)
        return self.run.folder / name, report

    def attempt(self, base: str, label: str, template: str, gate, tries=ATTEMPTS, problem="", previous="", **fields):
        """Up to `tries` fresh sessions, each told the problem and file of the last. `gate(folder, report)`
        gives (file, problem); returns the last pair, whose problem is empty if the file is accepted."""
        for _ in range(tries):
            feedback = RETRY.format(problem=problem, previous=previous) if problem else ""
            folder, report = self.say(base, label, template, feedback=feedback, **fields)
            previous, problem = gate(folder, report)
            if not problem:
                break
            self.run.reject(folder.name, problem[-4000:])
        return previous, problem

    def audit(self, statement: str) -> str:
        """The issues found by testing, a blind read-back, and a judge; empty if the statement is faithful."""
        example, evidence, self.automatic = gates.evidence(statement, self.library)
        if self.run.accepted("refuted"):  # a counterexample is then expected, and the sketch is told of it
            self.run.save(counterexample=example)
            evidence += f" {example} The statement is faithful only if this also refutes the source." if example else ""
        elif example:
            return f"The formal statement is false, so it is not the source's or the source is false. {example}"
        _, reading = self.say("3-readback", "Blind read-back", "readback", tools=False, lean=gates.comment_free(statement))
        _, report = self.say("3-judge", "Faithfulness judgement", "judge", tools=False, verdict=VERDICTS, lean=statement,
                             reading=reading, evidence=evidence)  # fmt: skip
        if not (word := answer(report, *VERDICTS)):
            raise Failed(f"the faithfulness of the formal statement was not judged: {UNFINISHED}")
        return "" if word == "faithful" else report

    def statement(self) -> str:
        def gate(folder, _):
            return written(folder, "statement.lean", lambda text: gates.statement_problem(text, self.library))

        text = problem = ""
        for _ in range(AUDITS):
            text, problem = self.attempt("3-statement", "Formal statement, attempt {n}", "statement", gate,
                                         problem=problem, previous=text)  # fmt: skip
            if problem:
                raise Failed("no formal statement that compiles: " + problem)
            if not (problem := self.audit(text)):
                return text
        raise Failed("the formal statement was not judged faithful: " + problem)

    def parse(self, sketch: str) -> tuple[dict[str, str], dict[str, str], str]:
        """The lemmas of a sketch, the task of each (the definitions, the lemmas before it, and itself), and
        the theorem `solution`."""
        lemmas, solution = gates.parse_sketch(sketch, self.definitions, self.header)
        tasks = list(accumulate(lemmas.values(), initial=self.definitions))[1:]
        return lemmas, dict(zip(lemmas, tasks)), solution

    def sketch(self, problem: str = "", previous: str = "") -> str:
        def gate(folder, _):
            if refutation := read(folder / "refutation.lean"):
                ok, problem = lean.verify(self.formal, refutation, library=self.library, negate=True)
                if ok:
                    raise Refuted(refutation, problem)
                return refutation, "refutation.lean was not accepted: " + problem
            return written(folder, "sketch.lean", self.sketch_problem)

        text, problem = self.attempt("3-sketch", "Proof sketch, attempt {n}", "sketch", gate, problem=problem,
                                     previous=previous, header=self.header, files={"statement.lean": self.formal})  # fmt: skip
        if problem:
            raise Failed("no sketch that compiles: " + problem)
        return text

    def sketch_problem(self, text: str) -> str:
        return gates.sketch_problem(text, self.definitions, self.header, self.library) if text else "sketch.lean was not written"

    def lemma_gate(self, folder, task: str) -> tuple[str, str]:
        return written(folder, "answer.lean", lambda text: gates.lemma_problem(text, task, self.library))

    def proved(self, name: str, block: str, task: str) -> bool:
        """Whether the lemma has a proof, by an earlier one that still holds or by new sessions."""
        earlier = self.proofs.get(block)
        if earlier and earlier[0] != task:  # the lemmas before it changed
            if gates.lemma_problem(gates.before_sorry(task) + earlier[1], task, self.library):
                earlier = None
        if not earlier:
            problem, previous = self.trouble.get(block, ("", ""))
            text, problem = self.attempt(f"3-lemma_{gates.folder_name(name)}", f"Lemma {name}, attempt {{n}}", "lemma",
                                         lambda folder, _: self.lemma_gate(folder, task), problem=problem,
                                         previous=previous, files={"task.lean": task})  # fmt: skip
            if problem:
                self.trouble[block] = problem, text
                return False
            earlier = task, text[len(gates.before_sorry(task)) :]
        self.proofs[block] = task, earlier[1]
        return True

    def escalate(self, sketch: str, name: str) -> str:
        """One lemma that resisted, handed to a session that sees the whole sketch and proves it, revises
        the sketch (which splits or restates the lemma), refutes it, or advises the next attempts.
        Returns the sketch to go on with."""
        lemmas, tasks, _ = self.parse(sketch)
        block, task = lemmas[name], tasks[name]
        problem, previous = self.trouble[block]

        def gate(folder, report):
            action = answer(report, "action", tuple(FILES))
            if not action:
                return report, "the reply has no line `Action: prove`, `revise`, `refute`, or `retry`"
            text = read(folder / FILES[action])
            match action:
                case "prove":
                    issue = self.lemma_gate(folder, task)[1]
                case "revise":
                    issue = "the sketch is unchanged" if text.strip() == sketch.strip() else self.sketch_problem(text)
                case "refute":
                    issue = gates.refutation_problem(text, self.definitions, name, block, self.library)
                case "retry":
                    issue = "the lemma was retried before" if block in self.retried else ""
            return text if issue else (action, text), issue

        result, issue = self.attempt(f"3-escalation_{gates.folder_name(name)}", f"Escalation of {name}, attempt {{n}}",
                                     "escalation", gate, REPAIRS, name=name, problem_of_lemma=problem,
                                     files={"sketch.lean": sketch, "task.lean": task, "failed.lean": previous})  # fmt: skip
        if issue:
            return self.sketch(f"Lemma {name} could not be proved: {problem}", sketch)
        action, text = result
        match action:
            case "prove":
                self.proofs[block] = task, text[len(gates.before_sorry(task)) :]
            case "revise":
                return text
            case "refute":
                return self.sketch(f"Lemma {name} is false, and Lean accepts this refutation:\n{text}", sketch)
            case "retry":
                self.retried.add(block)
                self.trouble[block] = f"{problem}\n\nAdvice for the next attempt:\n{text}", previous
        return sketch

    def prove(self) -> str:
        """The assembled file, from a sketch whose lemmas are all proved."""
        example = self.run.state.get("counterexample")
        sketch = self.sketch(f"Testing refutes the theorem, so write refutation.lean. {example}" if example else "")
        for round_ in range(ESCALATIONS + 1):
            lemmas, tasks, solution = self.parse(sketch)
            with ThreadPoolExecutor(PARALLEL) as pool:
                results = list(pool.map(self.proved, lemmas, lemmas.values(), [tasks[name] for name in lemmas]))
            failed = [name for name, proved in zip(lemmas, results) if not proved]
            if not failed:
                proofs = (gates.before_sorry(b) + self.proofs[b][1].rstrip() + "\n\n" for b in lemmas.values())
                return self.definitions + "".join(proofs) + solution
            if round_ == ESCALATIONS:
                raise Failed("lemmas unproved: " + ", ".join(failed))
            for name in failed:
                if self.parse(sketch)[0].get(name) == lemmas[name]:  # no earlier escalation changed it
                    sketch = self.escalate(sketch, name)

    def go(self) -> tuple[str, str]:
        """The proof, saved, and the doubt of the final review about the statement, if any."""
        given = self.run.state.get("formal")
        self.formal = given or self.statement()
        self.definitions, self.header = lean.split_statement(self.formal)
        final = self.automatic
        if not final or accept(self.run, self.formal, final):
            final = self.prove()
            if problem := accept(self.run, self.formal, final):
                raise Failed("verification failed: " + problem)
        return final, "" if given else self.review()

    def review(self) -> str:
        try:
            _, report = self.say("3-review", "Final review", "review", tools=False, verdict=VERDICTS, lean=self.formal)
        except Failed as failure:
            return f"the final review did not run: {failure}"
        doubts = {"revise": "found a discrepancy in the formal statement", "uncertain": "could not decide whether the formal "
                  "statement is faithful", "": f"has no result: {UNFINISHED}"}  # fmt: skip
        doubt = doubts.get(answer(report, *VERDICTS))
        return f"the final review {doubt}" if doubt else ""


def accept(run, formal: str, proof: str) -> str:
    """Saves `proof` as solution.lean if Lean accepts it for the statement `formal`; returns the problem otherwise."""
    ok, note = lean.verify(formal, proof, library=run.library)
    if ok:
        save(run, "solution.lean", proof, note)
    return "" if ok else note


def settle(run) -> tuple[str, str]:
    """Checks the Lean statement that the user gave before a model works on it, and records what Lean finds. The
    outcome is "proved", with a note, if automation proves it; "argument" if testing refutes it, so that only the
    refutation in Lean remains; and otherwise "". ValueError if it does not compile."""
    formal = run.state["formal"]
    if run.library and "import Library" not in formal:
        formal = f"import Library\n{formal}"
    if problem := gates.statement_problem(formal, run.library):
        raise ValueError(f"the Lean statement does not compile: {problem}")
    example, evidence, proof = gates.evidence(formal, run.library)
    example = run.state.get("counterexample") or example  # a resumed run may test other random instances
    run.save(formal=formal, evidence=evidence, counterexample=example)
    if proof and not accept(run, formal, proof):
        return "proved", " ".join(filter(None, [evidence if gates.VACUOUS in evidence else "", extend(run, proof)]))
    return "argument" if example else "", ""


def formalize(run, argument: str) -> tuple[str, str]:
    """Stage 3 for the statement of `run`, given an argument for it; returns "proved", "flagged", "disproved", or ""
    and a note. The file solution.lean is written only for a proof that lean.verify accepted; with a library, a proof
    whose review also accepts the statement joins the library. A verified refutation goes to refutation.lean."""
    argument = re.sub(r"\A\s*[\W_]*outcome.*\n", "", argument, flags=re.I)
    if run.accepted("refuted"):
        argument = REFUTED + argument
    try:
        final, doubt = Stage(run, argument).go()
    except Failed as failure:
        return "", str(failure)
    except Refuted as refuted:
        refutation, axioms = refuted.args
        save(run, "refutation.lean", refutation, axioms)
        return "disproved", ""
    return ("flagged", doubt) if doubt else ("proved", extend(run, final))


def extend(run, final: str) -> str:
    """Joins a proof to the library of the run, if it has one; returns a note if that failed."""
    if (name := run.state.get("library")) and not run.state.get("library_text"):  # a library read as text is not extended
        try:
            library.extend(name, run.state["id"], run.state["statement"], final)
        except ValueError as error:
            return f"the library was not extended: {error}"
    return ""


def save(run, name: str, text: str, axioms: str) -> None:
    """Records the axioms of a verified file, and writes it as `name` and, with a library, as standalone.lean with
    the library in place of `import Library`, for download."""
    run.save(axioms=axioms)
    (run.folder / name).write_text(text)
    if run.library:
        (run.folder / "standalone.lean").write_text(library.flatten(run.library, text))
