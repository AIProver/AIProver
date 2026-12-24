"""Tests of the script install, which follows the releases of a repository, here a small one without a setup."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

INSTALL = Path(__file__).parent.parent / "install"


class InstallTest(unittest.TestCase):
    def test_follows_the_latest_release(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        env = {key: value for key, value in os.environ.items() if not key.startswith(("GIT_", "AIPROVER_", "XDG_"))}
        env |= {"HOME": str(root), "AIPROVER_REPO": (root / "origin").as_uri(), "AIPROVER_DIR": str(root / "app"),
                "AIPROVER_SKIP_SETUP": "1"}  # fmt: skip

        def git(*command):
            identity = ["-c", "user.name=test", "-c", "user.email=test@example.org", "-c", "commit.gpgsign=false"]
            subprocess.run(["git", *identity, *command], cwd=root / "origin", env=env, check=True, capture_output=True)

        def publish(content, *tags):
            (root / "origin" / "content").write_text(content)
            git("add", "content")
            git("commit", "-m", content)
            for tag in tags:
                git("tag", tag)

        def installed(**options):
            subprocess.run(["sh"], input=INSTALL.read_bytes(), cwd=root, env=env | options, check=True, capture_output=True)
            return (root / "app" / "content").read_text()

        (root / "origin").mkdir()
        git("init", "-b", "main")
        publish("first")
        self.assertEqual(installed(), "first")  # without a release, the main branch
        publish("ninth", "v2.9.0")
        publish("tenth", "v2.10.0")
        publish("later", "v2.11.0-rc1", "vnext")
        self.assertEqual(installed(), "tenth")
        self.assertEqual(installed(AIPROVER_VERSION="main"), "later")
        self.assertEqual(installed(AIPROVER_VERSION="v2.9.0"), "ninth")
        self.assertEqual(installed(), "tenth")
        (root / "origin").rename(root / "moved")  # an installation follows the repository to a new address
        self.assertEqual(installed(AIPROVER_REPO=(root / "moved").as_uri(), AIPROVER_VERSION="main"), "later")

    def test_fetches_the_list_of_packages_before_git(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root, bin = Path(temporary.name), Path(temporary.name, "bin")
        bin.mkdir()
        for tool in ("sh", "dirname", "id"):
            (bin / tool).symlink_to(shutil.which(tool))
        for name, script in (("uname", "echo Linux"), ("sudo", '"$@"'), ("apt-get", f'echo "$1" >>{root}/calls')):
            (bin / name).write_text(f"#!/bin/sh\n{script}\n")
            (bin / name).chmod(0o755)
        subprocess.run([bin / "sh"], input=INSTALL.read_bytes(), cwd=root, env={"HOME": str(root), "PATH": str(bin)}, capture_output=True)
        self.assertEqual((root / "calls").read_text().split(), ["update", "install"])


if __name__ == "__main__":
    unittest.main()
