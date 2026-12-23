import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from prover import utils
from prover.lean import lean, library

MATHLIB = utils.LEAN_DIR / ".lake/packages/mathlib/.lake/build/lib/lean/Mathlib.olean"
BASE = "import Mathlib\n\ndef dbl (n : ℕ) : ℕ := 2 * n\n\n@[simp] theorem dbl_add (a b : ℕ) : dbl (a + b) = dbl a + dbl b := by\n  unfold dbl\n  ring\n"
SOLUTION = ("import Mathlib\nimport Library\n\nlemma helper (a : ℕ) : dbl a = a + a := by\n  unfold dbl\n  omega\n\n"
            "theorem solution (a : ℕ) : dbl (a + a) = 4 * a := by\n  rw [dbl_add, helper]\n  omega\n")


class TemporaryLibraries(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original, utils.LIBRARIES = utils.LIBRARIES, Path(self.temp.name)

    def tearDown(self):
        utils.LIBRARIES = self.original
        self.temp.cleanup()


class NoLeanTest(TemporaryLibraries):

    def test_names_and_refusals(self):
        self.assertEqual(library.names(), [])
        for name in ("", "a b", "a/b", "x" * 65, "ä"):
            with self.assertRaises(ValueError, msg=name):
                library.add(name, BASE)
        for text in (BASE + "axiom bad : False\n", BASE + "theorem t : 1 = 1 := by sorry\n", "def x := 1\n"):
            with self.assertRaises(ValueError, msg=text):
                library.build(text)
        with self.assertRaises(ValueError):
            library.snapshot("none")
        self.assertEqual(library.names(), [])

    def test_releases_and_concurrent_builds(self):
        def check(text, olean, release):  # slow enough that two builds overlap
            time.sleep(0.2)
            Path(olean).write_text(release)
            return True, ""

        with mock.patch.object(lean, "check", side_effect=check) as checked:
            folders = []
            threads = [threading.Thread(target=lambda: folders.append(library.build(BASE))) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(len(set(folders)), 1)
            self.assertEqual(sorted(p.name for p in (utils.LIBRARIES / ".build").iterdir()), [folders[0].name])
            self.assertNotEqual(library.build(BASE, "v4.28.0"), folders[0])  # a build per Lean release
            library.add("old", BASE)
            library.add("new", BASE, "v4.28.0")
            self.assertEqual((library.release_of("old"), library.release_of("new")), (lean.PINNED, "v4.28.0"))
            library.extend("new", "1", "t", "import Mathlib\nimport Library\n\ntheorem t : True := trivial\n")
        self.assertEqual(checked.call_args.kwargs["release"], "v4.28.0")  # the library keeps compiling on its release

    def test_imports_below_a_comment(self):
        noted = "/-\nCopyright. import Nothing\n-/\n-- A note.\nimport Mathlib -- all of it\nimport Library\n\n/-- One. -/\ndef a := 1\n"
        self.assertEqual(library.combine(["import Mathlib\n\ndef b := 2\n", noted]),
                         "import Mathlib\n\ndef b := 2\n\n/-\nCopyright. import Nothing\n-/\n-- A note.\n\n/-- One. -/\ndef a := 1\n")

    def test_note_and_flatten(self):
        folder = Path(self.temp.name, "build")
        folder.mkdir()
        text = BASE + "private def hidden := 1\nstructure P where\n  x : ℕ\ninstance : Inhabited P := ⟨⟨0⟩⟩\n"
        (folder / "Library.lean").write_text(text)
        note = library.note(folder)
        self.assertTrue(note.startswith("\n") and note.endswith("\n"))
        for line in ("3: def dbl", "5: theorem dbl_add", "8: def hidden", "9: structure P", "11: instance"):
            self.assertIn(f"\n{line}\n" if line != "11: instance" else line, note)
        self.assertIn("import Library", note)
        self.assertIn(str(folder / "Library.lean"), note)
        flat = library.flatten(folder, SOLUTION)
        self.assertNotIn("import Library", flat)
        self.assertEqual(flat.count("import Mathlib"), 1)
        self.assertLess(flat.index("def dbl"), flat.index("theorem solution"))
        cut = "import Mathlib\n" + "".join(f"def d{i} := {i}\n" for i in range(450))
        (folder / "Library.lean").write_text(cut)
        self.assertIn("first 400 of 450", library.note(folder))
        self.assertNotIn("d449", library.note(folder))


@unittest.skipUnless(MATHLIB.exists(), "Mathlib is not built")
class LibraryTest(TemporaryLibraries):
    def test_add_build_snapshot_extend(self):
        library.add("alg", BASE)
        self.assertEqual(library.names(), ["alg"])
        with self.assertRaises(ValueError):
            library.add("alg", BASE)
        with self.assertRaises(ValueError):
            library.add("bad", "import Mathlib\n\ntheorem t : 1 = 2 := by\n  rfl\n")
        self.assertEqual(library.names(), ["alg"])
        folder = library.snapshot("alg")
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["Library.lean", "Library.olean"])
        self.assertEqual(library.build(BASE), folder)  # compiled once
        self.assertEqual(len(list((utils.LIBRARIES / ".build").iterdir())), 1)
        statement = "import Mathlib\nimport Library\n\ntheorem solution (a : ℕ) : dbl (a + a) = 4 * a := by sorry\n"
        ok, problem = lean.verify(statement, SOLUTION, library=folder)
        self.assertTrue(ok, problem)
        library.extend("alg", "run-7", "A title /- with a comment */\nsecond line", SOLUTION)
        extended = (utils.LIBRARIES / "alg.lean").read_text()
        self.assertIn("-- run run-7: A title  with a comment */", extended)
        self.assertIn("namespace Run_run_7", extended)
        self.assertNotIn("import Library", extended)
        library.extend("alg", "run-7", "t", SOLUTION)  # already present
        self.assertEqual((utils.LIBRARIES / "alg.lean").read_text(), extended)
        self.assertEqual(len(list((utils.LIBRARIES / ".build").iterdir())), 2)
        self.assertEqual(library.snapshot("alg"), library.build(extended))  # the older build stays unchanged
        self.assertIn("theorem Run_run_7.solution", library.note(library.snapshot("alg")))
        folder_old = library.build(BASE)
        self.assertNotIn("Run_", (folder_old / "Library.lean").read_text())
        with self.assertRaises(ValueError):  # a name that clashes
            library.extend("alg", "run-8", "t", "import Mathlib\n\ntheorem _root_.dbl_add : True := trivial\n")
        self.assertEqual((utils.LIBRARIES / "alg.lean").read_text(), extended)


if __name__ == "__main__":
    unittest.main()
