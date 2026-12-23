"""The checks of stage 3 on the Lean files that models write. Each returns the problem, or "" if there is none.

A task is the text of a file up to and including one `theorem ... := by sorry`, the lemma to prove.
"""

import re

from prover.lean import lean
from prover.lean.library import DECLARATION, KINDS

LEMMA_NAME = re.compile(r"[A-Za-z0-9_'.]{1,64}")
RESERVED = {"solution", "stated", "final_check"}
VACUOUS = "the theorem is vacuous"
COUNTEREXAMPLE = "Found a counter-example!"  # of Lean's `plausible`, which tests random instances
# Tactics that need no hint; every release of Lean must know them, since an unknown one hides the other probes.
AUTOMATION = "first | contradiction | rfl | omega | (simp_all; done) | decide | aesop"


def folder_name(lemma: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", lemma)


def comment_free(text: str) -> str:
    return re.sub(r"--[^\n]*", "", re.sub(r"/-.*?-/", "", text, flags=re.S))


def before_sorry(text: str) -> str:
    """The text up to its last sorry, without the space before it, since a proof may start on a new line."""
    return text[: text.rindex("sorry")].rstrip()


def indented(proof: str) -> bool:
    """Every line after the first starts with a space or is blank, so that the proof declares nothing."""
    return all(not line or line[0] in " \t" for line in proof.split("\n")[1:])


def allowed(text: str, sorry: bool) -> str:
    found = lean.forbidden(text, allow_sorry=sorry, solution=True)
    return "forbidden constructs: " + ", ".join(found) if found else ""


def compiled(text: str, library) -> str:
    ok, output = lean.check(text, library=library)
    return "" if ok else output[-3000:]


def statement_problem(text: str, library=None) -> str:
    try:
        lean.split_statement(text)
    except ValueError as error:
        return str(error)
    return allowed(text, True) or compiled(text, library)


def given_statement(text: str) -> tuple[str, str]:
    """A Lean statement of the user in the form of statement.lean, with its last theorem named `solution`, and that
    theorem as the user wrote it; ValueError with the reason if it has another form."""
    if not re.search(r"(?m)^import ", text):
        text = f"import Mathlib\n\n{text}"
    declarations = list(DECLARATION.finditer(text))
    if not declarations or not re.match(r"(theorem|lemma)\s", declarations[-1][0]):
        raise ValueError("its last declaration must be a theorem without modifiers, at the start of a line, such as "
                         "`theorem name (n : ℕ) : n + 0 = n := by sorry`")  # fmt: skip
    start, end = declarations[-1].span()
    if re.search(r"\bin\s*\Z", comment_free(text[:start])):
        raise ValueError("a line such as `open X in` before its last theorem reaches only that theorem and not the lemmas "
                         "of its proof; leave out the `in`")  # fmt: skip
    binders = re.sub(r"\s*:=\s*(by\s+)?sorry\s*\Z", "", text[end:])
    if ":=" not in text[end:]:
        binders = binders.rstrip()
    elif binders == text[end:]:
        raise ValueError("its last theorem must end the file with `:= by sorry`, without a proof")
    if another := re.search(rf"(?<![\w.'«])({KINDS}|example)\b", comment_free(binders)):
        raise ValueError(f"its last declaration, `{another[0]}`, must be a theorem that starts a line")
    formal = f"{text[:start]}theorem solution{binders} := by sorry\n"
    lean.split_statement(formal)
    if problem := allowed(formal, True):
        raise ValueError(problem)
    return formal, text[start:end] + binders


def parse_sketch(text: str, definitions: str, header: str) -> tuple[dict[str, str], str]:
    """The lemmas by name, each ending in sorry, and the theorem `solution` with its proof."""
    if not text.startswith(definitions):
        raise ValueError("the file must start with the definitions of statement.lean, verbatim")
    rest = text[len(definitions) :]
    if rest.count(header) != 1:
        raise ValueError("the header of solution must occur exactly once, verbatim")
    region, proof = rest.split(header)
    first, *blocks = re.split(r"(?m)^(?=theorem )", region)
    if first.strip():
        raise ValueError("only theorems may stand between the definitions and solution")
    lemmas = {}
    for block in blocks:
        name = re.match(r"theorem ([^\s:({\[]*)", block)[1]
        if not LEMMA_NAME.fullmatch(name) or name in RESERVED:
            raise ValueError(f"the lemma name {name!r} is not allowed")
        if folder_name(name) in map(folder_name, lemmas):
            raise ValueError(f"the lemma name {name!r} is taken (`.` and `'` count as `_`)")
        if block.count("sorry") != 1 or not re.search(r":=\s*by\s+sorry\s*$", block) or not indented(block.rstrip()):
            raise ValueError(f"lemma {name} must end with its only `:= by sorry`, with indented lines after its first")
        lemmas[name] = block.rstrip() + "\n\n"
    if not proof.strip() or not indented(proof):
        raise ValueError("the proof of solution is empty or declares something after its first line")
    return lemmas, header + proof


def sketch_problem(text: str, definitions: str, header: str, library=None) -> str:
    try:
        lemmas, solution = parse_sketch(text, definitions, header)
    except ValueError as error:
        return str(error)
    return allowed(text, True) or allowed(solution, False) or compiled(text, library) or false_lemmas(definitions, lemmas, library)


def lemma_problem(answer: str, task: str, library=None) -> str:
    prefix = before_sorry(task)
    proof = answer[len(prefix) :]
    if not answer.startswith(prefix) or not proof[:1].isspace():
        return "the file must equal task.lean up to its last sorry, which the proof replaces"
    if not proof.strip() or not indented(proof):
        return "the proof is empty or declares something after its first line"
    return allowed(proof, False) or compiled(answer, library)


def refutation_problem(text: str, definitions: str, name: str, block: str, library=None) -> str:
    """`text` must prove, as `solution`, the negation of the lemma `block` from the definitions alone."""
    claim = definitions + "theorem solution" + block[len(f"theorem {name}") :]
    ok, problem = lean.verify(claim, text, library=library, negate=True)
    return "" if ok else problem


def probe(prefix: str, probes: dict[str, str], library=None) -> dict[str, list[str]]:
    """The errors of each probe, a theorem with a proof, checked in one file after `prefix`; empty
    if the check did not finish, which is no evidence."""
    text, starts = prefix.rstrip() + "\n\n", {}
    for name, theorem in probes.items():
        starts[name] = text.count("\n") + 1
        text += theorem.rstrip() + "\n\n"
    messages = lean.messages(text, library=library)
    if messages is None or any(m["severity"] == "error" and m["pos"]["line"] < min(starts.values()) for m in messages):
        return {}
    errors = {name: [] for name in probes}
    for message in messages:
        if message["severity"] == "error":
            errors[max((n for n in starts if starts[n] <= message["pos"]["line"]), key=starts.get)].append(message["data"])
    return errors


def counterexample(errors: list[str]) -> str:
    return next((e.strip("\n=-") for e in errors if COUNTEREXAMPLE in e), "")


def false_lemmas(definitions: str, lemmas: dict[str, str], library=None) -> str:
    """The lemmas for which random testing finds a counterexample."""
    probes = {name: before_sorry(block) + "\n  plausible" for name, block in lemmas.items()}
    errors = probe(definitions, probes, library) if probes else {}
    found = {name: counterexample(messages) for name, messages in errors.items()}
    return "\n\n".join(f"lemma {name} is false. {example}" for name, example in found.items() if example)


def evidence(statement: str, library=None) -> tuple[str, str, str]:
    """A counterexample to the formal statement, if testing finds one; what Lean establishes about it, as the
    judge reads it: whether its hypotheses contradict each other and whether it is trivial; and the whole file with a
    proof by automation, if there is one, which `lean.verify` still has to accept."""
    definitions, header = lean.split_statement(statement)
    proofs = {"false_hypotheses": f"exfalso\n  {AUTOMATION}", "trivial": f"intros\n  {AUTOMATION}", "tested": "plausible"}
    probes = {name: header.replace("theorem solution", f"theorem probe_{name}", 1) + f"\n  {proof}"
              for name, proof in proofs.items()}  # fmt: skip
    errors = probe(definitions, probes, library)
    if not errors:
        return "", "The probes of Lean did not finish.", ""
    report = (f"Lean proves False from the hypotheses before the colon, so {VACUOUS} unless the source "
              "states an impossibility." if not errors["false_hypotheses"] else "Lean finds no contradiction in the hypotheses.")
    if not errors["trivial"]:
        report += " Automation alone proves the theorem; check that it was not narrowed."
    proof = next((f"{definitions}{header}\n  {proofs[name]}\n" for name in ("trivial", "false_hypotheses") if not errors[name]), "")
    return counterexample(errors["tested"]), report, proof
