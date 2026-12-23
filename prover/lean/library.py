"""Libraries: Lean files of definitions and proved theorems that a run imports as the module `Library`. A library
belongs to the Lean release on which it was added, where it always compiles; a run on another release imports it
when it compiles there and otherwise reads it as text."""

import hashlib
import os
import re
import shutil
import tempfile
from pathlib import Path

from prover import utils
from prover.lean import lean

NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
KINDS = "theorem|lemma|def|abbrev|structure|inductive|class|instance"
MODIFIERS = r"(?:(?:private|protected|noncomputable|partial|nonrec|unsafe)\s+|@\[[^\]]*\]\s*)*"
# The name ends before the `.{` of explicit universes.
DECLARATION = re.compile(rf"^{MODIFIERS}({KINDS})\b\s*((?:(?!\.\{{)[^\s:({{\[⦃])*)", re.M)
HEAD_PART = re.compile(r"/-.*?-/|--[^\n]*|import [^\n]*|\s+", re.S)  # a comment, an import, or space
HEAD = re.compile(f"(?:{HEAD_PART.pattern})*", re.S)
CONTENTS_LIMIT = 400


def _path(name: str, existing: bool = False) -> Path:
    if not NAME.fullmatch(name):
        raise ValueError("a library name has 1 to 64 letters, digits, underscores, or hyphens")
    path = utils.LIBRARIES / f"{name}.lean"
    if existing and not path.exists():
        raise ValueError(f"there is no library {name}")
    return path


def names() -> list[str]:
    return sorted(path.stem for path in utils.LIBRARIES.glob("*.lean"))


def release_of(name: str) -> str:
    """The Lean release of a library; a library stored without one belongs to the pinned release."""
    stored = _path(name).with_suffix(".release")
    return stored.read_text().strip() if stored.exists() else lean.PINNED


def add(name: str, text: str, release: str | None = None) -> None:
    """Store a library, with its release, once it compiles on `release`."""
    path = _path(name)
    utils.LIBRARIES.mkdir(parents=True, exist_ok=True)
    with utils.locked(utils.LIBRARIES / ".lock"):
        if path.exists():
            raise ValueError(f"the library {name} exists already")
        build(text, release)
        utils.write_atomic(path.with_suffix(".release"), lean.release_name(release))
        utils.write_atomic(path, text)


def build(text: str, release: str | None = None) -> Path:
    """The folder with Library.lean and Library.olean of `text`, compiled once per Lean release (see
    `lean.lean_dir`) and never changed."""
    if refused := lean.forbidden(text):
        raise ValueError(f"forbidden construct in the library: {', '.join(refused)}")
    if not text.startswith("import Mathlib"):
        raise ValueError("a library starts with `import Mathlib`")
    release = lean.release_name(release)
    folder = utils.LIBRARIES / ".build" / hashlib.sha256(f"{release}\n{text}".encode()).hexdigest()[:16]
    if folder.is_dir():
        return folder
    folder.parent.mkdir(exist_ok=True)
    temporary = Path(tempfile.mkdtemp(dir=folder.parent, prefix="tmp-"))  # renamed only when complete
    try:
        ok, output = lean.check(text, olean=temporary / "Library.olean", release=release)
        if not ok:
            raise ValueError(f"the library does not build:\n{output[-3000:]}")
        (temporary / "Library.lean").write_text(text)
        try:
            os.replace(temporary, folder)
        except OSError:
            if not folder.is_dir():  # otherwise another process built it first
                raise
    finally:
        shutil.rmtree(temporary, ignore_errors=True)
    return folder


def snapshot(name: str) -> Path:
    return build(_path(name, existing=True).read_text())


def declarations(text: str) -> list[tuple[int, str, str]]:
    """The line, kind, and full name (empty for an instance without one) of each declaration of a library."""
    found, spaces = [], []  # the namespaces that are open
    for n, line in enumerate(text.splitlines(), 1):
        if opened := re.match(r"namespace (\S+)", line):
            spaces.append(opened[1])
        elif spaces and line.strip() == f"end {spaces[-1]}":
            spaces.pop()
        elif match := DECLARATION.match(line):
            found.append((n, match[1], ".".join([*spaces, match[2]]) if match[2] else ""))
    return found


def note(folder) -> str:
    """The paragraph of a prompt that tells a model about the library of a build folder."""
    folder = Path(folder)
    entries = [f"{n}: {kind} {name}".rstrip() for n, kind, name in declarations((folder / "Library.lean").read_text())]
    cut = f"\n(the first {CONTENTS_LIMIT} of {len(entries)} declarations)" if len(entries) > CONTENTS_LIMIT else ""
    return ("\nA verified library is available. Every Lean file that uses it starts with the lines `import Mathlib` "
            f"and `import Library`. Its text is the file `{folder / 'Library.lean'}`, which `read_file` reads. Use "
            "its definitions for the objects they encode and do not restate them; its theorems may be cited. "
            "Its declarations, as `line: kind name`:\n" + "\n".join(entries[:CONTENTS_LIMIT]) + cut + "\n")


def _split(text: str) -> tuple[list[str], str]:
    """The imports at the start of a file, between which comments may stand, and the rest."""
    end, imports = HEAD.match(text).end(), []

    def take(part) -> str:
        if not part[0].startswith("import "):
            return part[0]
        imports.append(part[0].split("--")[0].strip())
        return ""

    head = re.sub(r"\n{3,}", "\n\n", HEAD_PART.sub(take, text[:end]))
    return imports, (head + text[end:]).strip("\n")


def combine(texts: list[str]) -> str:
    """One Lean file of several, with each import once and without `import Library`, which it replaces."""
    parts = [_split(text) for text in texts]
    imports = dict.fromkeys(line for found, _ in parts for line in found if line != "import Library")
    return "\n".join(imports) + "\n\n" + "\n\n".join(body for _, body in parts if body) + "\n"


def flatten(folder, text: str) -> str:
    """`text`, which imports the library of a build folder, as one file with the library in place of the import."""
    return combine([(Path(folder) / "Library.lean").read_text(), text])


def extend(name: str, run_id: str, title: str, text: str) -> None:
    """Append the solution file `text` of a run to the library, in the namespace `Run_<run_id>`."""
    space = "Run_" + re.sub(r"\W", "_", run_id)
    summary = f"run {run_id}: " + title.strip().split("\n")[0].replace("/-", "").replace("-/", "")
    if lean.forbidden(summary):
        summary = f"run {run_id}"
    with utils.locked(utils.LIBRARIES / ".lock"):
        path = _path(name, existing=True)
        current = path.read_text()
        if re.search(rf"^namespace {space}\s*$", current, re.M):
            return
        body = _split(text)[1]
        extended = f"{current.rstrip()}\n\n-- {summary}\nnamespace {space}\n\n{body}\n\nend {space}\n"
        build(extended, release_of(name))  # the library keeps compiling on its own release
        utils.write_atomic(path, extended)
