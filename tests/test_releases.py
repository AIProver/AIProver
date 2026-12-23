"""Tests of the installation of Lean releases, with the network, the processes, the disk, and Lean replaced."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from prover.lean import lean
from prover.server import releases

MATHLIB_TAGS = "a\trefs/tags/v4.28.0\nb\trefs/tags/v4.29.0-rc1\nc\trefs/tags/v4.9.0\nd\trefs/tags/v4.30.0^{}\n"
LEAN_TAGS = "a\trefs/tags/v4.28.0\nc\trefs/tags/v4.9.0\ne\trefs/tags/v4.31.0\n"
DISK = mock.Mock(free=100 * 2**30)


class ReleasesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "releases"
        self.root.mkdir()
        for target, value in (("RELEASES", self.root), ("INSTALL_LOCK", self.root / ".lock")):
            self.patch(f"prover.server.releases.{target}", value)
        self.patch("prover.server.releases.lean.installed", side_effect=lambda: [lean.PINNED, *self.ready])
        self.patch("prover.server.releases.search.indexed", return_value=True)
        self.disk = self.patch("prover.server.releases.shutil.disk_usage", return_value=DISK)
        self.popen = self.patch("prover.server.releases.subprocess.Popen", return_value=mock.Mock(pid=4321))
        self.download = self.patch("prover.server.releases.embed.download", return_value=False)
        self.ready = []

    def patch(self, target, *args, **options):
        patcher = mock.patch(target, *args, **options)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def record(self, release, **state):
        (self.root / release).mkdir(exist_ok=True)
        (self.root / release / "install.json").write_text(json.dumps({"error": "", "pid": 99} | state))

    def test_offered_releases_are_stable_tags_of_both_repositories_and_cached(self):
        releases._offered.clear()
        self.addCleanup(releases._offered.clear)
        with mock.patch("prover.server.releases.subprocess.run", side_effect=subprocess.TimeoutExpired("git", 15)):
            self.assertEqual(releases.offered()["releases"], [])
            self.assertIn("unavailable", releases.offered()["error"])
        replies = [mock.Mock(stdout=MATHLIB_TAGS), mock.Mock(stdout=LEAN_TAGS)]
        with mock.patch("prover.server.releases.subprocess.run", side_effect=replies) as run:
            self.assertEqual(releases.offered(), {"releases": ["v4.28.0", "v4.9.0"], "error": ""})
            self.assertEqual(releases.offered()["releases"], ["v4.28.0", "v4.9.0"])
        self.assertEqual(run.call_count, 2)

    def test_status_of_live_finished_and_interrupted_installations(self):
        self.record("v4.27.0", phase="download")
        self.record("v4.26.0", phase="failed", error="no cache")
        (self.root / "v4.25.0").mkdir()
        (self.root / "v4.25.0" / "ready").touch()  # installed without a status
        (self.root / "v4.27.0" / "install.log").write_text("Decompressing 10 files\n")
        with mock.patch("prover.server.releases._alive", return_value=True):
            self.assertIn("Decompressing", releases.status("v4.27.0")["log"])
            self.assertEqual(releases.installing(), "v4.27.0")
            self.assertEqual([s["release"] for s in releases.overview()["installations"]], ["v4.26.0", "v4.27.0"])
        self.assertEqual(releases.status("v4.27.0")["error"], "the installation was interrupted")
        self.assertEqual(releases.status("v4.26.0")["error"], "no cache")
        self.assertEqual(releases.status("v4.25.0")["phase"], "done")
        self.assertIsNone(releases.installing())
        self.assertFalse(releases._alive(os.getpid()))
        with mock.patch("prover.server.releases.psutil.Process") as process:
            process.return_value.status.return_value = "running"
            process.return_value.cmdline.return_value = ["python", "prover/server/releases.py", "v4.28.0"]  # from ./setup
            self.assertTrue(releases._alive(1))

    def test_start_and_its_refusals(self):
        self.ready = ["v4.28.0"]
        for name in ("4.29.0", "v4.29.0-rc1", "../v4.29.0", lean.PINNED, "v4.28.0"):
            self.assertRaisesRegex(ValueError, "not installed yet", releases.start, name)
        self.disk.return_value = mock.Mock(free=2**30)
        self.assertRaisesRegex(ValueError, "free disk space", releases.start, "v4.29.0")
        self.popen.assert_not_called()
        self.disk.return_value = DISK
        releases.start("v4.29.0")
        args, options = self.popen.call_args
        self.assertEqual(args[0][1:], [releases.INSTALLER, "v4.29.0"])
        self.assertTrue(options["start_new_session"])
        saved = json.loads((self.root / "v4.29.0" / "install.json").read_text())
        self.assertEqual((saved["phase"], saved["pid"]), ("project", 4321))
        with mock.patch("prover.server.releases._alive", return_value=True):
            self.assertRaisesRegex(ValueError, "one installation", releases.start, "v4.30.0")

    def test_remove_and_its_refusals(self):
        self.record("v4.27.0", phase="index")
        (self.root / "v4.26.0").mkdir()
        self.assertRaisesRegex(ValueError, "pinned", releases.remove, lean.PINNED, set(), set())
        self.assertRaisesRegex(ValueError, "no release", releases.remove, "../v4.26.0", set(), set())
        self.assertRaisesRegex(ValueError, "no release", releases.remove, "v4.20.0", set(), set())
        self.assertRaisesRegex(ValueError, "running run", releases.remove, "v4.26.0", {"v4.26.0"}, set())
        self.assertRaisesRegex(ValueError, "library", releases.remove, "v4.26.0", set(), {"v4.26.0"})
        with mock.patch("prover.server.releases._alive", return_value=True):
            self.assertRaisesRegex(ValueError, "being installed", releases.remove, "v4.27.0", set(), set())
        releases.remove("v4.26.0", {lean.PINNED}, {lean.PINNED})
        releases.remove("v4.27.0", set(), set())  # its installer is gone
        self.assertEqual(list(self.root.glob("v*")), [])

    def test_installer_records_its_phases_and_its_failure(self):
        seen = []
        recorded = lambda: json.loads((self.root / "v4.29.0" / "install.json").read_text())["phase"]

        def install(release, phase):
            (self.root / release).mkdir(exist_ok=True)
            for name in ("project", "download", "check"):
                phase(name)
                seen.append(json.loads((self.root / release / "install.json").read_text())["phase"])

        def offline(project, release):  # the release keeps its keyword index alone
            self.assertEqual(recorded(), "embeddings")
            raise OSError("offline")

        self.download.side_effect = offline
        with mock.patch("prover.server.releases.lean.install", side_effect=install), \
                mock.patch("prover.server.releases.search.install_index") as build:  # fmt: skip
            releases.install("v4.29.0")
        self.assertEqual(seen, ["project", "download", "check"])
        build.assert_called_once_with(lean.lean_dir("v4.29.0"), "v4.29.0")
        self.download.assert_called_once_with(lean.lean_dir("v4.29.0"), "v4.29.0")
        self.assertEqual(recorded(), "done")
        self.assertTrue((self.root / "v4.29.0" / "ready").exists())
        (self.root / "v4.29.0" / "ready").unlink()
        with mock.patch("prover.server.releases.lean.install"), \
                mock.patch("prover.server.releases.search.install_index", side_effect=RuntimeError("extraction failed")):
            self.assertRaises(RuntimeError, releases.install, "v4.29.0")
        self.assertEqual(releases.status("v4.29.0")["error"], "extraction failed")
        self.assertFalse((self.root / "v4.29.0" / "ready").exists())
        with releases.locked(releases.INSTALL_LOCK), mock.patch("prover.server.releases.lean.install") as install:
            self.assertRaises(TimeoutError, releases.install, "v4.29.0")
        install.assert_not_called()


if __name__ == "__main__":
    unittest.main()
