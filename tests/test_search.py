import contextlib
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from prover.tools import search, tools

FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/2101.01234v2</id>
    <published>2021-01-05T18:00:00Z</published>
    <title>On the  sum
      of odd numbers</title>
    <summary>We prove that the sum of the first n odd numbers is n squared.</summary>
    <author><name>A. Author</name></author>
    <author><name>B. Author</name></author>
  </entry>
</feed>"""

DECLARATIONS = [
    {"name": "Nat.Prime.two_le", "module": "Mathlib.Data.Nat.Prime.Defs", "kind": "theorem",
     "type": "∀ {p : ℕ}, Nat.Prime p → 2 ≤ p", "doc": ""},
    {"name": "Nat.Prime", "module": "Mathlib.Data.Nat.Prime.Defs", "kind": "definition",
     "type": "ℕ → Prop", "doc": "A natural number is prime if it has exactly two divisors."},
    {"name": "Finset.sum_range_id_mul_two", "module": "Mathlib.Algebra.BigOperators.Intervals", "kind": "theorem",
     "type": "(∑ i ∈ Finset.range n, i) * 2 = n * (n - 1)", "doc": "Gauss sum of the first natural numbers."},
]


def reply(body: str | bytes):
    stream = io.BytesIO(body.encode() if isinstance(body, str) else body)
    stream.status = 200
    return mock.MagicMock(__enter__=lambda self: stream)


class DeclarationTest(unittest.TestCase):
    def setUp(self):
        self.project = Path(tempfile.mkdtemp())
        search.write_index(search.index_folder(self.project), DECLARATIONS)
        search.index.cache_clear()

    def tools(self, project):
        session = tools.Tools(self.project)
        session.lean_project = project
        return session

    def test_exact_names_first_and_open_index_survives_rebuild(self):
        opened = search.index(self.project)
        self.assertEqual([d["name"] for d in opened.search("Gauss sum two_le", 3)][:2],
                         ["Nat.Prime.two_le", "Finset.sum_range_id_mul_two"])  # fmt: skip
        self.assertIn("Nat.Prime : ℕ → Prop", search.search_declarations(self.project, "Nat.Prime", 1))
        search.write_index(search.index_folder(self.project), DECLARATIONS[::-1])
        self.assertEqual(opened.declaration(0)["name"], "Nat.Prime.two_le")

    def test_published_list_gives_the_same_index(self):
        folder, output = search.index_folder(self.project), io.StringIO()
        with contextlib.redirect_stdout(output):
            search.export(self.project, "v1.0.0")
        path, checksum = output.getvalue().split()
        published, built = Path(path).read_bytes(), (folder / "bm25.npz").read_bytes()
        self.assertEqual(hashlib.sha256(published).hexdigest(), checksum)
        Path(path).unlink()
        for body, by_lean in ((published, 0), (published[:-1], 1)):  # a list that differs from its checksum is not used
            (folder / "bm25.npz").unlink()
            with mock.patch.dict(search.CHECKSUMS, {"v1.0.0": checksum}), \
                    mock.patch("urllib.request.urlopen", return_value=reply(body)), \
                    mock.patch.object(search, "build_index") as build, contextlib.redirect_stderr(io.StringIO()):  # fmt: skip
                search.install_index(self.project, "v1.0.0")
            self.assertEqual(build.call_count, by_lean)
            self.assertFalse(Path(path).exists())
            if not by_lean:
                self.assertEqual((folder / "bm25.npz").read_bytes(), built)

    def test_results_stay_below_the_cut(self):
        long = [{"name": f"Long.n{i}", "module": "M", "kind": "theorem", "type": "x " * 600, "doc": "y " * 300}
                for i in range(60)]  # fmt: skip
        search.write_index(search.index_folder(self.project), long)
        search.index.cache_clear()
        text = search.search_declarations(self.project, "Long.n0 x", 50)
        self.assertTrue(text.startswith("Long.n0 :"))
        self.assertLess(len(text), tools.CHARS)  # 20 results stay whole below the cut of tool results

    def test_informal_descriptions(self):
        corpus = [{"name": ["Finset", "sum_range_id_mul_two"], "informal_name": "Gauss summation formula",
                   "informal_description": "Twice the sum of the naturals below n is n times n minus one."},
                  {"name": ["Nat", "Prime", "two_le"], "informal_name": "Primes are at least two",
                   "informal_description": "Every prime number p satisfies 2 ≤ p."},
                  {"name": ["Unrelated"], "informal_name": "", "informal_description": ""}]  # fmt: skip
        body = "".join(json.dumps(entry) + "\n" for entry in corpus)
        with mock.patch.object(search, "CORPUS_CACHE", self.project / "absent"), \
                mock.patch.object(search, "CORPUS", self.project / "corpus.jsonl"), \
                mock.patch("urllib.request.urlopen", return_value=reply(body)) as urlopen:  # fmt: skip
            search.build_index(self.project, extract=False)
            search.build_index(self.project, extract=False)  # the corpus is downloaded once, and replaced, not added
        self.assertEqual(urlopen.call_count, 1)
        search.index.cache_clear()
        found = search.index(self.project).search("Gauss summation formula naturals", 3)
        self.assertEqual(found[0]["informal"], "Gauss summation formula: " + corpus[0]["informal_description"])
        self.assertEqual(len((search.index_folder(self.project) / "documents.jsonl").read_text().splitlines()), 3)
        self.assertIn("\n  Primes are at least two: Every", search.search_declarations(self.project, "two_le", 1))

    def test_library_and_tool(self):
        library = Path(tempfile.mkdtemp())
        (library / "Library.lean").write_text(
            "import Mathlib\n\nnamespace Odd\n\n/-- The sum of the first n odd numbers is n squared. -/\n"
            "theorem sum_odd (n : ℕ) : ∑ i ∈ Finset.range n, (2 * i + 1) = n ^ 2 := by\n  sorry\n\nend Odd\n")
        text = search.search_declarations(self.project, "sum odd numbers squared", 5, library)
        self.assertTrue(text.startswith("From the library:\n\nOdd.sum_odd : theorem sum_odd (n : ℕ)"), text)
        self.assertIn("(theorem in Library.lean, line 6)\n  The sum of the first n odd numbers", text)
        self.assertIn("From Lean and Mathlib:\n\nFinset.sum_range_id_mul_two", text)
        names = lambda session: [f.__name__ for f in session.functions()]
        self.assertIn("Nat.Prime.two_le", self.tools(self.project).search_mathlib("two_le"))
        session = self.tools(Path(tempfile.mkdtemp()))
        self.assertNotIn("search_mathlib", names(session))
        session.library = library
        self.assertIn("search_mathlib", names(session))
        self.assertNotIn("From Lean and Mathlib", session.search_mathlib("odd"))


class PaperTest(unittest.TestCase):
    def setUp(self):
        for patcher in [mock.patch.object(search, "PAPERS", Path(tempfile.mkdtemp())),
                        mock.patch.object(search.time, "sleep")]:
            self.sleep = patcher.start()
            self.addCleanup(patcher.stop)

    def test_search_with_cutoff_and_rate_limit(self):
        with mock.patch("urllib.request.urlopen", return_value=reply(FEED)) as urlopen:
            text = search.search_papers("odd sum", 5)
        request = urlopen.call_args[0][0]
        self.assertEqual(request.get_header("User-agent"), "AIProver-v2")
        self.assertIn("all%3Aodd+AND+all%3Asum", request.full_url)
        self.assertTrue(text.startswith(search.HEADER))
        self.assertIn("[2101.01234v2] On the sum of odd numbers (2021-01-05)\nA. Author, B. Author", text)
        later = FEED.replace("</feed>", FEED.split("<feed xmlns=\"http://www.w3.org/2005/Atom\">")[1]
                             .replace("2101.01234", "2301.00001").replace("2021-01-05", "2023-01-02"))
        with mock.patch.dict(os.environ, {"AIPROVER_PAPERS_BEFORE": "2022-01-01"}):
            with mock.patch("urllib.request.urlopen", return_value=reply(later)) as urlopen:
                text = search.search_papers("odd sum", 5)
            self.assertIn("submittedDate%3A%5B190001010000+TO+202201010000%5D", urlopen.call_args[0][0].full_url)
            self.assertIn("2101.01234", text)
            self.assertNotIn("2301.00001", text)
            with mock.patch("urllib.request.urlopen", return_value=reply(later.replace("2101.01234", "2301.00002")
                                                                         .replace("2021-01-05", "2023-01-02"))):
                self.assertIn("not available before 2022-01-01", search.read_paper("2301.00002", 1))
        self.assertEqual(self.sleep.call_args_list[0][0][0], 0)
        self.assertGreater(self.sleep.call_args_list[1][0][0], search.INTERVAL - 1)

    def test_read_html_cache_and_abstract(self):
        html = "<nav>menu</nav><article><h1>Title</h1><p>Text <math alttext='x^2'><mi>x</mi></math> end.</p>" \
               + "<p>" + "word " * 2000 + "</p></article>"
        with mock.patch("urllib.request.urlopen", return_value=reply(html)) as urlopen:
            first = search.read_paper("2101.01234", 1)
            second = search.read_paper("2101.01234", 2)
        self.assertEqual(urlopen.call_count, 1)
        self.assertIn("Text $x^2$ end.", first)
        self.assertNotIn("menu", first)
        self.assertIn("page 1 of 1", second)
        with mock.patch("urllib.request.urlopen", side_effect=[OSError("404"), reply(FEED)]):
            text = search.read_paper("math/0601001v1", 1)
        self.assertIn("no HTML text", text)
        self.assertIn("sum of the first n odd numbers", text)
        for good in ["2101.01234v3", "0704.0001", "math.AG/0601001v2"]:
            self.assertTrue(search.ARXIV_ID.fullmatch(good), good)
        with mock.patch("urllib.request.urlopen") as urlopen:
            for bad in ["../etc/passwd", "2101.01234?x=1", "abc", "2101.1"]:
                self.assertTrue(search.read_paper(bad, 1).startswith("error"), bad)
        urlopen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
