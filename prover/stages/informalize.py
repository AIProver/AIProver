"""The informalization of a result in Lean: the theorem, or the negation of a false one, with every lemma of
its proof, stated and proved in mathematical language. A writer drafts it from the Lean file, a checker compares
every statement and proof with the Lean file, and the writer corrects the discrepancies once. The table from the
lemmas to their Lean names is generated, not written by the model."""

import re

from prover import utils
from prover.stages import argue

FILES = {"proved": "solution.lean", "disproved": "refutation.lean"}
KINDS = {"proved": "proof", "disproved": "disproof: the theorem `solution` proves the negation of the source's claim"}
VERDICTS = ("accurate", "revise")


def lemmas(source: str) -> list[str]:
    """The theorems of a Lean file in order, without `solution`, whose proof they serve."""
    names = re.findall(r"^(?:theorem|lemma)\s+([^\s:({\[⦃]+)", source, re.M)
    return [name for name in names if name.split(".")[-1] != "solution"]


def informalize(run) -> None:
    """Writes informal.md in the folder of a run whose status is proved or disproved."""
    status = run.state["status"]
    source = (run.folder / FILES[status]).read_text()
    names = lemmas(source)
    listed = "\n".join(f"Lemma {n}: {name}" for n, name in enumerate(names, 1)) or "(none)"
    fields = {"statement": run.source, "argument": argue.latest(run) or run.state["notes"] or "(none given)",
              "lean": source, "lemmas": listed, "kind": KINDS[status]}  # fmt: skip
    usd = run.state["usd"] / 3

    def write(name: str, label: str, feedback: str = "") -> str:
        run.ask(name, label, utils.prompt("informal", feedback=feedback, **fields), usd, tools={})
        path = run.folder / name / "informal.md"
        if not path.is_file():
            raise ValueError("the writer wrote no informal.md")
        return path.read_text()

    draft = write("4-informal_1", "Informalization, draft")
    review = run.ask("4-informal_check", "Informalization, check", utils.prompt("informal_check", draft=draft, **fields), usd,
                     verdict=("verdict", VERDICTS))
    if utils.answer(review, "verdict", VERDICTS) != "accurate":  # a check that ended at its limit has no verdict
        draft = write("4-informal_2", "Informalization, revision", f"\nA checker compared the draft below with the Lean file:\n\n"
                      f"<draft>\n{draft}\n</draft>\n\n<review>\n{review}\n</review>\n\nCorrect every discrepancy it found.\n")  # fmt: skip
    table = "\n".join(f"| Lemma {n} | `{name}` |" for n, name in enumerate(names, 1))
    verified = f"\n\n## Correspondence with the Lean file\n\nLean has checked every lemma and the {'disproof' if status == 'disproved' else 'theorem'}.\n"
    (run.folder / "informal.md").write_text(draft.rstrip() + verified + (f"\n| Lemma | Lean declaration |\n| --- | --- |\n{table}\n" if names else ""))
