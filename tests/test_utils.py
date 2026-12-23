"""Tests of the processes in utils.py and of the memory limits in sandbox.py: nothing may outlive its owner."""

import contextlib
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import psutil

from prover import sandbox, utils
from prover.server import lifecycle

# A program that starts another one in a group of its own, writes its id to a file, and waits.
NESTED = ("import subprocess, sys, time\n"
          "child = subprocess.Popen(['sleep', '60'], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
          "open(sys.argv[1], 'w').write(str(child.pid))\n"
          "time.sleep(float(sys.argv[2]))")  # fmt: skip


def gone(pid: int, seconds: float = 5) -> bool:
    deadline = time.monotonic() + seconds
    with contextlib.suppress(psutil.NoSuchProcess):
        while psutil.Process(pid).status() != psutil.STATUS_ZOMBIE:
            if time.monotonic() > deadline:
                return False
            time.sleep(0.05)
    return True


class Processes(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.file = self.folder / "pid"

    def written(self) -> int:
        deadline = time.monotonic() + 10
        while not (self.file.exists() and self.file.read_text()) and time.monotonic() < deadline:
            time.sleep(0.05)
        return int(self.file.read_text())

    def test_timeout_watch_and_end_leave_no_program(self):
        command = [sys.executable, "-c", NESTED, str(self.file), "60"]
        for options, reason in (({"timeout": 1.5}, "it took more than"), ({"timeout": 60, "watch": lambda _: "enough" if self.file.exists() else ""}, "enough")):
            self.file.unlink(missing_ok=True)
            code, _, stopped = utils.run_group(command, **options)
            self.assertEqual(code, -1)
            self.assertIn(reason, stopped)
            self.assertTrue(gone(self.written()))
        self.file.unlink()
        self.assertEqual(utils.run_group(["sh", "-c", f"sleep 60 >/dev/null 2>&1 & echo $! > {self.file}; echo out; echo err >&2"], 10),
                         (0, "out\nerr\n", ""))  # fmt: skip
        self.assertTrue(gone(self.written()))  # a program left in the group does not outlive a finished one
        with patch.object(sandbox, "available_gb", return_value=0):
            code, output = sandbox.run(["/bin/sleep", "30"], self.folder)
            self.assertEqual((code, "the machine runs out of memory" in output), (-1, True))
            with self.assertRaisesRegex(TimeoutError, "of memory became available"):
                sandbox.wait_for_memory(1, 0)

    def test_request_to_end_and_lost_parent(self):
        """The programs of a process end when it is asked to end, and, if it serves its parent, when that is gone."""
        serve = ("import sys\nfrom prover import utils\nutils.end_children_on_exit(serve_parent=bool(int(sys.argv[3])))\n"
                 "utils.run_group([sys.executable, '-c', sys.argv[4], sys.argv[1], sys.argv[2]], 60)")  # fmt: skip
        environment = os.environ | {"PYTHONPATH": str(utils.ROOT)}
        for parent_dies in (False, True):
            self.file.unlink(missing_ok=True)
            command = [sys.executable, "-c", serve, str(self.file), "60", str(int(parent_dies)), NESTED]
            if parent_dies:
                command = ["sh", "-c", '"$@" & wait', "sh", *command]
            process = subprocess.Popen(command, env=environment)
            child = self.written()
            process.send_signal(signal.SIGKILL if parent_dies else signal.SIGTERM)
            process.wait(10)
            self.assertTrue(gone(child))

    def test_finished_run_is_no_zombie_and_leftover_session_is_ended(self):
        run = self.folder / "run"  # the folder of the runs is that of this test, whose sweep then ends no other program
        run.mkdir()
        finished = self.folder / "finished.py"
        finished.write_text("")
        before = set(psutil.Process().children())
        with patch.object(lifecycle, "RUN_PY", str(finished)):
            lifecycle.launch(run)
        deadline = time.monotonic() + 20
        while (left := set(psutil.Process().children()) - before) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(left, set())
        session = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", str(lifecycle.TOOLS)], cwd=run)
        self.addCleanup(session.kill)
        with patch.object(utils, "RUNS", self.folder), patch.object(lifecycle, "live_runs", return_value={str(run): None}):
            lifecycle.end_leftovers()
            self.assertIsNone(session.poll())
            lifecycle.live_runs.return_value = {}
            lifecycle.end_leftovers()
        self.assertIsNotNone(session.wait(5))


class LockTest(unittest.TestCase):
    def test_holders_take_free_slots_and_one_more_waits(self):
        with tempfile.TemporaryDirectory() as folder:
            slots = [f"{folder}/{k}.lock" for k in range(2)]
            with utils.locked(slots), utils.locked(slots):
                with self.assertRaises(TimeoutError), utils.locked(slots, 0.3):
                    pass
            with utils.locked(slots, 0.3), self.assertRaises(TimeoutError), utils.locked(f"{folder}/0.lock", 0.3):
                pass  # a holder takes the first free slot


if __name__ == "__main__":
    unittest.main()
