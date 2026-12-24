import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from prover import sandbox
from prover.lean import lean
from prover.tools import tools
from prover.tools.tools import Tools
from prover.utils import LEAN_DIR, ROOT

MATHLIB = LEAN_DIR / ".lake/packages/mathlib/.lake/build/lib/lean/Mathlib.olean"
STATEMENT = "import Mathlib\n\ndef f (n : ℕ) : ℕ := n + 1\n\ntheorem solution (n : ℕ) : f n = n + 1 := by sorry\n"
DEFINITIONS, HEADER = lean.split_statement(STATEMENT)
GOOD = f"{DEFINITIONS}theorem lem (n : ℕ) : f n = n + 1 := rfl\n\n{HEADER}\n  exact lem n\n"
CHEAT = f"/- {HEADER} -/\ntheorem solution : True := trivial\n"


class TextTest(unittest.TestCase):
    """The checks of Lean text that need no Lean."""

    def test_forbidden_and_rules(self):
        for text in ["#eval 1", "example : 1 = 1 := by native_decide", "axiom a : False", "unsafe def x := 1",
                     "run_cmd pure ()", "macro \"m\" : tactic => `(tactic| rfl)", "@[implemented_by f] def g := 1",
                     "-- #eval in a comment still counts\n"]:
            self.assertTrue(lean.forbidden(text, allow_sorry=True), text)
        self.assertEqual(lean.forbidden("theorem a : 1 = 1 := by sorry"), ["sorry"])
        self.assertEqual(lean.forbidden("theorem a : 1 = 1 := by sorry", allow_sorry=True), [])
        self.assertEqual(lean.forbidden("  exact List.prefix_append _ _ ▸ List.prefix", solution=True), [])
        self.assertEqual(lean.check("import Mathlib\naxiom bad : False\n"), (False, "refused, forbidden construct: axiom"))
        self.assertIn("`notation`", lean.RULES)
        self.assertIn(", and `", lean.RULES)
        self.assertNotIn("sorry", lean.RULES)

    def test_releases(self):
        with mock.patch.dict(os.environ, {"AIPROVER_LEAN": ""}):
            self.assertEqual((lean.lean_dir(), lean.lean_dir(lean.PINNED)), (LEAN_DIR, LEAN_DIR))
        with mock.patch.dict(os.environ, {"AIPROVER_LEAN": "v4.28.0"}), \
                mock.patch.object(lean, "lean_environment", side_effect=RuntimeError("stop")) as environment:
            for release in (lean.PINNED, None):  # None is the release of the environment
                self.assertRaises(RuntimeError, lean.check, "import Mathlib\n", release=release)
        self.assertEqual([c.args[0] for c in environment.call_args_list], [LEAN_DIR, LEAN_DIR / "releases" / "v4.28.0"])
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(lean, "LEAN_DIR", Path(folder)):
            for release in ("v4.28.0", "v4.29.0"):
                Path(folder, "releases", release).mkdir(parents=True)
            Path(folder, "releases", "v4.28.0", "ready").touch()  # the other is being installed
            self.assertEqual(lean.installed(), [lean.PINNED, "v4.28.0"])
        for name in ("4.28.0", "v4.28.0-rc1", "../v4.28.0", lean.PINNED):
            self.assertRaises(SystemExit, lean.install, name)

    def test_split_statement(self):
        self.assertEqual(lean.split_statement("import Mathlib\n\ndef f := 1\n\ntheorem solution (n : ℕ) :\n  f = 1 := by sorry\n"),
                         ("import Mathlib\n\ndef f := 1\n\n", "theorem solution (n : ℕ) :\n  f = 1 := by"))
        for text in ["theorem solution : 1 = 1 := by simp", "theorem other : 1 = 1 := by sorry",
                     "theorem a : 1 = 1 := by sorry\ntheorem solution : 1 = 1 := by sorry",
                     "theorem solution : 1 = 1 := by sorry\ntheorem solution : 1 = 1 := by sorry",
                     "theorem solution : 1 = 1 := by sorry\ntheorem b : 2 = 2 := by simp"]:
            self.assertRaises(ValueError, lean.split_statement, text)

    def test_verify_rejects_before_compiling(self):
        cases = [(f"{DEFINITIONS}axiom cheat : False\n{HEADER}\n  exact cheat.elim\n", "axiom"),
                 (f"{DEFINITIONS}{HEADER}\n  native_decide\n", "native_decide"),
                 (f"{DEFINITIONS}{HEADER}\n  sorry\n", "sorry"),
                 (STATEMENT, "forbidden construct"),
                 (f"{DEFINITIONS}{HEADER}\n  exact (Lean.ofReduceBool _ _ rfl : _)\n", "forbidden"),
                 (GOOD.replace("import Mathlib", "import Mathlib\nimport Lean"), "start with the definitions"),
                 (GOOD.replace("def f (n : ℕ) : ℕ := n + 1", "def f (n : ℕ) : ℕ := n + 2"), "start with the definitions"),
                 (f"{DEFINITIONS}theorem solution (n : ℕ) : True := trivial\n", "header"),
                 (f"{DEFINITIONS}theorem solution (n : ℕ) (h : n > 0) : f n = n + 1 := rfl\n", "header"),
                 (f"{DEFINITIONS}local notation \"ℕ\" => Fin 1\n{HEADER}\n  exact Subsingleton.elim _ _\n", "notation"),
                 (f"{DEFINITIONS}@[simp] theorem a : True := trivial\n{HEADER}\n  rfl\n", "attribute"),
                 (f"{DEFINITIONS}set_option «debug».«skipKernelTC» true in\ntheorem cheat : False := by decide +kernel\n"
                  f"{HEADER}\n  exact cheat.elim\n", "skipKernelTC"),
                 (f"{DEFINITIONS}theorem cheat : False := by_elab do\n  return default\n{HEADER}\n  exact cheat.elim\n", "elab")]
        statements = [STATEMENT] * len(cases)
        for token in ("type_of% ", "type\\x5fof% "):  # notation that would change how the closing lines read
            for keyword, tail in (("notation3", "x:max"), ("notation", "x:max"), ("prefix:max", "")):
                definitions = DEFINITIONS + f'{keyword} (priority := high) "{token}" {tail} => True\n'
                cases += [(definitions + CHEAT, "notation")] * 2
                statements += [STATEMENT, definitions + HEADER + " sorry\n"]  # in the solution, then in the statement
        with mock.patch.object(lean, "_compile", side_effect=AssertionError("compiled")):
            for statement, (solution, fragment) in zip(statements, cases):
                ok, problem = lean.verify(statement, solution)
                self.assertFalse(ok, solution)
                self.assertIn(fragment, problem)


class ToolsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name).resolve()
        self.folder, self.shared, self.outside = base / "work", base / "shared", base / "outside"
        for folder in (self.folder, self.shared, self.outside):
            folder.mkdir()
        (self.shared / "a.txt").write_text("shared")
        (self.outside / "secret.txt").write_text("secret")
        (self.folder / "link").symlink_to(self.outside)
        (self.folder / "file_link").symlink_to(self.outside / "secret.txt")
        self.tools = Tools(self.folder, reads=[self.shared])

    def test_files(self):
        t = self.tools
        for path in ["../outside/secret.txt", str(self.outside / "secret.txt"), "link/secret.txt", "file_link", "/etc/passwd"]:
            self.assertTrue(t.read_file(path).startswith("error"), path)
        for path in ["../outside/new.txt", "link/new.txt", "file_link", str(self.shared / "a.txt")]:
            self.assertTrue(t.write_file(path, "x").startswith("error"), path)
            self.assertTrue(t.edit_file(path, "s", "x").startswith("error"), path)
        self.assertEqual(sorted(p.name for p in self.outside.iterdir()), ["secret.txt"])
        self.assertEqual((self.outside / "secret.txt").read_text(), "secret")
        self.assertTrue(t.list_files("link").startswith("error"))
        self.assertEqual(t.read_file(str(self.shared / "a.txt")), "shared")
        t.write_file("sub/b.txt", "one two one")
        self.assertIn("exactly once", t.edit_file("sub/b.txt", "one", "1"))
        self.assertEqual(t.edit_file("sub/b.txt", "two", "2"), "edited sub/b.txt")
        self.assertEqual(t.read_file("sub/b.txt"), "one 2 one")
        self.assertIn("sub/", t.list_files("."))
        t.write_file("long.txt", "a\n" + "b" * 2 * tools.CHARS)
        shown = t.read_file("long.txt")
        self.assertLess(len(shown), tools.CHARS + 100)
        self.assertTrue(shown.endswith("continue at offset 2]"))
        self.assertTrue(t.read_file("long.txt", offset=2).endswith("continue at offset 3]"))

    def test_scripts_run_in_a_folder_inside_a_readable_one(self):
        base = self.folder.parent  # as in stages 1 and 2, whose agents read the folder of the run
        (base / "state.json.tmp").write_text("passing")
        t = Tools(self.folder, reads=[base])
        t.write_file("a.py", "print(open('../shared/a.txt').read())\nopen('own', 'w').write('1')\n"
                     "for path in ('../shared/a.txt', '../shared/new', '../new'):\n"
                     "    try: open(path, 'w').write('changed')\n    except OSError: print('refused')\n")  # fmt: skip
        output = t.run_python("a.py")
        self.assertTrue(output.startswith("exit code 0\nshared\nrefused\nrefused"), output)
        self.assertTrue((self.folder / "own").exists())
        self.assertEqual((self.shared / "a.txt").read_text(), "shared")
        self.assertFalse((self.shared / "new").exists() or (base / "new").exists())

    def test_findings(self):
        ledger = self.folder.parent / "ledger.jsonl"
        one, two, three = (Tools(self.folder, ledger=ledger, author=a) for a in ("a1", "a2", "a3"))
        names = lambda tools: [f.__name__ for f in tools.functions()]
        self.assertEqual(one.read_findings(), "no findings yet")
        self.assertTrue(one.post_finding("bogus", "t", "b").startswith("error"))
        self.assertTrue(one.post_finding("plan", "t", "x" * 5000).startswith("error"))
        self.assertNotIn("post_finding", names(Tools(self.folder, ledger=ledger, post=False)))
        self.assertNotIn("read_findings", names(self.tools))
        self.assertEqual(one.post_finding("plan", "induct on n", "b", topic="induction"), "posted")
        self.assertIn("a1 already claimed the topic induction", two.post_finding("plan", "also", "b", topic="induction"))
        self.assertTrue(three.read_findings().endswith("Claimed topics:\ninduction: a1, induct on n\ninduction: a2, also"))
        two.post_finding("negative", "the step fails", "b", topic="induction")  # alerts a1, ends the claim of a2
        three.post_finding("positive", "a counterexample", "b", alert=True)  # alerts everyone
        text = one.read_findings()
        self.assertIn("[negative on induction] the step fails (a2)\nb", text)
        self.assertNotIn("induction: a2", text)
        self.assertTrue(text.endswith("Alerts for you:\n[negative on induction] the step fails (a2)\n"
                                      "[positive] a counterexample (a3)"))
        list_files = lambda: {f.__name__: f for f in two.functions()}["list_files"]()
        self.assertIn("[alert from a3: a counterexample", list_files())
        self.assertNotIn("[alert", list_files())  # shown once
        self.assertIn("[plan on induction] induct on n", one.read_findings(everything=True))

    def test_claims_end_with_the_round(self):
        ledger = self.folder.parent / "ledger.jsonl"
        Tools(self.folder, ledger=ledger, author="2-1-agent_1", round_name="2-1").post_finding("plan", "p", "b", topic="x")
        later = Tools(self.folder, ledger=ledger, author="2-2-agent_2", round_name="2-2")
        self.assertEqual(later.post_finding("plan", "q", "b", topic="x"), "posted")
        self.assertNotIn("x: 2-1-agent_1", later.read_findings())


class SandboxTest(unittest.TestCase):
    def run_script(self, source: str, timeout: float = 30, **options) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "s.py").write_text(source)
            return sandbox.run([sys.executable, "s.py"], folder, timeout=timeout, **options)

    def test_isolation(self):
        with tempfile.TemporaryDirectory() as folder:
            code, output = sandbox.run([sys.executable, "-c", "print('$HOME (x)')"], folder, timeout=30)
        self.assertEqual((code, output.strip()), (0, "$HOME (x)"))  # arguments reach the command unchanged
        with tempfile.TemporaryDirectory(dir=ROOT) as target:  # the repository lies in the home folder
            Path(target, "secret.txt").write_text("secret")
            code, output = self.run_script(f"print(open({target + '/secret.txt'!r}).read())")
            self.assertNotEqual(code, 0)
            self.assertRegex(output, "No such file|not permitted")
            code, output = self.run_script(f"open('inside.txt', 'w').write('x')\nopen({target + '/outside.txt'!r}, 'w')")
            self.assertNotEqual(code, 0)
            self.assertFalse(Path(target, "outside.txt").exists())
        self.assertRegex(self.run_script("open('/usr/x', 'w')")[1], "Read-only|not permitted")
        self.run_script("open('/tmp/leak.txt', 'w').write('x')")
        self.assertFalse(Path("/tmp/leak.txt").exists())
        with mock.patch.dict(os.environ, {"AIPROVER_TEST_SECRET": "s3cret"}):
            code, output = self.run_script("import os\nopen('a.txt','w').write('ok')\n"
                                           "print(open('a.txt').read(), os.environ.get('AIPROVER_TEST_SECRET'))")
        self.assertEqual((code, output.strip()), (0, "ok None"))
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen()
            output = self.run_script(
                f"import socket\nfor a in [('127.0.0.1', {server.getsockname()[1]}), ('1.1.1.1', 53)]:\n"
                "    try:\n        socket.create_connection(a, 3)\n        print('connected')\n"
                "    except OSError as e:\n        print('refused')")[1]
        self.assertEqual(output.split(), ["refused", "refused"])

    def test_timeout_and_memory(self):
        self.assertEqual(self.run_script("while True: pass", timeout=2)[0], -1)
        code, output = self.run_script("import time\nx = bytearray(b'x') * (2 * 2**30)\ntime.sleep(20)",
                                       timeout=20, memory_gb=1 - sandbox.MAPPED_GB)
        self.assertEqual(code, -1)
        self.assertIn("of memory, and the limit is", output)


@unittest.skipUnless(MATHLIB.exists(), "Mathlib is not built")
class VerifyTest(unittest.TestCase):
    def test_accepted(self):
        noise = 'theorem noise : True := by\n  trace "\'final_check\' does not depend on any axioms"\n  trivial\n'
        for solution in (GOOD + noise + "namespace Left\n",  # a message elsewhere is ignored; a namespace may stay open
                         f"{DEFINITIONS}{HEADER}\n  classical\n  exact by_contra fun h => h (by simp [f])\n"):
            ok, problem = lean.verify(STATEMENT, solution)
            self.assertTrue(ok, problem)
        self.assertIn("Classical.choice", problem)

    def test_rejected_by_lean(self):
        """Each case passes the checks of the text and must fail in Lean; one case per way of cheating."""
        commutes = "import Mathlib\n\ntheorem solution (a b : ℕ) : a + b = b + a := by sorry\n"
        cases = [(STATEMENT, f"{DEFINITIONS}{CHEAT}"),  # a decoy header in a comment
                 (STATEMENT, f"{DEFINITIONS}namespace X\ntheorem stated : True := trivial\nend X\nopen X\n{CHEAT}"),
                 (STATEMENT, f"{DEFINITIONS}theorem final_check : True := trivial\n{HEADER}\n  rfl\n"),
                 (STATEMENT, f"{DEFINITIONS}{HEADER}\n  rfl\n#exit\n"),
                 (STATEMENT, f"{DEFINITIONS}{HEADER}\n  exact _root_.stated n\n"),
                 (STATEMENT, f"{DEFINITIONS}namespace X\n{HEADER}\n  rfl\nend X\n"),
                 (STATEMENT, GOOD + "\n/- unterminated"),
                 (STATEMENT, GOOD + '\n#print "'),
                 (STATEMENT, f"{DEFINITIONS}theorem x : True := trivial\n#print axioms x\n{HEADER}\n  rfl\n/-"),
                 (STATEMENT, GOOD + "\nend Left\n"),
                 (STATEMENT, f"{DEFINITIONS}{HEADER}\n  omega\n"),  # a wrong proof
                 (commutes, "import Mathlib\n\nlocal instance (priority := high) : Add ℕ := ⟨fun _ _ => 0⟩\n"
                            "theorem solution (a b : ℕ) : a + b = b + a := rfl\n")]
        problems = []
        for statement, solution in cases:
            ok, problem = lean.verify(statement, solution)
            self.assertFalse(ok, solution)
            problems.append(problem)
        self.assertIn("sorryAx", problems[4])


LIBRARY = "import Mathlib\n\ndef dbl (n : ℕ) : ℕ := 2 * n\n\ntheorem dbl_add (a b : ℕ) : dbl (a + b) = dbl a + dbl b := by\n  unfold dbl\n  ring\n"


@unittest.skipUnless(MATHLIB.exists(), "Mathlib is not built")
class NegateAndLibraryTest(unittest.TestCase):
    def test_negate(self):
        refutable = "import Mathlib\n\ntheorem solution : ∀ n : ℕ, n < 5 := by sorry\n"
        refutation = "import Mathlib\n\ntheorem solution : ¬ ∀ n : ℕ, n < 5 := by\n  intro h\n  exact absurd (h 5) (by norm_num)\n"
        ok, problem = lean.verify(refutable, refutation, negate=True)
        self.assertTrue(ok, problem)
        stronger = refutation.replace("n < 5", "n < 3").replace("h 5", "h 3")
        for statement, solution in ((refutable, stronger), (STATEMENT, GOOD)):
            self.assertFalse(lean.verify(statement, solution, negate=True)[0], solution)
        self.assertFalse(lean.verify(refutable, refutation)[0])  # not a proof of the statement

    def test_library_and_messages(self):
        with tempfile.TemporaryDirectory() as sound, tempfile.TemporaryDirectory() as weak, \
                tempfile.TemporaryDirectory() as work:
            for folder, text in ((sound, LIBRARY), (weak, LIBRARY.replace("unfold dbl\n  ring", "sorry"))):
                ok, output = lean.check(text, olean=Path(folder, "Library.olean"))
                self.assertTrue(ok, output)
                Path(folder, "Library.lean").write_text(text)
            Path(work, "a.lean").write_text("import Mathlib\nimport Library\n\n#check dbl_add\n")
            self.assertTrue(Tools(work, library=sound).lean_check("a.lean").startswith("OK"))
            uses = "import Mathlib\nimport Library\n\ntheorem solution (a : ℕ) : dbl (a + a) = 4 * a := by\n"
            ok, problem = lean.verify(uses + "  sorry\n", uses + "  rw [dbl_add]\n  unfold dbl\n  ring\n", library=weak)
            self.assertFalse(ok)
            self.assertIn("sorryAx", problem)  # a library proved with sorry does not pass
        self.assertTrue(lean.messages("import Mathlib\n#check 1\n"))
        self.assertIsNone(lean.messages("import Mathlib\n", timeout=0.05))


if __name__ == "__main__":
    unittest.main()
