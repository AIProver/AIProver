"""Tests of the embedding search, with the network and the service replaced."""

import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import zlib
from pathlib import Path
from unittest import mock

import numpy as np

from prover.lean import lean
from prover.tools import embed, search
from tests.test_search import DECLARATIONS


def reply(data: bytes, status: int = 200):
    stream = io.BytesIO(data)
    stream.status = status
    return mock.MagicMock(__enter__=lambda self: stream)


class DownloadTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_fetch_resumes_restarts_and_accepts_a_whole_part(self):
        refused = urllib.error.HTTPError("u", 416, "Range Not Satisfiable", {}, None)
        for name, answer, expected in (("resumed", reply(b"def", 206), b"abcdef"),
                                       ("restarted", reply(b"new", 200), b"new"), ("whole", refused, b"abc")):
            path = self.root / name
            Path(f"{path}.part").write_bytes(b"abc")
            with mock.patch("prover.tools.embed.urllib.request.urlopen", side_effect=[answer]) as urlopen:
                embed.fetch("https://host/file", path)
                embed.fetch("https://host/file", path)  # present: no request
            self.assertEqual(path.read_bytes(), expected)
            self.assertEqual(urlopen.call_args.args[0].get_header("Range"), "bytes=3-")

    def test_download_at_the_pinned_revision_keeps_checksums_of_names(self):
        documents = "".join(json.dumps({"formal_name": d["name"], "text": "t"}) + "\n" for d in DECLARATIONS)
        urls = []

        def fetch(url, path):
            urls.append(url)
            path.write_text(documents if path.name == "documents.jsonl" else "x")

        with mock.patch("prover.tools.embed.MODEL", self.root / "model"), mock.patch("prover.tools.embed.fetch", side_effect=fetch):
            self.assertFalse(embed.download(self.root / "project", "v4.28.0"))
            self.assertEqual(urls, [])
            self.assertTrue(embed.download(self.root / "project", "v4.35.0"))
        commit = embed.REVISIONS["v4.35.0"]
        self.assertTrue(all(f"/resolve/{commit}/" in url for url in urls))
        self.assertIn(f"{embed.DATASET}/{commit}/embeddings.npy", urls)
        folder = embed.folder(self.root / "project")
        self.assertEqual(np.load(folder / "names.npy").tolist(), [zlib.crc32(d["name"].encode()) for d in DECLARATIONS])
        self.assertFalse((folder / "documents.jsonl").exists())
        self.assertTrue(embed.embedded(self.root / "project"))


class FusionTest(unittest.TestCase):
    def setUp(self):
        self.project = Path(tempfile.mkdtemp())
        search.write_index(search.index_folder(self.project), DECLARATIONS)
        search.index.cache_clear()

    def names(self, query, ranked=()):
        codes = [zlib.crc32(DECLARATIONS[i]["name"].encode()) for i in ranked]
        return [d["name"] for d in search.index(self.project).search(query, 3, codes)]

    def test_fusion_by_reciprocal_ranks_after_the_exact_names(self):
        self.assertEqual(self.names("prime divisors"), ["Nat.Prime", "Nat.Prime.two_le"])
        # A declaration that only the ranking by meaning finds joins the results; one found by both ranks first.
        self.assertEqual(self.names("prime divisors", [2, 1]),
                         ["Nat.Prime", "Finset.sum_range_id_mul_two", "Nat.Prime.two_le"])  # fmt: skip
        self.assertEqual(self.names("two_le prime", [2]),
                         ["Nat.Prime.two_le", "Finset.sum_range_id_mul_two", "Nat.Prime"])  # fmt: skip

    def test_search_with_vectors_and_fallback_to_keywords(self):
        keywords = search.search_declarations(self.project, "Gauss", 1)
        with mock.patch("prover.tools.embed.query_vector") as query_vector:  # the project has no embedding index
            self.assertEqual(search.search_declarations(self.project, "Gauss", 1), keywords)
        query_vector.assert_not_called()
        folder = embed.folder(self.project)
        folder.mkdir(parents=True)
        np.save(folder / "embeddings.npy", np.eye(3, dtype=np.float16))
        np.save(folder / "names.npy", np.array([zlib.crc32(d["name"].encode()) for d in DECLARATIONS], np.uint32))
        with mock.patch("prover.tools.embed.query_vector", return_value=None):
            self.assertEqual(search.search_declarations(self.project, "Gauss", 1), keywords)
        with mock.patch("prover.tools.embed.query_vector", return_value=np.array([0, 0.6, 0.8], np.float32)):
            codes = embed.nearest(self.project, "sum", 3).tolist()
            self.assertEqual(codes, [zlib.crc32(DECLARATIONS[i]["name"].encode()) for i in (2, 1, 0)])
            self.assertIn("Finset.sum_range_id_mul_two", search.search_declarations(self.project, "prime", 3))


def stop_service():
    with contextlib.suppress(OSError):  # it did not start or has ended
        os.kill(int((embed.SHARED / "embed.pid").read_text()), signal.SIGTERM)


class ServiceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        shared = Path(tmp.name)
        (shared / "model").mkdir()
        for target, value in (("SHARED", shared), ("MODEL", shared / "model"), ("SOCKET", shared / "embed.sock")):
            patcher = mock.patch(f"prover.tools.embed.{target}", value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.model = shared / "model" / "model.safetensors"

    def test_first_query_starts_one_service_once_a_model_exists(self):
        with mock.patch("prover.tools.embed.subprocess.run") as run:
            self.assertIsNone(embed.query_vector("sum"))
        run.assert_not_called()
        self.model.touch()
        with mock.patch("prover.tools.embed.ask", side_effect=[None, None, None, np.ones(2)]), \
                mock.patch("prover.tools.embed.alive", return_value=True), \
                mock.patch("prover.tools.embed.subprocess.run") as run, mock.patch("prover.tools.embed.time.sleep"):  # fmt: skip
            self.assertEqual(embed.query_vector("sum").tolist(), [1, 1])
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][-1], "--serve")

    def test_a_service_slow_to_start_counts_as_alive(self):
        (embed.SHARED / "embed.pid").write_text(str(2**31 - 1))  # of an earlier service
        self.addCleanup(stop_service)
        slow = ("import os, sys, time; from pathlib import Path; from prover.tools import embed; fork = os.fork\n"
                "embed.SHARED, os.fork = Path(sys.argv[1]), lambda: fork() or time.sleep(60)\nembed.serve()")  # fmt: skip
        subprocess.run([sys.executable, "-c", slow, str(embed.SHARED)], check=True, timeout=60,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # fmt: skip
        self.assertTrue(embed.alive())

    def test_a_service_that_dies_gives_none(self):
        self.model.touch()
        with mock.patch("prover.tools.embed.ask", return_value=None), mock.patch("prover.tools.embed.alive", return_value=False), \
                mock.patch("prover.tools.embed.subprocess.run"), mock.patch("prover.tools.embed.time.sleep"):
            self.assertIsNone(embed.query_vector("sum"))


@unittest.skipUnless(embed.embedded(lean.lean_dir()) and (embed.MODEL / "model.safetensors").exists(),
                     "the embedding index of the pinned release is not downloaded")  # fmt: skip
class RealQueryTest(unittest.TestCase):
    def test_a_query_through_the_service(self):
        if not embed.alive():  # the service that the test starts ends with it
            self.addCleanup(stop_service)
        query = "fundamental theorem of algebra"
        with mock.patch("prover.tools.embed.START_SECONDS", 600):  # the disk is busy right after an installation
            self.assertEqual(embed.query_vector(query).shape, (1024,))
        found = search.search_declarations(lean.lean_dir(), query, 5)
        self.assertIn("Complex.isAlgClosed", found)


if __name__ == "__main__":
    unittest.main()
