"""The computation tools of a session: points over finite fields, SAT, Singular, msolve, and homotopy continuation.

After aiprover_orchestration/cas/ and aiprover_orchestration/sat/ of AIProver v1. `ff_points` parses a system
and executes no code of the caller; every program runs in the sandbox. CaDiCaL comes with the Lean toolchain;
./setup installs Julia in .tools/ with Singular, msolve, and HomotopyContinuation.jl (through the package
prover/ProverCompute), and builds smsg of SAT Modulo Symmetries. A tool whose program is missing is not offered.
"""

import ast
import functools
import itertools
import os
import random
import re
import shlex
import sys
import tempfile
import time
from fractions import Fraction
from pathlib import Path

from prover import sandbox
from prover.lean import lean
from prover.utils import LEAN_DIR, ROOT, SOURCE

TOOLS = ROOT / ".tools"
JULIA = TOOLS / "julia" / "bin" / "julia"
DEPOT = TOOLS / "depot"
READY = TOOLS / "ready"  # written by ./setup once Julia and its packages are installed
SMSG = TOOLS / "bin" / "smsg"  # SAT Modulo Symmetries, which ./setup builds
SMS_OPTIONS = {"non010", "triangle-vars", "cutoff", "frequency"}  # the options of smsg that `c sms` lines pass
LAUNCH = str(SOURCE / "tools" / "launch.py")
MAX_SECONDS = 1800
MAX_TERMS = 200_000  # a polynomial that expands further is refused before it fills memory
MAX_EXHAUSTIVE = 10**7  # the most points that `ff_points` enumerates
MAX_TABLE_Q = 256  # the largest prime power, not prime, whose tables `ff_points` builds
INNER = 10**4  # the points that `ff_points` enumerates for each random choice of the leading variables
MAX_SWEEP, MAX_ALL, MAX_SPLIT = 200, 1000, 8  # the most sizes, assignments, and variables of a case split
SATISFIABLE = 10  # the exit code of CaDiCaL, and the result of smsg, on a satisfiable formula
ANSWERS = {SATISFIABLE: "SATISFIABLE", 20: "UNSATISFIABLE"}
SIGNS = {ast.Add: 1, ast.UAdd: 1, ast.Sub: -1, ast.USub: -1}


def reported(function):
    """`function` with a ValueError, OSError, or RuntimeError given as its result."""

    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (OSError, ValueError, RuntimeError) as error:
            return f"error: {error}"

    return wrapper


def seconds_of(seconds: int) -> int:
    return max(1, min(seconds, MAX_SECONDS))


def cadical(project) -> Path | None:
    """CaDiCaL of the Lean toolchain of the Lean project `project`, if it has one."""
    try:
        path = Path(lean.lean_environment(project)[0]).parent / "cadical"
    except (OSError, RuntimeError):
        return None
    return path if path.exists() else None


def available(project) -> list[str]:
    """The names of the tools whose programs this machine has, for a session on the Lean project `project`."""
    return ["ff_points"] + (["sat_solve"] if cadical(project) else []) + (
        ["singular", "msolve", "homotopy"] if READY.exists() else [])  # fmt: skip


# Polynomial systems: a line `vars x, y, a1..a9`, then one polynomial (meaning p = 0), `p = q`, or `p != q`
# per line, with `#` comments. Each polynomial is a dictionary from exponent vectors to rational coefficients.


def variable_names(text: str) -> list[str]:
    names = []
    for token in filter(None, (part.strip() for part in text.split(","))):
        span = re.fullmatch(r"([A-Za-z_]\w*?)(\d+)\.\.(?:\1)?(\d+)", token)
        if span:
            names += [f"{span[1]}{k}" for k in range(int(span[2]), int(span[3]) + 1)]
        elif re.fullmatch(r"[A-Za-z_]\w*", token):
            names.append(token)
        else:
            raise ValueError(f"not a variable name: {token!r}")
    if len(set(names)) != len(names) or not 0 < len(names) <= 400:
        raise ValueError("the variables must be distinct, between 1 and 400")
    return names


def add(p: dict, q: dict, sign: int = 1) -> dict:
    total = dict(p)
    for monomial, coefficient in q.items():
        total[monomial] = total.get(monomial, 0) + sign * coefficient
    return {m: c for m, c in total.items() if c}


def multiply(p: dict, q: dict) -> dict:
    product = {}
    for m, a in p.items():
        for n, b in q.items():
            monomial = tuple(i + j for i, j in zip(m, n))
            product[monomial] = product.get(monomial, 0) + a * b
        if len(product) > MAX_TERMS:
            raise ValueError(f"a polynomial expands to more than {MAX_TERMS} terms")
    return {m: c for m, c in product.items() if c}


def polynomial(text: str, names: list[str]) -> dict:
    """The expansion of a polynomial expression, which is parsed and never executed."""
    zero, one = (0,) * len(names), Fraction(1)

    def constant(node) -> Fraction:
        value = expand(node)
        if set(value) - {zero}:
            raise ValueError(f"not a constant: {ast.unparse(node)}")
        return value.get(zero, Fraction(0))

    def expand(node) -> dict:
        op = type(getattr(node, "op", None))
        if isinstance(node, ast.Constant) and type(node.value) is int:
            return {zero: Fraction(node.value)} if node.value else {}
        if isinstance(node, ast.Name) and node.id in names:
            return {tuple(int(name == node.id) for name in names): one}
        if isinstance(node, ast.UnaryOp) and op in SIGNS:
            return add({}, expand(node.operand), SIGNS[op])
        if isinstance(node, ast.BinOp) and op in SIGNS:
            return add(expand(node.left), expand(node.right), SIGNS[op])
        if op is ast.Mult:
            return multiply(expand(node.left), expand(node.right))
        if op is ast.Div:
            divisor = constant(node.right)
            if not divisor:
                raise ValueError("division by zero")
            return {m: c / divisor for m, c in expand(node.left).items()}
        if op is ast.Pow:
            exponent, power, base = constant(node.right), {zero: one}, expand(node.left)
            if exponent.denominator != 1 or not 0 <= exponent <= 1000:
                raise ValueError("an exponent is an integer from 0 to 1000")
            for _ in range(int(exponent)):
                power = multiply(power, base)
            return power
        raise ValueError(f"not a polynomial in the variables: {ast.unparse(node)}")

    try:
        return expand(ast.parse(text.replace("^", "**"), mode="eval").body)
    except SyntaxError:
        raise ValueError(f"not a polynomial: {text!r} (write products with *)") from None


def read_system(path: Path) -> tuple[list[str], list[dict], list[dict]]:
    """The variables, the equations, and the inequations of a system file."""
    names, equations, inequations = None, [], []
    for number, line in enumerate(path.read_text().splitlines(), 1):
        line = line.split("#")[0].strip()
        try:
            if line and names is None:
                header = re.fullmatch(r"vars\s+(.+)", line)
                if not header:
                    raise ValueError("the first line is `vars <names>`")
                names = variable_names(header[1])
            elif line:
                sides = re.split(r"\s*(!=|=)\s*", line)
                if len(sides) not in (1, 3):
                    raise ValueError("a line holds one equation or inequation")
                value = add(polynomial(sides[0], names), polynomial(sides[2], names) if sides[1:] else {}, -1)
                (inequations if sides[1:2] == ["!="] else equations).append(value)
        except ValueError as error:
            raise ValueError(f"line {number}: {error}") from None
    if names is None or not equations:
        raise ValueError("no `vars` line or no equation")
    return names, [p for p in equations if p], inequations


class Field:
    """F_q, its elements the integers 0..q-1, after ff_points.py of AIProver v1. For q = p^k with k > 1, the
    base-p digits of an element are its coefficients in powers of a root of the irreducible `modulus`."""

    def __init__(self, q: int):
        unsupported = ValueError(f"q is a prime below 2^31 or a prime power up to {MAX_TABLE_Q}")
        if not 2 <= q < 2**31:
            raise unsupported
        p = self.p = next((d for d in range(2, int(q**0.5) + 1) if q % d == 0), q)
        k = self.k = next((k for k in range(1, 32) if p**k == q), 0)
        self.q = q
        if not k or k > 1 and q > MAX_TABLE_Q:
            raise unsupported
        if k == 1:
            return
        digits = lambda a: [a // p**i % p for i in range(k)]
        number = lambda c: sum(d * p**i for i, d in enumerate(c))
        monic = lambda degree: ([c // p**i % p for i in range(degree)] + [1] for c in range(p**degree))

        def remainder(a: list[int], b: list[int]) -> list[int]:
            """The remainder of `a` by the monic `b`, both coefficient lists from the lowest degree."""
            a = [x % p for x in a]
            while len(a) >= len(b):
                lead, shift = a.pop(), len(a) - len(b) + 1
                for i in range(len(b) - 1):
                    a[shift + i] = (a[shift + i] - lead * b[i]) % p
            return a

        def times(a: int, b: int) -> int:
            product = [0] * (2 * k - 1)
            for i, x in enumerate(digits(a)):
                for j, y in enumerate(digits(b)):
                    product[i + j] += x * y
            return number(remainder(product, self.modulus))

        self.modulus = next(f for f in monic(k) if all(any(remainder(f, g)) for d in range(1, k // 2 + 1)
                                                       for g in monic(d)))  # fmt: skip
        self.add_table = [[number([(x + y) % p for x, y in zip(digits(a), digits(b))]) for b in range(q)]
                          for a in range(q)]  # fmt: skip
        self.mul_table = [[times(a, b) for b in range(q)] for a in range(q)]

    def evaluator(self, polynomial: dict):
        """The function from a point to the value of `polynomial` there."""
        if any(c.denominator % self.p == 0 for c in polynomial.values()):
            raise ValueError(f"a coefficient has no value modulo {self.p}")
        terms = [(c.numerator * pow(c.denominator, -1, self.p) % self.p, m) for m, c in polynomial.items()]
        if self.k == 1:  # the text holds only integers and the point `v`
            text = " + ".join(f"{c}" + "".join(f"*pow(v[{i}], {e}, {self.q})" for i, e in enumerate(m) if e)
                              for c, m in terms)  # fmt: skip
            return eval(f"lambda v: ({text or '0'}) % {self.q}")
        add, mul = self.add_table, self.mul_table

        def value(v: list[int]) -> int:
            total = 0
            for c, m in terms:
                for i, e in enumerate(m):
                    for _ in range(e):
                        c = mul[c][v[i]]
                total = add[total][c]
            return total

        return value


@reported
def ff_points(tools, path: str, q: int, seconds: int) -> str:
    names, equations, inequations = read_system(tools._resolve(path))
    field = Field(q)
    n, deadline = len(names), time.monotonic() + seconds_of(seconds)

    # Each condition is checked as soon as its last variable has a value.
    checks = [[] for _ in range(n)]
    for p, zero in [(p, True) for p in equations] + [(p, False) for p in inequations]:
        checks[max((i for m in p for i, e in enumerate(m) if e), default=0)].append((field.evaluator(p), zero))
    holds = lambda point, depths: all((f(point) == 0) == zero for d in depths for f, zero in checks[d])
    found, seen = [], [0]  # the first points found, and the number of all

    def count(point: list[int], depth: int) -> int | None:
        """The points that extend the first `depth` coordinates of `point`, or None at the deadline."""
        if depth == n:
            seen[0] += 1
            if len(found) < 5:
                found.append(tuple(point))
            return 1
        total = 0
        for value in range(q):
            point[depth] = value
            if holds(point, [depth]):
                more = count(point, depth + 1)
                if more is None or time.monotonic() > deadline:
                    return None
                total += more
        return total

    if q**n <= MAX_EXHAUSTIVE:
        total = count([0] * n, 0)
        answer = f"exactly {total} points of the {q}^{n}" if total is not None else \
            f"at least {seen[0]} points; the time limit ended the enumeration"  # fmt: skip
    else:
        inner = max(k for k in range(n) if q**k <= INNER)
        leading, counts, generator = n - inner, [], random.Random(0)
        while time.monotonic() < deadline:
            point = [generator.randrange(q) for _ in range(leading)] + [0] * inner
            sample = count(point, leading) if holds(point, range(leading)) else 0
            if sample is None:
                break
            counts.append(sample)
        if not counts:
            raise ValueError("no sample finished in time; list the variables that the equations constrain first")
        mean = sum(counts) / len(counts)
        error = (sum((c - mean) ** 2 for c in counts) / max(1, len(counts) - 1) / len(counts)) ** 0.5
        answer = (f"about {mean * q**leading:.4g} points (standard error {error * q**leading:.3g}) of the {q}^{n}, "
                  f"from {len(counts)} random values of the first {leading} variables")  # fmt: skip
    shown = "\n".join("(" + ", ".join(f"{a}={b}" for a, b in zip(names, p)) + ")" for p in found[:5])
    encoding = "" if field.k == 1 else (f" An element is the integer whose base-{field.p} digits are its coefficients "
                                        f"in powers of a root of {field.modulus} (lowest degree first).")  # fmt: skip
    return f"F_{q}: {answer}.{encoding}\n{shown}".strip()


def names_of(text: str) -> dict[int, str]:
    return {int(number): name for number, name in re.findall(r"^c var (\d+) (\S+)", text, re.M)}


def append(text: str, clauses: list[list[int]], variables: int = 0) -> str:
    """The formula with `clauses` added and its header updated."""
    if not clauses:
        return text
    header = re.search(r"^p cnf (\d+) (\d+)", text, re.M)
    added = "".join(" ".join(map(str, clause)) + " 0\n" for clause in clauses)
    return (text[: header.start()] + f"p cnf {variables or header[1]} {int(header[2]) + len(clauses)}"
            + text[header.end():].rstrip("\n") + "\n" + added)  # fmt: skip


def with_lex(text: str) -> str:
    """The formula with the clauses of its lines `c lex V W [G]`, which state that the values of the literals V
    are lexicographically at most those of W whenever the literals G hold. A fresh variable per position records
    that the prefixes before it are equal."""
    top, clauses = int(re.search(r"^p cnf (\d+)", text, re.M)[1]), []
    for line in re.findall(r"^c lex\b.*$", text, re.M):
        fields = line.split()[2:]
        try:
            v, w, guards = ([int(x) for x in f.split(",")] if f else [] for f in [*fields, ""][:3])
        except ValueError:
            v = []
        if not 2 <= len(fields) <= 3 or not v or len(v) != len(w) or 0 in v + w + guards:
            raise ValueError(f"malformed line {line!r}; its lists are separated by commas")
        premise = [-g for g in guards]
        for i, (a, b) in enumerate(zip(v, w)):
            clauses.append(premise + [-a, b])
            if i + 1 < len(v):
                top += 1
                clauses += [premise + [a, b, top], premise + [-a, -b, top]]
                premise = [-top]
    return append(text, clauses, top)


def formula_text(tools, real: Path, arguments: list[str], deadline: float, lex: bool) -> str:
    """The DIMACS text of a file, or of the output of a Python script, which is kept as <script>.cnf; with the
    clauses of its `c lex` lines if `lex`."""
    if real.suffix == ".py":
        formula = tools._resolve(real.with_suffix(".cnf").name, write=True)
        code, output = sandbox.run([sys.executable, LAUNCH, "print", str(formula), str(real), *arguments],
                                   tools.folder, [*tools.reads, LAUNCH], max(1, deadline - time.monotonic()))
        if code:
            raise RuntimeError(f"the script failed with exit code {code}\n{output}")
        real = formula
    text = real.read_text()
    if not re.search(r"^p cnf \d+ \d+", text, re.M):
        raise ValueError("no line `p cnf <variables> <clauses>`")
    return with_lex(text) if lex else text


def decide(tools, text: str, deadline: float, extra=(), proof: Path | None = None):
    """CaDiCaL's answer on `text` with the clauses `extra`, a satisfying assignment, the seconds, and the output."""
    solver, seconds = cadical(tools.lean_project), max(1, round(deadline - time.monotonic()))
    with tempfile.TemporaryDirectory(dir=tools.folder) as scratch:
        formula, witness = Path(scratch, "formula.cnf"), Path(scratch, "witness")
        formula.write_text(append(text, list(extra)))
        options = ["-q", "-t", str(seconds), "-w", str(witness), str(formula)]
        options += ["--lrat=1", "--no-binary", str(proof)] if proof else []
        start = time.monotonic()
        code, output = sandbox.run([sys.executable, LAUNCH, "limit", str(solver), *options], tools.folder,
                                   [str(solver.parent.parent), LAUNCH], seconds + 30)  # fmt: skip
        values = witness.read_text().splitlines() if code == SATISFIABLE else []
    literals = [int(x) for line in values if line.startswith("v ") for x in line.split()[1:] if x != "0"]
    return ANSWERS.get(code, "UNKNOWN"), literals, time.monotonic() - start, output


def single(tools, text: str, certificate: str, deadline: float) -> str:
    proof = tools.folder / f"{certificate}.lrat" if certificate else None
    answer, literals, took, output = decide(tools, text, deadline, proof=proof)
    lrat = " ".join(proof.read_text().split()) if proof and answer == "UNSATISFIABLE" else ""
    if proof:
        proof.unlink(missing_ok=True)
    head, names = f"{answer} ({took:.1f} s)", names_of(text)
    if answer == "SATISFIABLE":
        values = [f"{names[abs(x)]} = {str(x > 0).lower()}" for x in literals if abs(x) in names]
        return "\n".join([head, *(values if names else ["v " + " ".join(map(str, literals))])])
    if not lrat:
        return head if answer == "UNSATISFIABLE" else f"{head}\n{output[-2000:]}"
    clauses = " ".join(line for line in text.splitlines() if line.strip() and not line.startswith("c"))
    lean_file = tools.folder / f"{certificate}.lean"
    lean_file.write_text(f'lrat_proof {certificate}\n  "{" ".join(clauses.split())}"\n  "{lrat}"\n')
    return (f"{head}; wrote {lean_file.name} ({len(lrat) // 1000} kB of certificate). It needs "
            "`import Mathlib.Tactic.Sat.FromLRAT`; its theorem binds one proposition per variable, variable 1 "
            "first, and states that some clause is false.")  # fmt: skip


def sweep_sizes(tools, real: Path, arguments: list[str], sizes: str, deadline: float, lex: bool) -> str:
    """One line per size, appended to the arguments of the script: the answer and its time."""
    bounds = re.fullmatch(r"(\d+)\.\.(\d+)", sizes)
    if real.suffix != ".py" or not bounds:
        raise ValueError("sweep A..B needs a Python script and two sizes")
    lines = []
    for size in range(int(bounds[1]), min(int(bounds[2]), int(bounds[1]) + MAX_SWEEP - 1) + 1):
        if deadline - time.monotonic() < 1:
            lines.append(f"{size}: not decided (time limit)")
            break
        answer, _, took, _ = decide(tools, formula_text(tools, real, [*arguments, str(size)], deadline, lex), deadline)
        lines.append(f"{size}: {answer} ({took:.1f} s)")
    return "\n".join(lines)


def split_cases(tools, text: str, variables: str, deadline: float) -> str:
    """The answer and time of each case of the named or numbered variables."""
    names = names_of(text)
    numbers = {name: number for number, name in names.items()}
    try:
        chosen = [numbers.get(item) or abs(int(item)) for item in map(str.strip, variables.split(","))]
    except ValueError:
        chosen = [0]
    if 0 in chosen:
        raise ValueError(f"split names an unknown variable: {variables!r}")
    if len(chosen) > MAX_SPLIT:
        raise ValueError(f"at most {MAX_SPLIT} variables to split on")
    lines = []
    for signs in itertools.product((True, False), repeat=len(chosen)):
        case = [v if s else -v for v, s in zip(chosen, signs)]
        description = ", ".join(f"{names.get(abs(x), abs(x))} = {str(x > 0).lower()}" for x in case)
        if deadline - time.monotonic() < 1:
            lines.append(f"{description}: not decided (time limit)")
            continue
        answer, _, took, _ = decide(tools, text, deadline, [[x] for x in case])
        lines.append(f"{description}: {answer} ({took:.1f} s)")
    return "\n".join(lines)


def enumerate_solutions(tools, text: str, limit: int, deadline: float) -> str:
    """Distinct assignments of the named variables, found one at a time and excluded by blocking clauses."""
    names, found, answer = names_of(text), [], "SATISFIABLE"
    if not names:
        raise ValueError("all_solutions needs lines `c var N name` that name the variables to count")
    while len(found) < limit and answer == "SATISFIABLE":
        if deadline - time.monotonic() < 1:
            answer = "UNKNOWN"
            break
        answer, literals, _, _ = decide(tools, text, deadline, [[-x for x in named] for named in found])
        if answer == "SATISFIABLE":
            found.append([x for x in literals if abs(x) in names])
    head = {"UNSATISFIABLE": f"exactly {len(found)} assignment(s) of the named variables",
            "UNKNOWN": f"at least {len(found)} assignment(s); the time limit ended the count"}.get(
        answer, f"at least {len(found)} assignment(s); the limit of {limit} ended the count")  # fmt: skip
    shown = (f"#{k}: " + " ".join(f"{names[abs(x)]}={int(x > 0)}" for x in named)
             for k, named in enumerate(found[:20], 1))  # fmt: skip
    return "\n".join([head, *shown])


def graphs(tools, text: str, vertices: int, seconds: int, limit: int) -> str:
    """The answer of SAT Modulo Symmetries on the graphs with `vertices` vertices, or with `limit`, all graphs up
    to isomorphism, at most `limit` of them shown."""
    options = []
    for name, value in re.findall(r"--([\w-]+)(?: +([^-\s]\S*))?", "\n".join(re.findall(r"^c sms (.*)$", text, re.M))):
        if name not in SMS_OPTIONS:
            raise ValueError(f"the option --{name} of SMS is not one of {', '.join(sorted(SMS_OPTIONS))}")
        options += [f"--{name}", value] if value else [f"--{name}"]
    with tempfile.TemporaryDirectory(dir=tools.folder) as scratch:
        formula = Path(scratch, "graph.cnf")
        formula.write_text(text)
        start = time.monotonic()
        code, output = sandbox.run([str(SMSG), "--vertices", str(vertices), "--dimacs", str(formula), "--timeout",
                                    str(seconds), *options, *(["--all-graphs"] if limit else [])],
                                   tools.folder, [str(SMSG.parent)], seconds + 30)  # fmt: skip
    took, result = time.monotonic() - start, re.findall(r"^Result: (\d+)", output, re.M)
    if not result:
        raise RuntimeError(f"smsg failed with exit code {code}\n{output[-4000:]}")
    answer, found = ANSWERS.get(int(result[-1]), "UNKNOWN"), [line for line in output.splitlines() if line[:1] == "["]
    if not limit:
        return "\n".join([f"{answer} ({took:.1f} s)", *found[:1]])
    count = int(next(iter(re.findall(r"^Number of graphs: (\d+)", output, re.M)), len(found)))
    head = f"exactly {count} graph(s) up to isomorphism" if answer == "UNSATISFIABLE" else \
        f"at least {count} graph(s); the time limit ended the count"  # fmt: skip
    return "\n".join([f"{head} ({took:.1f} s)", *found[:limit]])


@reported
def sat_solve(tools, path: str, arguments: str, certificate: str, seconds: int, graph: int = 0, sweep: str = "",
              split: str = "", all_solutions: int = 0, lex: bool = True) -> str:  # fmt: skip
    if sum(map(bool, (sweep, split, all_solutions, certificate))) > 1 or graph and (sweep or split or certificate):
        raise ValueError("sweep, split, all_solutions, and certificate exclude one another, and graph combines "
                         "only with all_solutions")  # fmt: skip
    if certificate and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", certificate):
        raise ValueError("the certificate is named by a Lean identifier")
    if graph and not SMSG.exists():
        raise ValueError("graph needs smsg (SAT Modulo Symmetries), which ./setup installs")
    real, deadline, arguments = tools._resolve(path), time.monotonic() + seconds_of(seconds), shlex.split(arguments)
    if sweep:
        return sweep_sizes(tools, real, arguments, sweep, deadline, lex)
    text = formula_text(tools, real, arguments, deadline, lex)
    if graph:
        return graphs(tools, text, graph, seconds_of(seconds), min(all_solutions, MAX_ALL))
    if all_solutions:
        return enumerate_solutions(tools, text, min(all_solutions, MAX_ALL), deadline)
    if split:
        return split_cases(tools, text, split, deadline)
    return single(tools, text, certificate, deadline)


def julia(mode: str, arguments: list[str], folder, reads: list, seconds: int, threads: int = 1) -> str:
    """Run a mode of ProverCompute in the sandbox, where its depot is only read; its exit code and output."""
    command = [str(JULIA), "--startup-file=no", "--history-file=no", "-t", str(threads), "-e",
               "using ProverCompute; ProverCompute.main(ARGS)", mode, *arguments]  # fmt: skip
    env = {"JULIA_DEPOT_PATH": str(DEPOT), "JULIA_PKG_OFFLINE": "true"}
    code, output = sandbox.run(command, folder, [str(TOOLS), str(SOURCE / "ProverCompute"), *reads],
                               seconds_of(seconds) + 30, lean.MEMORY_GB, env)  # fmt: skip
    return f"exit code {code}\n{output}"


@reported
def singular(tools, path: str, seconds: int) -> str:
    return julia("singular", [str(tools._resolve(path))], tools.folder, tools.reads, seconds)


@reported
def msolve(tools, path: str, options: str, seconds: int) -> str:
    return julia("msolve", ["-f", str(tools._resolve(path)), *shlex.split(options)], tools.folder, tools.reads,
                 seconds)  # fmt: skip


@reported
def homotopy(tools, path: str, certify: bool, seconds: int, decompose: bool = False, out: str = "") -> str:
    names, equations, inequations = read_system(tools._resolve(path))
    target = tools._resolve(out, write=True) if out else None
    if not all(inequations):
        return "no solutions: an inequation is identically zero"
    if decompose and inequations:
        raise ValueError("decompose ignores inequations; drop them, or add t*g = 1 with a new variable t for each "
                         "inequation g != 0")  # fmt: skip
    if len(equations) < len(names) and not decompose:
        raise ValueError("fewer equations than variables, so the solutions are not isolated; use decompose, or add "
                         "random linear equations to slice the variety")  # fmt: skip
    # One line per polynomial: its kind, then per term the numerator, the denominator, and the exponents.
    lines = [" ".join(names)] + [f"{kind} " + ";".join(f"{c.numerator} {c.denominator} " + " ".join(map(str, m))
                                                       for m, c in p.items())
                                 for kind, ps in [("E", equations), ("I", inequations)] for p in ps if p]  # fmt: skip
    with tempfile.TemporaryDirectory(prefix="homotopy-") as folder:
        system, result = Path(folder, "system.txt"), Path(folder, "result.json")
        system.write_text("\n".join(lines) + "\n")
        mode = "decompose" if decompose else "certify" if certify else "solve"
        output = julia("homotopy", [str(system), "10", mode, str(result) if out else ""], folder, [], seconds,
                       min(4, os.cpu_count() or 1))  # fmt: skip
        if target and result.exists():
            target.write_text(result.read_text())
            output += f"\nThe full result is in {out}."
        return output


if __name__ == "__main__":  # for ./setup
    missing = sorted({"ff_points", "sat_solve", "singular", "msolve", "homotopy"} - set(available(LEAN_DIR)))
    print(f"Tools without their programs: {', '.join(missing)}." if missing else "All computation tools are available."
          + ("" if SMSG.exists() else " Without smsg, sat_solve offers no search of graphs."))
