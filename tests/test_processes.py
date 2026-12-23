"""Tests of the snapshot of the app's processes and of the route that kills one, with small sleep processes."""

import os
import subprocess
import time
import unittest

import psutil
from fastapi.testclient import TestClient

from prover.server import app, lifecycle, processes

TREE = ["sh", "-c", "sleep 60 & sleep 60; wait"]


class ProcessesTest(unittest.TestCase):
    def setUp(self):
        self.tree = subprocess.Popen(TREE)
        self.addCleanup(self.tree.wait)
        self.addCleanup(lifecycle.kill_tree, self.tree.pid)
        deadline = time.monotonic() + 5
        while len(psutil.Process(self.tree.pid).children()) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)  # until the shell has started both sleeps
        self.client = TestClient(app.app, base_url="http://127.0.0.1")  # without `with`, so no sweep starts

    def rows(self):
        group = processes.snapshot()["groups"][0]
        self.assertEqual((group["kind"], group["processes"][0]["pid"]), ("server", os.getpid()))
        return {row["pid"]: row for row in group["processes"]}

    def test_snapshot_finds_the_tree_with_labels_and_private_memory(self):
        rows = self.rows()
        shell = rows[self.tree.pid]
        sleeps = [rows[child.pid] for child in psutil.Process(self.tree.pid).children()]
        self.assertIn(shell["label"], ("sh", "bash"))  # macOS runs bash under the name sh
        self.assertEqual({row["label"] for row in sleeps}, {"sleep"})
        self.assertTrue(all(row["depth"] == shell["depth"] + 1 and row["memory"] > 0 for row in sleeps))
        if psutil.LINUX:  # macOS does not report shared memory
            self.assertLess(rows[os.getpid()]["memory"], psutil.Process().memory_info().rss)
        self.assertEqual(processes.label("python3", ["python3", "-u", "/x/run.py", "/r/1"]), "python3 run.py")
        self.assertEqual(processes.label("python3", ["python3", "-c", "print(1)"]), "python3")
        totals = processes.snapshot()["totals"]
        self.assertGreater(totals["memory_total"], totals["memory_available"] > 0)

    def test_kill_ends_the_tree_without_zombies_but_not_the_server(self):
        self.assertEqual(self.client.post(f"/api/processes/{os.getpid()}/kill").status_code, 409)
        self.assertEqual(self.client.post("/api/processes/1/kill").status_code, 404)  # init belongs to no group
        pids = [self.tree.pid, *(child.pid for child in psutil.Process(self.tree.pid).children())]
        self.assertEqual(self.client.post(f"/api/processes/{self.tree.pid}/kill").json(), {"killed": self.tree.pid})
        self.tree.wait(5)
        deadline = time.monotonic() + 2  # the orphaned sleeps are reaped by another process, perhaps a moment later
        while any(map(psutil.pid_exists, pids)) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(any(map(psutil.pid_exists, pids)))  # neither running nor a zombie
        self.assertFalse(any(row["pid"] in pids for row in self.rows().values()))


if __name__ == "__main__":
    unittest.main()
