"""Tests of the web server's routes, with the runs, the processes, and the libraries replaced."""

import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from prover import utils
from prover.lean import lean
from prover.server import app, lifecycle, runs
from prover.stages import run

RUN_ID = "20260101_000000_000001"
NAMES = ["Algebra", "Sets"]
CHOICE = {"provider": "claude", "model": "claude-sonnet-5-5", "effort": ""}
BODY = {"statement": "1 + 1 = 2", "notes": "", "model": CHOICE, "usd": 5.0}


PROCESS = mock.Mock(pid=12345)  # a run that is alive


class ServerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.runs = Path(tmp.name) / "runs"
        self.runs.mkdir()
        self.live = {}
        self.popen = self.patch("prover.server.lifecycle.subprocess.Popen")
        self.patch("prover.utils.RUNS", self.runs)
        self.patch("prover.server.lifecycle.live_runs", side_effect=lambda: self.live)
        self.kill_tree = self.patch("prover.server.lifecycle.kill_tree")
        self.patch("prover.server.runs.models.validate", side_effect=lambda choice: choice)
        self.account = self.patch("prover.server.runs.accounts.account", return_value="someone")
        self.add = self.patch("prover.server.runs.library.add")
        self.patch("prover.server.runs.library.names", return_value=NAMES)
        self.patch("prover.server.runs.lean.installed", return_value=[lean.PINNED, "v4.28.0"])
        self.client = TestClient(app.app, base_url="http://127.0.0.1")

    def patch(self, target, *args, **options):
        patcher = mock.patch(target, *args, **options)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def make_run(self, run_id=RUN_ID, **changes):
        """A run folder with a state; the steps are given as (name, stage) pairs in `changes`."""
        folder = self.runs / run_id
        folder.mkdir(exist_ok=True)
        steps = [{"name": name, "stage": stage, "status": "done", "label": name, "started": 0, "ended": 1,
                  "cost_usd": 0.0, "outcome": "", "error": ""} for name, stage in changes.pop("steps", [])]
        state = {"id": run_id, "statement": "S", "notes": "", "model": CHOICE, "usd": 5.0, "mode": "full",
                 "library": "", "created": 0, "status": "open", "error": "", "steps": steps}  # fmt: skip
        (folder / "state.json").write_text(json.dumps(state | changes))
        return folder

    def saved(self, folder) -> dict:
        return json.loads((folder / "state.json").read_text())

    def launched(self, folder) -> None:
        """Asserts that the run process of `folder` was started."""
        self.popen.assert_called_once()
        args = self.popen.call_args.args[0]
        self.assertEqual(args, [sys.executable, str(utils.SOURCE / "stages" / "run.py"), str(folder)])


class LaunchTest(ServerTest):
    def test_a_run_counts_as_live_once_it_is_launched(self):
        folder, looks = self.make_run(status="running"), []

        def live():  # which shows the process only at the third look after its start
            looks.append(self.popen.called)
            return {str(folder): PROCESS} if sum(looks) >= 3 else {}

        with mock.patch("prover.server.lifecycle.live_runs", live):
            self.popen.return_value.poll.return_value = None
            lifecycle.launch(folder)
            self.assertEqual(lifecycle.read_state(folder)["status"], "running")
        self.popen.reset_mock()
        self.popen.return_value.poll.return_value = 1  # it ended at once, so no look finds it
        lifecycle.launch(folder)
        self.assertEqual(lifecycle.read_state(folder)["status"], "interrupted")


class RoutesTest(ServerTest):
    def test_pages_static_files_and_host(self):
        page = self.client.get("/runs")
        self.assertIn("/static/app.js", page.text)
        self.assertNotRegex(page.text, r'(src|href)="https?:')  # the page works offline
        self.assertIn("default-src 'self'", page.headers["content-security-policy"])
        for path in ("/", "/guide"):
            self.assertIn('href="/runs"', self.client.get(path).text, path)
        self.assertEqual(self.client.get("/static/activity.js").status_code, 200)
        self.assertEqual(self.client.get("/api/models", headers={"host": "evil.example"}).status_code, 400)
        for origin, status in (("http://evil.example", 403), ("http://127.0.0.1", 200)):
            self.assertEqual(self.client.delete("/api/models?name=x/y", headers={"origin": origin}).status_code, status)

    def test_libraries_are_listed_checked_and_added(self):
        self.assertEqual(self.client.get("/api/libraries").json(), NAMES)
        self.client.post("/api/libraries", json={"name": "Groups", "text": "theorem g : True := trivial"})
        self.add.assert_called_once_with("Groups", "theorem g : True := trivial", lean.PINNED)
        self.assertEqual(self.client.post("/api/libraries", json={"name": "G", "text": "t", "lean": "v4.1.0"}).status_code, 400)
        self.add.side_effect = ValueError("the file has an error")
        response = self.client.post("/api/libraries", json={"name": "Bad", "text": "oops"})
        self.assertEqual((response.status_code, response.json()["detail"]), (400, "the file has an error"))

    def test_release_install_and_removal(self):
        self.patch("prover.server.settings.releases.overview", return_value={"installed": []})
        self.assertEqual(self.client.get("/api/releases/state").json(), {"installed": []})
        with mock.patch("prover.server.settings.releases.start") as start:
            self.assertEqual(self.client.post("/api/releases/v4.29.0").status_code, 200)
            start.side_effect = ValueError("the release v4.27.0 is being installed")
            response = self.client.post("/api/releases/v4.29.0")
        self.assertEqual((response.status_code, response.json()["detail"]), (409, "the release v4.27.0 is being installed"))
        self.live = {str(self.make_run(lean="v4.27.0")): PROCESS, str(self.make_run("20260101_000000_000002")): PROCESS}
        self.patch("prover.server.settings.library.release_of", side_effect=lambda name: {"Sets": "v4.26.0"}.get(name, lean.PINNED))
        with mock.patch("prover.server.settings.releases.remove") as remove:
            self.assertEqual(self.client.delete("/api/releases/v4.29.0").status_code, 200)
            remove.assert_called_once_with("v4.29.0", {"v4.27.0", lean.PINNED}, {"v4.26.0", lean.PINNED})
            remove.side_effect = ValueError("the pinned release cannot be removed")
            self.assertEqual(self.client.delete(f"/api/releases/{lean.PINNED}").status_code, 409)


class SubmitTest(ServerTest):
    def submit(self, files=(), **fields):
        return self.client.post("/api/runs", data={"submission": json.dumps(BODY | fields)}, files=list(files))

    def test_settings_are_kept_and_the_run_started(self):
        state = self.submit().json()
        self.assertEqual((state["mode"], state["library"], state["lean"]), ("full", "", lean.PINNED))
        for fields in [{"mode": mode} for mode in run.MODES] + [{"library": "Sets", "lean": "v4.28.0", "title": "T"}]:
            with self.subTest(fields=fields):
                self.popen.reset_mock()
                folder = self.runs / self.submit(**fields).json()["id"]
                self.assertEqual({key: self.saved(folder)[key] for key in fields}, fields)
                self.launched(folder)

    def test_a_lean_statement_stands_for_the_statement(self):
        state = self.submit(statement="", formal="theorem a : 1 = 1", turns=9).json()
        self.assertEqual((state["statement"], state["turns"]), ("theorem a : 1 = 1", 9))
        self.assertTrue(state["formal"].endswith("theorem solution : 1 = 1 := by sorry\n"))
        again = self.client.post(f"/api/runs/{state['id']}/rerun").json()
        self.assertEqual([again[k] for k in ("statement", "formal", "turns")], [state[k] for k in ("statement", "formal", "turns")])

    def test_invalid_settings_are_refused_without_a_run(self):
        cases = [({"mode": "dance"}, "unknown mode"), ({"library": "Groups"}, "unknown library"),
                 ({"lean": "v4.99.0"}, "not installed"), ({"lean": "../v4.28.0"}, "not installed"),
                 ({"usd": 0}, "greater than 0"), ({"usd": float("inf")}, "usd"), ({"usd": 1e308}, "usd"),
                 ({"usd": True}, "usd"), ({"turns": 1}, "turns"), ({"formal": "1 = 1"}, "Lean statement"), ({"formal": "theorem a : 1 = 1", "mode": "prove"}, "formalizes"), ({"title": "t" * 121}, "title"), ({"statement": " \n "}, "statement"), ({"statement": "\u200b\ufeff"}, "empty"), ({"model": {"provider": []}}, "model")]  # fmt: skip
        for fields, detail in cases:
            with self.subTest(fields=fields):
                self.assertIn(detail, self.submit(**fields).text)
        self.account.return_value = None
        refusal = self.submit()
        self.assertEqual((refusal.status_code, "sign in to Claude" in refusal.json()["detail"]), (401, True))
        self.patch("prover.server.runs.models.validate", side_effect=ValueError("unknown model"))
        self.assertEqual(self.submit().json()["detail"], "unknown model")
        self.assertEqual(list(self.runs.iterdir()), [])
        self.popen.assert_not_called()

    def test_context_files_are_streamed_to_the_run_under_safe_names(self):
        files = [("context", ("../notes.txt", b"notes")), ("context", ("big.bin", b"x" * (3 * 2**20)))]
        names = ("a b.txt", "a_b.txt", "..", "y" * 300 + ".txt", "\u4e2d" * 120 + ".txt")
        state = self.submit(files=files + [("context", (name, b"")) for name in names]).json()
        context = self.runs / state["id"] / "context"
        self.assertEqual(state["context"], ["a_b-2.txt", "a_b.txt", "big.bin", "file", "notes.txt", "y" * 90 + ".txt",
                                            "\u4e2d" * 30 + ".txt"])  # 90 bytes of characters of 3 bytes
        self.assertEqual((context / "notes.txt").read_text(), "notes")
        self.assertEqual((context / "big.bin").stat().st_size, 3 * 2**20)
        with mock.patch.object(runs, "CONTEXT_BYTES", 2**20):
            self.assertEqual(self.submit(files=files).status_code, 413)
            response = self.client.post("/api/runs", content=b"x", headers={"content-length": str(3 * 2**20)})
            self.assertEqual(response.status_code, 413)
        self.live.update({str(n): PROCESS for n in range(lifecycle.MAX_RUNS)})
        self.assertEqual(self.submit().status_code, 429)  # and leaves no folder
        self.assertEqual(len(list(self.runs.iterdir())), 1)
        self.assertEqual(list(runs.UPLOADS.iterdir()), [])

    def test_rerun_starts_a_new_run_with_the_settings_and_files(self):
        folder = self.make_run(status="proved", steps=[("1-1-agent", 1)], context=["notes.txt"], library="Sets",
                               lean="v4.28.0")
        (folder / "context").mkdir()
        (folder / "context" / "notes.txt").write_text("notes")
        new = self.client.post(f"/api/runs/{RUN_ID}/rerun").json()
        self.assertNotEqual(new["id"], RUN_ID)
        self.assertEqual((new["statement"], new["library"], new["context"], new["steps"], new["lean"]),
                         ("S", "Sets", ["notes.txt"], [], "v4.28.0"))
        self.assertEqual((self.runs / new["id"] / "context" / "notes.txt").read_text(), "notes")
        self.launched(self.runs / new["id"])


class RunRoutesTest(ServerTest):
    def test_state_lists_cost_and_explains_an_interruption(self):
        folder = self.make_run(status="running", steps=[("1-1-agent", 1), ("2-1-agent", 2)])
        [listed] = self.client.get("/api/runs").json()
        self.assertEqual((listed["status"], listed["cost_usd"], listed["stage"], "steps" in listed, "interruption" in listed),
                         ("interrupted", 0.0, 2, False, False))
        state = self.client.get(f"/api/runs/{RUN_ID}").json()
        self.assertIn("process ended without finishing", state["interruption"])
        self.assertEqual(state["lean"], lean.PINNED)  # a run that recorded no release
        utils.log(folder, "run started", versions={"lean": "leanprover/lean4:v4.30.0"})
        utils.log(folder, "run ended by signal", signal="SIGTERM")
        state = self.client.get(f"/api/runs/{RUN_ID}").json()
        self.assertIn("signal SIGTERM", state["interruption"])
        self.assertEqual(state["lean"], "v4.30.0")
        self.client.post(f"/api/runs/{RUN_ID}/stop")
        self.assertEqual(self.client.get(f"/api/runs/{RUN_ID}").json()["interruption"], "stopped from the page")
        utils.log(folder, "run started")  # a resumed run starts its record anew
        self.assertIn("without finishing", self.client.get(f"/api/runs/{RUN_ID}").json()["interruption"])
        steps = self.saved(folder)["steps"]
        for text in ('{"cut short', "{}", "[]", "null", json.dumps(self.saved(folder) | {"usd": float("inf")}),
                     json.dumps(self.saved(folder) | {"steps": [{k: v for k, v in steps[0].items() if k != "cost_usd"}]}),
                     json.dumps(self.saved(folder) | {"mode": "sketch"}), json.dumps(self.saved(folder) | {"statement": None}),
                     json.dumps(self.saved(folder) | {"steps": [steps[0] | {"stage": 7}]}),
                     json.dumps(self.saved(folder)).replace('"usd": 5.0', '"usd": 1e999')):
            (folder / "state.json").write_text(text)  # listed, refused a restart, and deletable
            self.assertTrue(self.client.get("/api/runs").json()[0]["unreadable"], text)
        self.assertEqual(self.client.post(f"/api/runs/{RUN_ID}/resume").status_code, 409)
        self.assertEqual(self.client.delete(f"/api/runs/{RUN_ID}").status_code, 200)

    def test_file_routes(self):
        folder = self.make_run(steps=[("1-1-agent", 1)])
        (folder / "solution.lean").write_text("theorem t : True := trivial\n")
        (folder / "1-1-agent").mkdir()
        (folder / "1-1-agent" / "report.md").write_text("Outcome: open\n")
        self.assertEqual(self.client.get(f"/api/runs/{RUN_ID}/solution.lean").text, "theorem t : True := trivial\n")
        self.assertEqual(self.client.get(f"/api/runs/{RUN_ID}/1-1-agent").text, "Outcome: open\n")
        names = zipfile.ZipFile(io.BytesIO(self.client.get(f"/api/runs/{RUN_ID}/archive").content)).namelist()
        self.assertIn(f"{RUN_ID}/1-1-agent/report.md", names)
        self.assertEqual(self.client.get(f"/api/runs/{RUN_ID}/refutation.lean").status_code, 404)
        self.assertEqual(self.client.get("/api/runs/no-such-run/solution.lean").status_code, 404)

    def test_tail_gives_the_last_actions_of_each_client(self):
        events = [
            {"type": "SystemMessage", "subtype": "init"},  # Claude
            {"type": "AssistantMessage", "content": [{"name": "mcp__lab__lean_check", "input": {"path": "/a/b/t.lean"}},
                                                     {"text": "It  compiles.\n"}]},  # fmt: skip
            {"type": "UserMessage", "content": [{"tool_use_id": "x", "content": "OK"}]},
            {"role": "user", "content": "the prompt"},  # other models
            {"role": "assistant", "content": None, "tool_calls": [{"function": {"name": "read_file", "arguments": '{"path": "/a/n.md"}'}}]},
            {"type": "reasoning"},  # Codex
            {"type": "commandExecution", "command": "ls"},
            {"type": "mcpToolCall", "server": "lab", "tool": "lean_check", "arguments": {"path": "/a/s.lean"}},
            {"type": "agentMessage", "text": "x" * 300},
        ]
        folder = self.make_run(steps=[("1-1-agent", 1), ("1-1-referee", 1)])
        (folder / "1-1-agent").mkdir()
        (folder / "1-1-agent" / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events) + '{"type": "Ass')
        self.assertEqual(self.client.get(f"/api/runs/{RUN_ID}/1-1-agent/tail").json(),
                         ["lean_check t.lean", "It compiles.", "read_file n.md", "ls", "lean_check s.lean", "x" * 200])
        self.assertEqual(self.client.get(f"/api/runs/{RUN_ID}/missing/tail").status_code, 404)
        self.assertEqual(self.client.get(f"/api/runs/{RUN_ID}/1-1-referee/tail").json(), [])

    def test_a_live_run_is_stopped_and_not_resumed_or_deleted(self):
        self.make_run(status="running")
        self.live[str(self.runs / RUN_ID)] = PROCESS
        self.assertEqual(self.client.post(f"/api/runs/{RUN_ID}/resume").status_code, 409)
        self.assertEqual(self.client.delete(f"/api/runs/{RUN_ID}").status_code, 409)
        self.client.post(f"/api/runs/{RUN_ID}/stop")
        self.kill_tree.assert_called_once_with(PROCESS.pid, lifecycle.TERMINATE_SECONDS)
        self.live.clear()
        self.assertEqual(self.client.delete(f"/api/runs/{RUN_ID}").status_code, 200)
        self.assertEqual(list(self.runs.iterdir()), [])
        self.popen.assert_not_called()

    def test_resume_and_informalize_start_an_ended_run(self):
        folder = self.make_run(status="proved", usd=5000)  # a limit above the present maximum
        self.assertEqual(self.client.post(f"/api/runs/{RUN_ID}/resume").status_code, 409)
        self.assertEqual(self.client.post(f"/api/runs/{RUN_ID}/rerun").status_code, 409)
        self.assertEqual(self.client.post(f"/api/runs/{RUN_ID}/continue").status_code, 409)
        folder = self.make_run(status="open")
        self.assertEqual(self.client.post(f"/api/runs/{RUN_ID}/continue").json()["continued"], 1)
        self.launched(folder)
        self.popen.reset_mock()
        folder = self.make_run(status="error", error="boom")
        self.assertEqual(self.client.post(f"/api/runs/{RUN_ID}/informalize").status_code, 409)
        self.assertEqual(self.client.post(f"/api/runs/{RUN_ID}/resume").json()["status"], "running")
        self.assertEqual(self.saved(folder)["error"], "")
        self.launched(folder)
        self.popen.reset_mock()
        self.make_run(status="disproved")
        state = self.client.post(f"/api/runs/{RUN_ID}/informalize").json()
        self.assertEqual((state["status"], state["informal"]), ("disproved", "running"))
        self.launched(folder)
        self.assertEqual(self.client.get(f"/api/runs/{RUN_ID}").json()["informal"], "interrupted")  # no process here

    def test_skip_starts_the_run_in_formalization_mode(self):
        self.kill_tree.side_effect = lambda *args: self.live.clear()  # the killed process is gone
        for status in ("running", "interrupted", "error", "open", "argued", "refuted"):
            with self.subTest(status=status):
                self.popen.reset_mock()
                folder = self.make_run(status=status, mode="prove", error="old")
                self.live = {str(folder): PROCESS} if status == "running" else {}
                self.assertEqual(self.client.post(f"/api/runs/{RUN_ID}/skip").status_code, 200)
                saved = self.saved(folder)
                self.assertEqual((saved["mode"], saved["status"], saved["error"]), ("formalize", "running", ""))
                self.launched(folder)
                self.assertEqual(self.client.post(f"/api/runs/{RUN_ID}/rerun").json()["mode"], "prove")  # as submitted
        self.kill_tree.assert_called_once_with(PROCESS.pid, lifecycle.TERMINATE_SECONDS)

    def test_skip_is_refused_when_decided_or_past_argument(self):
        cases = [{"status": "proved"}, {"status": "refuted", "steps": [("3-sketch_1", 3)]}, {"status": "open", "steps": [("3-1-sketch", 3)]}]
        for case in cases:
            with self.subTest(case=case):
                folder = self.make_run(**case)
                self.assertEqual(self.client.post(f"/api/runs/{RUN_ID}/skip").status_code, 409)
                self.assertEqual(self.saved(folder)["mode"], "full")
        self.assertEqual(self.client.post("/api/runs/19990101_000000/skip").status_code, 404)
        self.popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
