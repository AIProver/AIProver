import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from prover.tools import compute
from prover.tools.tools import Tools
from prover.utils import LEAN_DIR


class FolderTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.folder = Path(self.temporary.name)
        self.tools = Tools(self.folder)

    def tearDown(self):
        self.temporary.cleanup()

    def write(self, name: str, text: str) -> str:
        (self.folder / name).write_text(text)
        return name


class ComputeTest(FolderTest):
    def test_ff_points(self):
        # Over F_p with p = 3 mod 4 the circle has p + 1 points, of which two have x = 0; over F_4, x^2 + x + 1
        # has two roots.
        circle = self.write("circle.txt", "vars x, y\nx^2 + y^2 = 1  # the circle\nx != 0\n")
        self.assertIn("exactly 6 points of the 7^2", self.tools.ff_points(circle, q=7))
        self.assertIn("exactly 2 points of the 4^1", self.tools.ff_points(self.write("f.txt", "vars x\nx^2+x+1"), q=4))
        sampled = self.tools.ff_points(self.write("plane.txt", "vars a1..a5\na1 - a5 = 0\n"), q=101, seconds=2)
        self.assertIn("about 1.041e+08 points", sampled)
        self.assertIn("error: q is a prime", self.tools.ff_points(circle, q=12))
        self.assertIn("error: line 2", self.tools.ff_points(self.write("bad.txt", "vars x\nexp(x)\n")))

    @unittest.skipUnless(compute.cadical(LEAN_DIR), "no CaDiCaL in the Lean toolchain")
    def test_sat_solve(self):
        # The clause a or b has three models, of which the lex-leader constraint a <= b keeps two.
        formula = self.write("or.cnf", "c var 1 a\nc var 2 b\nc lex 1 2\np cnf 2 1\n1 2 0\n")
        self.assertRegex(self.tools.sat_solve(formula), r"^SATISFIABLE .*\na = (true|false)\nb = (true|false)$")
        self.assertIn("exactly 2 assignment(s)", self.tools.sat_solve(formula, all_solutions=10))
        self.assertIn("exactly 3 assignment(s)", self.tools.sat_solve(formula, all_solutions=10, lex=False))
        cases = self.tools.sat_solve(formula, split="a,b", lex=False).splitlines()
        self.assertEqual([line.split(" (")[0] for line in cases[2:]],
                         ["a = false, b = true: SATISFIABLE", "a = false, b = false: UNSATISFIABLE"])
        self.assertIn("error: sweep, split", self.tools.sat_solve(formula, split="a", certificate="c"))
        # The formula of size n is x, and also not x from n = 3 on.
        script = self.write("grow.py", "import sys\nn = int(sys.argv[-1])\nprint('p cnf 1 2')\nprint('1 0')\n"
                            "print('-1 0' if n >= 3 else '1 0')\n")
        sizes = [line.split(" (")[0] for line in self.tools.sat_solve(script, sweep="2..3").splitlines()]
        self.assertEqual(sizes, ["2: SATISFIABLE", "3: UNSATISFIABLE"])
        self.assertTrue(self.tools.sat_solve(script, "3", certificate="two").startswith("UNSATISFIABLE"))
        self.assertIn("lrat_proof two", (self.folder / "two.lean").read_text())

    @unittest.skipUnless(compute.cadical(LEAN_DIR), "no CaDiCaL in the Lean toolchain")
    def test_certificate_follows_no_link(self):
        # A script could place such a link, through which the tool, which runs outside the sandbox, would write or read.
        formula = self.write("no.cnf", "p cnf 1 2\n1 0\n-1 0\n")
        with tempfile.TemporaryDirectory() as elsewhere:
            for suffix in ("lean", "lrat"):
                outside = Path(elsewhere, suffix)
                outside.write_text("kept")
                (self.folder / f"c.{suffix}").symlink_to(outside)
                self.assertIn("error: c.", self.tools.sat_solve(formula, certificate="c"))
                self.assertEqual(outside.read_text(), "kept")
                (self.folder / f"c.{suffix}").unlink()

    @unittest.skipUnless(compute.SMSG.exists(), "./setup has not built smsg")
    def test_sat_solve_graphs(self):
        # There are 34 graphs on five vertices up to isomorphism.
        formula = self.write("any.cnf", "p cnf 10 0\nc sms --frequency 1\n")
        self.assertIn("exactly 34 graph(s)", self.tools.sat_solve(formula, graph=5, all_solutions=100))
        self.assertTrue(self.tools.sat_solve(formula, graph=5).startswith("SATISFIABLE"))
        bad = self.write("bad.cnf", "p cnf 6 0\nc sms --dimacs other.cnf\n")
        self.assertIn("error: the option --dimacs", self.tools.sat_solve(bad, graph=4))

    def test_unavailable_tools_are_not_offered(self):
        with mock.patch.object(compute, "READY", self.folder / "absent"), \
                mock.patch.object(compute, "cadical", return_value=None):
            names = [f.__name__ for f in self.tools.functions()]
        self.assertIn("ff_points", names)
        self.assertFalse({"sat_solve", "singular", "msolve", "homotopy"} & set(names))


@unittest.skipUnless(compute.READY.exists(), "./setup has not installed Julia, Singular, and msolve")
class ProgramsTest(FolderTest):
    def test_singular_and_msolve(self):
        script = self.write("a.sing", 'LIB "primdec.lib";\nring r = 0, (x, y), dp;\nprimdecGTZ(ideal(x2 - y2));\n'
                            'write(":w out.txt", "written");\n')
        self.assertIn("_[1]=x+y", self.tools.singular(script))
        self.assertEqual((self.folder / "out.txt").read_text().strip(), "written")
        outside = Path(tempfile.gettempdir(), f"escape-{os.getpid()}.txt")
        self.tools.singular(self.write("b.sing", f'write(":w {outside}", "x");\n'))
        self.assertFalse(outside.exists())
        self.assertIn("exit code 0\n[0, [1,", self.tools.msolve(self.write("a.ms", "x,y\n0\nx^2+y^2-1,\nx-y\n")))

    def test_homotopy(self):
        system = self.write("s.txt", "vars x, y\nx^2 + y^2 = 1\nx = y\ny != 0\n")
        output = self.tools.homotopy(system, certify=True, out="s.json")
        self.assertIn("Certified by interval arithmetic: 2 distinct solutions", output)
        self.assertEqual(len(json.loads((self.folder / "s.json").read_text())["solutions"]), 2)
        self.assertIn("error: fewer equations", self.tools.homotopy(self.write("t.txt", "vars x, y\nx = y\n")))
        # The variety x (y - 1) = 0 is the union of two lines; a homogeneous system would be read projectively.
        axes = self.write("axes.txt", "vars x, y\nx*y = x\n")
        self.assertIn("Dimension 1: components of degrees 1, 1.", self.tools.homotopy(axes, decompose=True))
        self.assertIn("error: decompose ignores inequations", self.tools.homotopy(system, decompose=True))


if __name__ == "__main__":
    unittest.main()
