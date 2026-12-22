"""Tests of gates.py with the real Lean."""

import unittest

import gates
from utils import LEAN_DIR

MATHLIB = LEAN_DIR / ".lake/packages/mathlib/.lake/build/lib/lean/Mathlib.olean"
DEFINITIONS = "import Mathlib\n\ndef double (n : ℕ) : ℕ := 2 * n\n\n"


def statement(text: str) -> str:
    return f"{DEFINITIONS}theorem solution {text} := by sorry\n"


@unittest.skipUnless(MATHLIB.exists(), "Mathlib is not built")
class GatesTest(unittest.TestCase):
    def test_evidence(self):
        example, _ = gates.evidence(statement("(n : ℕ) : n * n < 50"))
        self.assertIn("n := ", example)
        self.assertIn("vacuous", gates.evidence(statement("(n : ℕ) (h : n < 0) : n = 5"))[1])
        example, report = gates.evidence(statement("(n : ℕ) (h : n < 3) : n < 5"))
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
