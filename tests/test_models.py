"""Tests of models.py, claude.py, codex.py, hosted.py, and accounts.py with fake clients and a patched LiteLLM."""

import http.server
import json
import os
import re
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import anyio
import litellm
from claude_agent_sdk import AssistantMessage, ResultMessage, StreamEvent, TextBlock
from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport
from litellm.types.utils import Delta

from prover.models import accounts, claude, clients, codex, endpoints, hosted, models
from prover.utils import SOURCE

CHOICE = {"claude": {"provider": "claude", "model": "claude-sonnet-5-5", "effort": "high"},
          "codex": {"provider": "codex", "model": "gpt-6-astra", "effort": ""},
          "litellm": {"provider": "litellm", "model": "local", "effort": ""}}  # fmt: skip
SECRETS = {"OPENAI_API_KEY": "o", "ANTHROPIC_API_KEY": "a", "OTHER_API_KEY": "x", "GH_TOKEN": "t"}


class StubTools:
    """Tools with one tool, in place of those of tools.py."""

    def __init__(self, folder, reads=(), ledger=None, author="", post=True):
        self.folder = folder

    def read_file(self, path: str) -> str:
        """Read a file.

        Args:
            path: the file to read.
        """
        return f"contents of {path}"

    def functions(self):
        return [self.read_file]


def call(name, arguments, id="c1"):
    return {"id": id, "type": "function", "function": {"name": name, "arguments": arguments}}


def answer(content=None, calls=None, finish="stop"):
    """A reply in one piece."""
    delta = {"role": "assistant", "content": content, "tool_calls": [c | {"index": i} for i, c in enumerate(calls or [])] or None}
    return [litellm.ModelResponse(stream=True, choices=[{"index": 0, "delta": Delta(**delta), "finish_reason": finish}])]


class Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "work"
        patcher = patch.dict(os.environ, SECRETS)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.models_file = patch.object(models, "MODELS_FILE", self.root / "models.json")
        self.models_file.start()
        self.addCleanup(self.models_file.stop)
        (self.root / "models.json").write_text(json.dumps([{"name": "local", "model": "openai/x", "api_base": "http://h.example"}]))

    def run_session(self, provider, **options):
        with patch.object(hosted, "Tools", StubTools):
            choice = CHOICE[provider] | {k: options.pop(k) for k in models.LIMITS if k in options}
            text, cost, self.limit = models.session(choice, "the prompt", self.folder, options.pop("usd", 1.0), **options)
            return text, cost


class Catalog(Case):
    def test_catalog_validation_and_added_models(self):
        self.assertEqual(models.catalog()["litellm"], [{"model": "local", "label": "local", "efforts": [], "free": False,
                                                       "entry": {"name": "local", "model": "openai/x", "api_base": "http://h.example"}}])  # fmt: skip
        self.assertEqual(models.validate(CHOICE["claude"]), CHOICE["claude"])
        for bad in ({"provider": "claude", "model": "nope"}, CHOICE["litellm"] | {"effort": "high"}):
            self.assertRaises(ValueError, models.validate, bad)
        with patch("prover.models.hosted.probe") as probe:
            models.add_model({"name": "a/b", "model": "openai/m", "api_base": "http://e/v1", "api_key": "secret-key"})
        self.assertEqual(probe.call_args.args[0]["api_key"], "secret-key")
        self.assertTrue(models.catalog()["litellm"][1]["free"])
        self.assertNotIn("secret-key", json.dumps(models.described(CHOICE["litellm"] | {"model": "a/b"})))
        self.assertEqual(models.described(CHOICE["litellm"])["litellm_model"], "openai/x")
        self.assertEqual(self.root.joinpath("models.json").stat().st_mode & 0o777, 0o600)
        self.assertNotIn("secret-key", json.dumps(models.catalog()))
        for entry, error in (({"name": "a/b", "model": "openai/m"}, None), ({"name": "down", "model": "openai/m"}, RuntimeError("refused"))):
            with patch("litellm.completion", side_effect=error), self.assertRaises(ValueError):
                models.add_model(entry)
        with patch("prover.models.hosted.probe"):  # a change keeps the key at the same address alone
            for base, key in (("http://e/v1", "secret-key"), ("http://f/v1", None)):
                models.add_model({"name": "a/b", "model": "openai/n", "api_base": base, "api_key": ""}, replace=True)
                entry = models.entry_of("a/b")
                self.assertEqual((entry["model"], entry.get("api_key"), len(models.hosted_models())), ("openai/n", key, 2))
            self.assertRaises(ValueError, models.add_model, {"name": "new", "model": "openai/n"}, replace=True)
        models.remove_model("a/b")
        self.assertEqual([m["name"] for m in models.hosted_models()], ["local"])
        for address in ("http://[::1", ""):  # an address that names no host is not local
            self.assertFalse(endpoints.is_local(address))
        for damaged in ('[{"name": "x", "model": "m", "api_base": null}]', "{not json", '{"name": "x"}', "[1]"):  # the file stays for a person to repair
            (self.root / "models.json").write_text(damaged)
            self.assertEqual((models.catalog()["litellm"], len(models.catalog()["claude"])), ([], len(models.CLAUDE)))
            self.assertIn("damaged", models.catalog()["problem"])
            self.assertRaisesRegex(ValueError, "damaged", models.remove_model, "x")
        self.assertEqual((self.root / "models.json").read_text(), "[1]")


class Server(http.server.BaseHTTPRequestHandler):
    """A model server of the OpenAI protocol, whose `behavior` is that of a good or a faulty model."""

    behavior, requests, last, room = "good", 0, [], 20_000

    def log_message(self, *_):
        pass

    def send(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_GET(self):
        self.send(*((200, {"data": [{"id": "org/m", "meta": {"n_ctx": 9000}}]}) if self.path == "/v1/models" else (404, {})))

    def do_POST(self):
        Server.requests += 1
        messages = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["messages"]
        Server.last = messages
        word = re.search(r"code word is (\w+)", messages[0]["content"])
        arguments = {"forgetful": '{"word": "?"}', "malformed": "{bad"}.get(self.behavior, json.dumps({"word": word and word[1]}))
        if self.behavior == "cut" and len(messages) == 1:
            arguments = '{"path": "a.md", "content": "a long te'
        said = {"empty": "", "textual": "<tool_call>report</tool_call>"}.get(self.behavior, "Sure.")
        calls = self.behavior in ("good", "forgetful", "malformed", "cut") and messages[-1]["role"] != "tool"
        if self.behavior == "small" and sum(len(m["content"] or "") for m in messages) > 3000:
            return self.send(400, {"error": {"message": "This model's maximum context length is 1000 tokens.", "code": 400}})
        if self.behavior == "wordy":  # it thinks and writes at length, and never ends
            if len(json.dumps(messages)) > self.room:
                return self.send(400, {"error": {"message": "This model's maximum context length is 1000 tokens.", "code": 400}})
            calls, arguments = True, json.dumps({"path": "report.md", "content": "w" * 2000})
        if self.behavior == "loading":
            return self.send(503, {"error": {"message": "the model is still loading"}})
        half = len(arguments) // 2
        pieces = [{"tool_calls": [call("report_word", arguments[:half]) | {"index": 0}]},
                  {"tool_calls": [{"index": 0, "function": {"arguments": arguments[half:]}}]}] if calls else [{"content": c} for c in said]  # fmt: skip
        if self.behavior == "wordy":
            pieces = [{"reasoning_content": "t" * 2000}, {"tool_calls": [call("write_file", arguments, f"c{Server.requests}") | {"index": 0}]}]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if self.behavior == "vanishing":
            pieces = [{"content": "a"}]
        for delta, finish in [*((piece, None) for piece in pieces), ({}, "length" if calls and self.behavior == "cut" else "tool_calls" if calls else "stop")]:
            chunk = {"id": "1", "object": "chat.completion.chunk", "created": 1, "model": "m",
                     "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}  # fmt: skip
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            if self.behavior == "vanishing":
                return
        self.wfile.write(b"data: [DONE]\n\n")


class RealServer(Case):
    def setUp(self):
        super().setUp()
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=server.serve_forever, args=[0.02], daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.address = f"127.0.0.1:{server.server_port}"
        self.entry = {"name": "m", "model": "openai/org/m", "api_base": f"http://{self.address}/v1"}

    def test_an_address_is_completed_and_its_models_are_listed(self):
        for written in ("", "/", "/v1", "/v1/chat/completions"):
            self.assertEqual(endpoints.find(self.address + written), {"api_base": self.entry["api_base"], "models": {"org/m": 9000}})
        for wrong, reason in (("127.0.0.1:1", "no server answers"), (self.address + "/ x", "not a list of models"), ("ftp://x", "should look like")):
            self.assertRaisesRegex(ValueError, reason, endpoints.find, wrong)
        models.add_model(self.entry | {"api_base": self.address, "api_key": "k", "context": 5})
        entry = models.entry_of("m")
        self.assertEqual((entry["api_base"], entry["context"]), (self.entry["api_base"], 9000))
        for address, key in ((self.entry["api_base"], "k"), (self.address, "")):  # the key serves its own address alone
            with patch.object(models, "find") as find:
                models.find_models(address, "", "m")
            find.assert_called_once_with(address, key)

    def test_the_probe_names_each_fault(self):
        with patch.object(Server, "behavior", "good"):
            hosted.probe(self.entry)
        for behavior, reason in (("mute", "called no tool"), ("empty", "reply was empty"), ("textual", "tool calls as text"),
                                 ("forgetful", "larger context"), ("malformed", "could not be read"), ("small", "context is smaller")):
            with self.subTest(behavior), patch.object(Server, "behavior", behavior):
                self.assertRaisesRegex(ValueError, reason, hosted.probe, self.entry)
        pieces = []
        with patch.object(Server, "behavior", "mute"):  # the tokens that the server does not count are estimated
            priced = hosted.reply(self.entry, [{"role": "user", "content": "x"}], progress=pieces.append)
        self.assertEqual("".join(pieces), "Sure.")
        self.assertGreater(hosted.cost_of(self.entry | {"input_price": 1}, priced), 0)

    def test_a_server_that_stops_is_named(self):
        self.folder.mkdir()
        plain = "server at .* cannot be reached or broke off its reply"
        session = lambda **changes: hosted.hosted_session(self.entry | changes, "x", self.folder, 1.0, {"folder": self.folder})
        for model in ("openai/m", "hosted_vllm/m", "ollama_chat/m"):  # whose errors LiteLLM gives different types
            with self.subTest(model), self.assertRaisesRegex(clients.SessionError, plain):
                session(model=model, api_base="http://127.0.0.1:1/v1")
        with patch.object(Server, "behavior", "vanishing"), self.assertRaisesRegex(clients.SessionError, plain):
            session()
        with patch.object(Server, "behavior", "loading"), self.assertRaisesRegex(clients.SessionError, "^litellm.*still loading"):
            session()

    def test_a_full_context_loses_the_oldest_replies(self):
        self.folder.mkdir()
        session = lambda turns: hosted.hosted_session(self.entry | {"turns": turns}, "the prompt", self.folder, 1.0, {"folder": self.folder})
        with patch.object(Server, "behavior", "wordy"):
            self.assertEqual(session(30)[2], "turns")  # it fills the context several times and goes on
            cuts = [json.loads(line) for line in (self.root / "log.jsonl").open()]
            self.assertEqual({(cut["event"], cut["step"], cut["removed"]) for cut in cuts}, {("context full", "work", "oldest replies")})
            sent = Server.last
            self.assertEqual(sent[0]["content"], "the prompt" + hosted.FORGOTTEN)
            self.assertEqual(sent[1]["role"], "assistant")
            self.assertTrue(sent[-1]["content"].endswith(hosted.LAST))  # cutting the context takes no turn
            calls = [c["id"] for m in sent if m["role"] == "assistant" for c in m["tool_calls"]]
            self.assertEqual(calls, [m["tool_call_id"] for m in sent if m["role"] == "tool"])
            with patch.object(Server, "room", 3000):  # not even one reply fits
                (self.folder / "report.md").unlink()
                self.assertEqual(session(30)[2], "context")
                self.assertEqual((self.folder / "report.md").read_text(), "w" * 2000)
            with patch.object(Server, "room", 10), self.assertRaisesRegex(clients.SessionError, "too small for this step"):
                session(30)

    def test_a_call_cut_off_is_explained_to_the_model(self):
        self.folder.mkdir()
        with patch.object(Server, "behavior", "cut"):
            text, _, limit = hosted.hosted_session(self.entry, "x", self.folder, 1.0, {"folder": self.folder})
        self.assertEqual((text, limit), ("Sure.", ""))
        self.assertIn(hosted.CUT_CALL, [json.loads(line)["content"] for line in (self.folder / "events.jsonl").open()])


def text_message(text):
    return AssistantMessage(content=[TextBlock(text=text)], model="m")


def result_message(**fields):
    fields = {"subtype": "success", "duration_ms": 1, "duration_api_ms": 1, "is_error": False, "num_turns": 1,
              "session_id": "s", "result": "done", "total_cost_usd": 0.5} | fields  # fmt: skip
    return ResultMessage(**fields)


class Claude(Case):
    def run_claude(self, *messages, delay=0.0, **options):
        async def fake_query(prompt, options):
            self.prompt, self.options = prompt, options
            for message in messages:
                await anyio.sleep(delay)
                yield message
                if isinstance(message, ResultMessage) and message.is_error:  # as the SDK does
                    raise claude.claude_agent_sdk.ResultError("exit code 1")

        with patch.object(claude.claude_agent_sdk, "query", fake_query):
            return self.run_session("claude", **options)

    def test_text_cost_options_and_environment(self):
        piece = StreamEvent(uuid="u", session_id="s", event={"type": "content_block_delta", "delta": {"text": "par"}})
        with patch.object(clients.Progress, "add") as add:
            self.assertEqual(self.run_claude(piece, text_message("partial"), result_message(), tools={"reads": [self.root]}), ("done", 0.5))
        add.assert_called_once_with("par")
        o = self.options
        self.assertEqual(self.prompt, "the prompt")
        server = o.mcp_servers["lab"]
        self.assertEqual(server["args"][0], str(SOURCE / "tools" / "tools.py"))
        self.assertEqual(json.loads(server["args"][1]), {"folder": str(self.folder), "reads": [str(self.root)]})
        self.assertNotIn("ANTHROPIC_API_KEY", o.env)  # kept from this process's environment
        for name in ("OPENAI_API_KEY", "OTHER_API_KEY", "GH_TOKEN"):
            self.assertEqual(o.env[name], "")
        self.assertEqual(len((self.folder / "events.jsonl").read_text().splitlines()), 2)
        # The SDK turns the options into the flags that confine the session; an SDK that drops one fails here.
        transport = SubprocessCLITransport(prompt="x", options=o)
        transport._cli_path = "claude"
        command = transport._build_command()
        for flag in ("--tools=", "--setting-sources=", "--strict-mcp-config", "--no-session-persistence",
                     "--permission-mode=dontAsk", "--allowedTools=mcp__lab", "--max-budget-usd=1.0", "--effort=high"):  # fmt: skip
            self.assertIn(flag, command)

    def test_report_file_and_no_tools(self):
        self.folder.mkdir()
        (self.folder / "report.md").write_text("the report")
        self.assertEqual(self.run_claude(result_message())[0], "the report")
        self.assertEqual((self.options.mcp_servers, self.options.allowed_tools), ({}, []))

    def test_limit_failure_and_timeout(self):
        final = result_message(subtype="error_max_budget_usd", is_error=True, result=None, total_cost_usd=1.0)
        self.assertEqual((self.run_claude(text_message("partial"), final), self.limit), (("partial", 1.0), "spending"))
        self.run_claude(text_message("partial"), result_message(subtype="error_max_turns", is_error=True), turns=9)
        self.assertEqual((self.options.max_turns, self.limit), (9, "turns"))
        with self.assertRaises(clients.SessionError) as raised:
            self.run_claude(result_message(is_error=True, result="5-hour limit reached", total_cost_usd=0.25))
        self.assertEqual((str(raised.exception), raised.exception.cost), ("5-hour limit reached", 0.25))
        with patch.object(clients, "SESSION_SECONDS", 0.05), self.assertRaisesRegex(clients.SessionError, "it took more than"):
            self.run_claude(result_message(), delay=5)
        with patch.object(clients, "SESSION_SECONDS", 0.3):  # what was said before the time limit is kept
            self.assertEqual(self.run_claude(text_message("partial"), *[result_message()] * 9, delay=0.2), ("partial", 1.0))
        self.assertEqual(self.limit, "time")


class FakeCodex:
    """The SDK client and its thread and turn in one, which plays a list of events."""

    def __init__(self, events):
        self.events, self.interrupted = events, False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def thread_start(self, **options):
        self.options = options
        return self

    def turn(self, prompt):
        self.prompt = prompt
        return self

    def interrupt(self):
        self.interrupted = True

    def stream(self):
        for event in self.events:
            if not self.interrupted or event.method == "turn/completed":
                yield event


def said(text):
    item = SimpleNamespace(type="agentMessage", text=text, model_dump=lambda mode: {"text": text})
    return SimpleNamespace(method="item/completed", payload=SimpleNamespace(item=SimpleNamespace(root=item)))


def used(input_tokens, cached, output):
    total = SimpleNamespace(input_tokens=input_tokens, cached_input_tokens=cached, output_tokens=output)
    return SimpleNamespace(method="thread/tokenUsage/updated",
                           payload=SimpleNamespace(token_usage=SimpleNamespace(total=total)))  # fmt: skip


def completed(error=None):
    error = error and SimpleNamespace(message=error)
    return SimpleNamespace(method="turn/completed", payload=SimpleNamespace(turn=SimpleNamespace(error=error)))


class Codex(Case):
    PRICE = {"input_cost_per_token": 1e-5, "cache_read_input_token_cost": 1e-6, "output_cost_per_token": 5e-5}

    def setUp(self):
        super().setUp()
        prices = patch.dict(litellm.model_cost, {"gpt-6-astra": self.PRICE})
        prices.start()
        self.addCleanup(prices.stop)

    def run_codex(self, *events, model="gpt-6-astra", **options):
        self.fake = FakeCodex(events)
        with patch.object(codex, "connect", return_value=self.fake), patch.dict(CHOICE["codex"], model=model):
            text, cost = self.run_session("codex", usd=0.1, **options)
        return text, round(cost, 6)

    def test_text_cost_settings_and_credentials(self):
        # (5000 - 4000) * 1e-5 + 4000 * 1e-6 + 1000 * 5e-5 = 0.01 + 0.004 + 0.05
        piece = SimpleNamespace(method="item/agentMessage/delta", payload=SimpleNamespace(delta="fir"))
        events = [used(1000, 0, 100), piece, said("first"), used(5000, 4000, 1000), said("hello"), completed()]
        self.assertEqual(self.run_codex(*events, tools={}), ("hello", 0.064))
        options = self.fake.options
        self.assertEqual((self.fake.prompt, options["sandbox"], options["ephemeral"]), ("the prompt", codex.Sandbox.read_only, True))
        self.assertEqual(options["config"]["agents"], {"enabled": False})
        self.assertEqual(options["config"]["mcp_servers"]["lab"]["args"][0], str(SOURCE / "tools" / "tools.py"))
        self.assertEqual(len((self.folder / "events.jsonl").read_text().splitlines()), 2)
        self.assertEqual(self.run_codex(used(10**7, 0, 10**6), said("hi"), completed(), model="gpt-unpriced"), ("hi", 0.0))
        with patch.object(codex, "Codex") as client:
            codex.connect()
        hidden = client.call_args.args[0].env
        self.assertEqual(hidden["ANTHROPIC_API_KEY"], "")
        self.assertNotIn("OPENAI_API_KEY", hidden)

    def test_limit_interrupts_and_failure_carries_cost(self):
        events = [said("partial"), used(10000, 4000, 1000), said("late"), completed()]
        self.assertEqual((self.run_codex(*events), self.limit), (("partial", 0.114), "spending"))
        tool = said("")
        tool.payload.item.root.type = "mcpToolCall"
        self.assertEqual((self.run_codex(said("a"), tool, tool, said("b"), completed(), turns=2)[0], self.limit), ("a", "turns"))
        self.assertNotIn("mcp_servers", self.fake.options["config"])
        with self.assertRaises(clients.SessionError) as raised:
            self.run_codex(used(5000, 4000, 1000), completed("usage limit"))
        self.assertEqual((str(raised.exception), round(raised.exception.cost, 6)), ("usage limit", 0.064))


class LiteLLM(Case):
    def run_replies(self, *replies, cost=0.1, **options):
        with patch("litellm.completion", side_effect=list(replies)) as completion, \
                patch("litellm.completion_cost", return_value=cost):  # fmt: skip
            self.completion = completion
            return self.run_session("litellm", **({"tools": {}} | options))

    def test_tool_loop(self):
        replies = (answer(None, [call("read_file", '{"path": "a"}', "a"), call("nope", "{}", "b"), call("read_file", "{bad", "c")]),
                   answer("end"))
        text, cost = self.run_replies(*replies)
        self.assertEqual((text, round(cost, 2)), ("end", 0.2))
        self.assertEqual(self.completion.call_args.kwargs["api_base"], "http://h.example")
        self.assertEqual(self.completion.call_args.kwargs["tools"][0]["function"]["name"], "read_file")
        history = self.completion.call_args_list[1].kwargs["messages"]
        self.assertEqual([m["content"] for m in history[2:5]], ["contents of a", "error: unknown tool nope",
                                                               "error: the arguments are not a JSON object"])  # fmt: skip
        self.assertEqual(history[1].tool_calls[2].function.arguments, "{}")
        lines = (self.folder / "events.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(line)["role"] for line in lines], ["user", "assistant", "tool", "tool", "tool", "assistant"])
        self.run_replies(answer("hi"), tools=None)
        self.assertIsNone(self.completion.call_args.kwargs["tools"])

    def test_near_a_limit_the_model_is_told_and_its_last_calls_count(self):
        repeat, write = (answer("", [call("read_file", '{"path": "a"}')]) for _ in range(2))
        self.run_replies(*[repeat] * 9, write, cost=1e-9, turns=10)
        said = [m["content"] for m in self.completion.call_args.kwargs["messages"] if m["role"] == "tool"]
        self.assertEqual([i for i, text in enumerate(said, 1) if hosted.NOTICE in text], [8])
        self.assertEqual([i for i, text in enumerate(said, 1) if hosted.LAST in text], [9])
        self.assertEqual(len(said), 10)  # the call of the last reply was carried out

    def test_a_cut_reply_after_a_file_was_written_is_asked_again(self):
        """The files of a session save it only once the model has failed to go on."""
        write = answer("", [call("write_file", '{"path": "report.md"}')])
        cut = answer("Outcome: arg", finish="length")
        tool = lambda self, path: (Path(self.folder) / path).write_text("early") and "wrote"
        tool.__name__ = "write_file"
        with patch.object(StubTools, "write_file", tool, create=True), \
                patch.object(StubTools, "functions", lambda self: [self.write_file]):  # fmt: skip
            self.run_replies(write, cut, answer("end"), cost=1e-9)
            self.assertEqual(self.completion.call_count, 3)
            self.assertIn(hosted.IN_PARTS, self.completion.call_args.kwargs["messages"][-2]["content"])
            (self.folder / "report.md").unlink()
            self.assertEqual((self.run_replies(write, *[cut] * 5, cost=1e-9)[0], self.limit), ("early", "faults"))
        self.run_replies(cut, answer("whole"), cost=1e-9, tools=None)
        self.assertEqual(self.completion.call_args.kwargs["messages"][-2]["content"], hosted.CUT_TEXT)

    def test_a_reply_ends_with_the_time_of_its_session(self):
        with patch.object(clients, "SESSION_SECONDS", 60), patch("litellm.completion", side_effect=TimeoutError("late")), \
                self.assertRaisesRegex(clients.SessionError, "it took more than"):  # fmt: skip
            self.run_session("litellm", tools={})

    def test_a_long_context_loses_all_but_the_recent_results(self):
        repeat = answer("", [call("read_file", '{"path": "a"}')])
        with patch.object(StubTools, "read_file", lambda self, path: "y" * 4000):
            StubTools.read_file.__name__ = "read_file"
            with patch.object(hosted, "CONTEXT", 1000):
                self.run_replies(*[repeat] * 9, answer("end"), cost=1e-9)
        sizes = [len(m["content"]) for m in self.completion.call_args.kwargs["messages"] if m["role"] == "tool"]
        self.assertEqual([size > 1000 for size in sizes[-2:]], [True, True])
        self.assertLess(max(sizes[:4]), 1000)
        self.assertFalse(hosted.shorten([{"role": "tool", "content": "short"}]))

    def test_a_script_cannot_lead_the_program_outside_the_folder(self):
        secret = self.root / "secret"
        secret.write_text("private")

        def link(tools, path: str) -> str:
            for name in (path, "report.md", ".reply.json.tmp", clients.reply_file(self.folder).name + ".tmp"):
                (Path(tools.folder) / name).symlink_to(secret)
            return "linked"

        link.__name__ = "read_file"
        with patch.object(StubTools, "read_file", link):
            text, _ = self.run_replies(answer("", [call("read_file", '{"path": "a"}')]), answer("end"))
        self.assertEqual((text, secret.read_text()), ("end", "private"))
        self.assertEqual([path.name for path in self.folder.iterdir()], ["events.jsonl"])

    def test_limits_and_failure(self):
        repeat = answer("again", [call("read_file", '{"path": "a"}')])
        self.assertEqual(self.run_replies(repeat, usd=0.05), ("again", 0.1))  # the spending limit
        self.assertEqual(self.completion.call_count, 1)
        self.run_replies(*[repeat] * 3, cost=1e-9, turns=2)
        self.assertEqual((self.completion.call_count, self.limit), (2, "turns"))
        broken, cut = answer(None, [call("read_file", "{bad")]), answer("The proof beg", finish="length")
        for replies, reason in (([broken] * 9, "are not a JSON object"), ([cut] * 5, "cut off"), ([answer(None, [call("read_file", '{"path": "lon')], "length")] * 5, "cut off"), ([answer("<tool_call>")] * 5, "as text"),
                                ([answer("")], "without a reply")):  # fmt: skip
            with self.assertRaisesRegex(clients.SessionError, reason):
                self.run_replies(*replies, usd=5.0)
        self.assertEqual(self.run_replies(answer("<tool_call>"), answer("<think><tool_call></think>end"), usd=5.0)[1], 0.2)
        with patch("litellm.completion", return_value=repeat), self.assertRaisesRegex(clients.SessionError, "no price is known"):
            self.run_session("litellm", tools={})
        with self.assertRaisesRegex(clients.SessionError, "no price is known"):  # LiteLLM gives 0 for some unknown models
            self.run_replies(repeat, cost=0.0)
        entry, priced = {"model": "openai/x", "input_price": 2, "output_price": 10}, litellm.ModelResponse()
        priced.usage = litellm.Usage(prompt_tokens=1000, completion_tokens=500, total_tokens=1500)
        self.assertAlmostEqual(hosted.cost_of(entry, priced), 0.007)
        with self.assertRaises(clients.SessionError) as raised:
            self.run_replies(repeat, RuntimeError("down"), cost=0.3, usd=5.0)
        self.assertEqual((str(raised.exception), raised.exception.cost), ("down", 0.3))


class Accounts(Case):
    def test_missing_program_names_install_command(self):
        with patch.object(accounts, "claude_program", return_value=str(self.root / "missing")), \
                self.assertRaisesRegex(accounts.AccountError, "claude.ai/install"):
            accounts.start("claude")

    def test_program_that_ends_without_an_address(self):
        program = self.root / "claude"
        program.write_text("#!/bin/sh\necho failed\n")
        program.chmod(0o755)
        with patch.object(accounts, "claude_program", return_value=str(program)), \
                self.assertRaisesRegex(accounts.AccountError, "no sign-in address"):
            accounts.start("claude")


if __name__ == "__main__":
    unittest.main()
