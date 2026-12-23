"""Tests of gates.py with the real Lean."""

import unittest

from prover.lean import gates, lean
from prover.utils import LEAN_DIR

MATHLIB = LEAN_DIR / ".lake/packages/mathlib/.lake/build/lib/lean/Mathlib.olean"
DEFINITIONS = "import Mathlib\n\ndef double (n : ℕ) : ℕ := 2 * n\n\n"


def statement(text: str) -> str:
    return f"{DEFINITIONS}theorem solution {text} := by sorry\n"


class GivenStatement(unittest.TestCase):
    def test_forms(self):
        formal = "import Mathlib\n\ntheorem solution (n : ℕ) : n + 0 = n := by sorry\n"
        for end in ("", " := sorry", " := by sorry", " := by\n  sorry\n"):
            for kind in ("theorem", "lemma"):
                given = gates.given_statement(f"{kind} foo.bar' (n : ℕ) : n + 0 = n{end}")
                self.assertEqual(given, (formal, f"{kind} foo.bar' (n : ℕ) : n + 0 = n"))
        self.assertEqual(gates.given_statement(formal)[0], formal)
        helped = gates.given_statement("import Mathlib\ndef d := 1\ntheorem a : d = 1 := rfl\ntheorem b : d < 2")[0]
        self.assertTrue(helped.endswith("theorem a : d = 1 := rfl\ntheorem solution : d < 2 := by sorry\n"))
        universes = gates.given_statement("theorem foo.{u} (α : Type u) (a : α) : a = a")[0]
        self.assertIn("theorem solution.{u} (α : Type u) (a : α) : a = a := by sorry", universes)
        self.assertTrue(gates.given_statement("open Nat\n/-- A twin. -/\ntheorem a : 1 = 1"))
        for bad in ("theorem h : 1 = 1 := by rfl\nprotected theorem a : 2 = 2 := by sorry", "open Nat in\ntheorem a : 1 = 1",
                    "open Nat in\n/-- One. -/\ntheorem a : 1 = 1", "theorem a : 1 = 1\ndef b := 1", "theorem a : True := trivial\nopen Nat in theorem b : 1 = 1 := by sorry",
                    "theorem a : True := trivial\nexample : 1 = 2 := by sorry", "theorem a : 1 = 1\n  theorem b : 1 = 1", "n + 0 = n", "theorem a : 1 = 1 := by rfl", "axiom x : False\ntheorem a : 1 = 1", "theorem a : 1 = 1 := by sorry\nend X"):
            self.assertRaises(ValueError, gates.given_statement, bad)


@unittest.skipUnless(MATHLIB.exists(), "Mathlib is not built")
class GatesTest(unittest.TestCase):
    def test_evidence(self):
        example, *_ = gates.evidence(statement("(n : ℕ) : n * n < 50"))
        self.assertIn("n := ", example)
        self.assertIn("vacuous", gates.evidence(statement("(n : ℕ) (h : n < 0) : n = 5"))[1])
        example, report, proof = gates.evidence(statement("(n : ℕ) (h : n < 3) : n < 5"))
        self.assertEqual(lean.verify(statement("(n : ℕ) (h : n < 3) : n < 5"), proof)[0], True)
        self.assertEqual((example, "no contradiction" in report, "Automation alone" in report), ("", True, True))
        self.assertEqual(gates.statement_problem(statement("(n : ℕ) : double n = n + n")), "")
        self.assertTrue(gates.statement_problem(statement("(n : ℕ) : doubled n = n + n")))

    def test_false_lemma_among_true_ones(self):
        header = "theorem solution (n : ℕ) : double n = n + n := by"
        true = "theorem a (n : ℕ) : 2 * n = n + n := by sorry\n\n"
        false = "theorem b (n : ℕ) :\n    n * n < 50 := by sorry\n\n"
        proof = f"{header}\n  unfold double\n  exact a n\n"
        self.assertEqual(gates.sketch_problem(DEFINITIONS + true + proof, DEFINITIONS, header), "")
        problem = gates.sketch_problem(DEFINITIONS + true + false + proof, DEFINITIONS, header)
        self.assertIn("lemma b is false", problem)
        self.assertNotIn("lemma a", problem)

    def test_lemma_and_refutation(self):
        task = DEFINITIONS + "theorem a (n : ℕ) : double n = n + n := by sorry\n\n"
        prefix = gates.before_sorry(task)
        self.assertEqual(gates.lemma_problem(prefix + "\n  unfold double\n  omega\n", task), "")
        self.assertTrue(gates.lemma_problem(prefix + "\n  rfl\n", task))
        block = "theorem b (n : ℕ) :\n    double n < 50 := by sorry\n\n"
        claim = DEFINITIONS + "theorem solution : ¬ (∀ n : ℕ, double n < 50) := by\n"
        good = claim + "  intro h\n  have := h 25\n  simp [double] at this\n"
        self.assertEqual(gates.refutation_problem(good, DEFINITIONS, "b", block), "")
        weaker = DEFINITIONS + "theorem solution : ¬ (∀ n : ℕ, double n < 10) := by\n  intro h\n  have := h 25\n  simp [double] at this\n"
        self.assertTrue(gates.refutation_problem(weaker, DEFINITIONS, "b", block))
        self.assertTrue(gates.refutation_problem(claim + "  sorry\n", DEFINITIONS, "b", block))


if __name__ == "__main__":
    unittest.main()
