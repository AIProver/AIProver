"""The Lean checks, including the final verdict of `verify`, and the Lean releases that they use.

The project lean/ pins one release of Lean and Mathlib; another release lies in lean/releases/<release>/. A run
uses the release that AIPROVER_LEAN names, so that the run and its tool servers check with the same toolchain.
"""

import functools
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from prover import sandbox
from prover.utils import LEAN_DIR, json_lines, locked

# The memory of one check beyond the files of Mathlib, which programs share.
MEMORY_GB = float(os.environ.get("LEAN_MEMORY_GB") or min(8, sandbox.TOTAL_GB / 2))
# Lean processes that may run at once on the machine; each starts only once memory is to spare. A check needs
# about 0.4 GB of its own beyond the shared files of Mathlib, and a hard one several GB, hence 4 GB a slot.
SLOTS = int(os.environ.get("LEAN_SLOTS") or max(1, min((os.cpu_count() or 1) // 4, int(sandbox.TOTAL_GB // 4))))
LOCK_SECONDS = 1200  # longest wait for a free slot
LOCK_FILES = [f"/tmp/aiprover-v2-{os.getuid()}-lean{k}.lock" for k in range(SLOTS)]
STANDARD_AXIOMS = {"propext", "Classical.choice", "Quot.sound"}
PINNED = (LEAN_DIR / "lean-toolchain").read_text().split(":")[-1].strip()
RELEASE = re.compile(r"v4\.\d+\.\d+")  # a stable release; Mathlib tags each with the same name


def release_name(release: str | None = None) -> str:
    """`release`; by default that of the environment, and else the pinned one."""
    return (os.environ.get("AIPROVER_LEAN", "") if release is None else release) or PINNED


def lean_dir(release: str | None = None) -> Path:
    """The Lake project of a release, named as in `release_name`."""
    release = release_name(release)
    return LEAN_DIR if release == PINNED else LEAN_DIR / "releases" / release


def installed() -> list[str]:
    """The releases that a run may use: the pinned one, and those whose installation completed."""
    return [PINNED, *sorted(path.parent.name for path in (LEAN_DIR / "releases").glob("*/ready"))]


def lake() -> str:
    """The `lake` of elan, also when PATH lacks it, as for a program started from a desktop entry."""
    return shutil.which("lake") or str(Path.home() / ".elan/bin/lake")


def install(release: str, phase=lambda name: None) -> None:
    """Write the project of `release` and download its Mathlib cache, telling `phase` each step; the caller marks
    the release ready once its further steps are done."""
    if not RELEASE.fullmatch(release) or release == PINNED:
        raise SystemExit(f"a release is named like v4.28.0 and differs from the pinned {PINNED}")
    project = lean_dir(release)
    project.mkdir(parents=True, exist_ok=True)
    (project / "lean-toolchain").write_text(toolchain := f"leanprover/lean4:{release}\n")
    (project / "lakefile.toml").write_text((LEAN_DIR / "lakefile.toml").read_text().replace(PINNED, release))
    (project / "Probe.lean").write_text("import Mathlib\n#check Nat.Prime\n")
    # Mathlib's update hook would otherwise fetch the cache before the toolchain is checked.
    env = os.environ | {"MATHLIB_NO_CACHE_ON_UPDATE": "1"}
    steps = {"project": [lake(), "update"], "download": [lake(), "exe", "cache", "get"],
             "check": [lake(), "env", "lean", "Probe.lean"]}  # fmt: skip
    for name, command in steps.items():
        phase(name)
        print("$", *command, flush=True)
        subprocess.run(command, cwd=project, env=env, check=True)
        if (project / "lean-toolchain").read_text() != toolchain:
            raise SystemExit(f"Mathlib {release} requires another toolchain")


def _command(*keywords: str) -> str:
    """A command keyword; `open X in` and similar prefixes do not hide it."""
    return r"(?<![\w.'«])(" + "|".join(keywords) + r")\b"


_ATTRIBUTE = r"(?:@|\battribute\s*)\[[^\]]*"
# Constructs that run code while Lean elaborates, weaken the kernel check, or leave a gap.
FORBIDDEN = {
    "#eval": r"#eval\b",
    "#guard": r"#guard\b",
    "unsafe": r"\bunsafe\w*",
    "initialize": _command("builtin_initialize", "initialize"),
    "simproc": r"\b(d?simproc|simproc_decl)\b",
    "IO": r"\b(E|Base)?IO\b",
    "System": r"\bSystem\.\w",
    "Process": r"\bProcess\.\w",
    "evalExpr": r"\beval(Expr|Const|Decl)\b",
    "elab": r"(?<![\w.'«])(by_)?elab(_rules)?\b",
    "run_cmd": r"\b(run_cmd|run_tac|run_elab|run_meta)\b",
    "extension attribute": _ATTRIBUTE + r"\b(command_elab|term_elab|tactic|init|builtin_init|"
    r"norm_num|positivity|simproc|env_linter|code_action)\b",
    "implemented_by": r"implemented_by",
    "extern": _ATTRIBUTE + r"\bextern\b",
    "native_decide": r"\bnative_decide\b",
    "native evaluation": r"\+native\b|\bnative\s*:=|"
    r"\b(ofReduceBool|ofReduceNat|reduceBool|reduceNat|trustCompiler)\b",
    "sorry": r"\bsorry\b",
    "sorryAx": r"\bsorryAx\b",
    "admit": r"\badmit\b",
    "axiom": _command("axiom"),
    "opaque": _command("opaque"),
    "macro/syntax": _command("macro", "macro_rules", "syntax"),
    "skipKernelTC": r"skipKernelTC",
}
# Constructs that could change how the closing lines of `verify` are read; a solution needs none of them.
REINTERPRETING = {
    "notation": _command("notation3?", "infix[lr]?", "prefix", "postfix", "binder_predicate"),
    "attribute": _command("attribute") + r"|@\[",
}
SORRY_NAMES = {"sorry", "sorryAx", "admit"}


def forbidden(text: str, allow_sorry: bool = False, solution: bool = False) -> list[str]:
    """Names of the forbidden constructs in the raw text, comments included; for a part of a
    solution or its statement also those that `verify` excludes."""
    return [
        name
        for name, pattern in (FORBIDDEN | (REINTERPRETING if solution else {})).items()
        if not (allow_sorry and name in SORRY_NAMES) and re.search(pattern, text, re.M)
    ]


@functools.cache
def lean_environment(project: Path) -> tuple[str, list[str]]:
    """The `lean` binary and the LEAN_PATH entries of a Lake project, as reported by `lake env`."""
    probe = 'echo "$LEAN_PATH"; command -v lean'
    result = subprocess.run([lake(), "env", "sh", "-c", probe], cwd=project, capture_output=True, text=True)
    lines = result.stdout.splitlines()
    if result.returncode or len(lines) < 2:
        raise RuntimeError(f"`lake env` failed in {project}: {result.stderr.strip()}")
    return os.path.realpath(lines[-1]), [os.path.realpath(p) for p in lines[0].split(":") if p]


def _compile(text: str, timeout: float = 600, json_output: bool = False, library=None, olean=None,
             release: str | None = None) -> tuple[int | None, str]:
    """(exit code, output) of Lean of `release` on `text` in the sandbox; the code is None if the check did not
    run and -1 if it was stopped. `library` is a build folder to import as `Library`; with `olean` the compiled
    module is copied there."""
    if refused := forbidden(text, allow_sorry=True):
        return None, f"refused, forbidden construct: {', '.join(refused)}"
    binary, lean_path = lean_environment(lean_dir(release))
    if library:
        lean_path = [*lean_path, os.path.realpath(library)]
    toolchain = str(Path(binary).parent.parent)
    name = "Library" if olean else "Main"  # the module name is taken from the file name below the root
    flags = (["--json"] if json_output else []) + (["-R", ".", "-o", "Library.olean"] if olean else [])
    try:
        with locked(LOCK_FILES, LOCK_SECONDS), tempfile.TemporaryDirectory(prefix="lean-") as folder:
            Path(folder, f"{name}.lean").write_text(text)
            sandbox.wait_for_memory(MEMORY_GB / 2, LOCK_SECONDS)
            code, output = sandbox.run([binary, *flags, f"{name}.lean"], folder, [toolchain, *lean_path], timeout,
                                       MEMORY_GB, {"LEAN_PATH": ":".join(lean_path)})  # fmt: skip
            if olean and code == 0:
                shutil.copyfile(Path(folder, "Library.olean"), olean)
    except TimeoutError as error:
        return None, f"the machine is busy: {error}"
    return code, output


def check(text: str, library=None, olean=None, release: str | None = None) -> tuple[bool, str]:
    """Elaborate `text` with Lean in the sandbox; ok is the exit code 0. Sorry is allowed."""
    code, output = _compile(text, library=library, olean=olean, release=release)
    return code == 0, output


def messages(text: str, library=None, timeout: float = 600) -> list[dict] | None:
    """The JSON messages of a check, or None if it did not finish (timeout, busy machine, refusal)."""
    code, output = _compile(text, timeout, True, library)
    return None if code in (None, -1) else json_lines(output)


# For prompts: the constructs that a solution may not contain, other than sorry.
RULES = ", ".join(f"`{name}`" for name in FORBIDDEN | REINTERPRETING if name not in SORRY_NAMES)
RULES = ", and ".join(RULES.rsplit(", ", 1))


def split_statement(text: str) -> tuple[str, str]:
    """(definitions, header) of a file that ends in `theorem solution ... := by sorry`."""
    body = text.rstrip()
    if len(re.findall(r"\bsorry\b", body)) != 1 or not re.search(r":=\s*by\s+sorry$", body):
        raise ValueError("the file must contain exactly one sorry, the one ending `theorem solution`")
    starts = [m.start() for m in re.finditer(r"^theorem solution\b", body, re.M)]
    if len(starts) != 1:
        raise ValueError("the file must contain exactly one `theorem solution` at the start of a line")
    return body[: starts[0]], re.sub(r"\s*sorry$", "", body[starts[0] :])


def verify(statement: str, solution: str, timeout: float = 600, library=None,
           negate: bool = False) -> tuple[bool, str]:
    """Accept `solution` only if it proves exactly the theorem of `statement` with standard axioms.

    One file is compiled: the definitions, the statement as `stated` (with sorry), the rest of the
    solution, then `final_check : type_of% @stated := @solution`. Only the Lean message at the very last
    line, `#print axioms`, is read, from the JSON output. With `negate` the solution must prove the negation
    of the statement, and need not contain its header. An accepted solution comes with the axioms it uses."""
    try:
        definitions, header = split_statement(statement)
    except ValueError as error:
        return False, f"statement: {error}"
    if not solution.startswith(definitions):
        return False, "the solution must start with the definitions of the statement, unchanged"
    rest = solution[len(definitions) :]
    if header not in rest and not negate:
        return False, "the solution must contain the header of the statement verbatim"
    if refused := forbidden(solution, solution=True):
        return False, f"forbidden construct: {', '.join(refused)}"
    stated = header.replace("theorem solution", "theorem _root_.stated", 1)
    goal = "¬ type_of% @_root_.stated" if negate else "type_of% @_root_.stated"
    composed = (f"{definitions}{stated} sorry\n\n{rest.strip()}\n\n"
                f"theorem _root_.final_check : {goal} := @solution\n"
                "#print axioms _root_.final_check")
    code, output = _compile(composed, timeout, json_output=True, library=library)
    messages = json_lines(output)
    errors = [m["data"] for m in messages if m.get("severity") == "error"]
    if code != 0 or errors:
        return False, "\n".join(errors) or output
    last_line = composed.count("\n") + 1
    final = [m["data"] for m in messages if m["pos"]["line"] == last_line and m["severity"] == "information"]
    match = len(final) == 1 and re.fullmatch(
        r"'final_check' (?:depends on axioms: \[([^\]]*)\]|does not depend on any axioms)", final[0])
    if not match:
        return False, f"no axiom report for final_check on the last line: {output[-2000:]}"
    axioms = {a.strip() for a in (match.group(1) or "").split(",") if a.strip()}
    if axioms - STANDARD_AXIOMS:
        return False, f"nonstandard axioms: {', '.join(sorted(axioms - STANDARD_AXIOMS))}"
    return True, ", ".join(sorted(axioms)) or "none"
