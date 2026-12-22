"""Tests of models.py, claude.py, codex.py, hosted.py, and accounts.py with fake clients and a patched LiteLLM."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import accounts
import anyio
import claude
import clients
import codex
import hosted
import litellm
import models
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock
from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport
from utils import SOURCE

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


def answer(content=None, calls=None):
    message = {"role": "assistant", "content": content, **({"tool_calls": calls} if calls else {})}
    return litellm.ModelResponse(choices=[{"message": message, "finish_reason": "stop"}])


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
        (self.root / "models.json").write_text(json.dumps([{"name": "local", "model": "openai/x", "api_base": "http://h"}]))

    def run_session(self, provider, **options):
        with patch.object(hosted, "Tools", StubTools):
            return models.session(CHOICE[provider], "the prompt", self.folder, options.pop("usd", 1.0), **options)


class Catalog(Case):
    def test_catalog_validation_and_added_models(self):
        self.assertEqual(models.catalog()["litellm"], [{"model": "local", "label": "local", "efforts": []}])
        self.assertEqual(models.validate(CHOICE["claude"]), CHOICE["claude"])
        for bad in ({"provider": "claude", "model": "nope"}, CHOICE["litellm"] | {"effort": "high"}):
            self.assertRaises(ValueError, models.validate, bad)
        with patch("litellm.completion", return_value=answer("OK")) as completion:
            models.add_model({"name": "mine", "model": "openai/m", "api_base": "http://e/v1", "api_key": "secret-key"})
        self.assertEqual(completion.call_args.kwargs["api_key"], "secret-key")
        self.assertEqual(self.root.joinpath("models.json").stat().st_mode & 0o777, 0o600)
        self.assertNotIn("secret-key", json.dumps(models.catalog()))
        for entry, error in (({"name": "mine", "model": "openai/m"}, None), ({"name": "down", "model": "openai/m"}, RuntimeError("refused"))):
            with patch("litellm.completion", side_effect=error), self.assertRaises(ValueError):
                models.add_model(entry)
        models.remove_model("mine")
        self.assertEqual([m["name"] for m in models.hosted_models()], ["local"])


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

        with patch.object(claude.claude_agent_sdk, "query", fake_query):
            return self.run_session("claude", **options)

    def test_text_cost_options_and_environment(self):
        self.assertEqual(self.run_claude(text_message("partial"), result_message(), tools={"reads": [self.root]}), ("done", 0.5))
        o = self.options
        self.assertEqual(self.prompt, "the prompt")
        server = o.mcp_servers["lab"]
        self.assertEqual(server["args"][0], str(SOURCE / "tools.py"))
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
        self.assertEqual(self.run_claude(text_message("partial"), final), ("partial", 1.0))
        with self.assertRaises(clients.SessionError) as raised:
            self.run_claude(result_message(is_error=True, result="5-hour limit reached", total_cost_usd=0.25))
        self.assertEqual((str(raised.exception), raised.exception.cost), ("5-hour limit reached", 0.25))
        with patch.object(claude, "SESSION_SECONDS", 0.05), self.assertRaisesRegex(clients.SessionError, "it took more than"):
            self.run_claude(result_message(), delay=5)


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
        with patch.object(codex, "connect", return_value=self.fake):
            text, cost = models.session(CHOICE["codex"] | {"model": model}, "the prompt", self.folder, 0.1, **options)
        return text, round(cost, 6)

    def test_text_cost_settings_and_credentials(self):
        # (5000 - 4000) * 1e-5 + 4000 * 1e-6 + 1000 * 5e-5 = 0.01 + 0.004 + 0.05
        events = [used(1000, 0, 100), said("first"), used(5000, 4000, 1000), said("hello"), completed()]
        self.assertEqual(self.run_codex(*events, tools={}), ("hello", 0.064))
        options = self.fake.options
        self.assertEqual((self.fake.prompt, options["sandbox"], options["ephemeral"]), ("the prompt", codex.Sandbox.read_only, True))
        self.assertEqual(options["config"]["agents"], {"enabled": False})
        self.assertEqual(options["config"]["mcp_servers"]["lab"]["args"][0], str(SOURCE / "tools.py"))
        self.assertEqual(len((self.folder / "events.jsonl").read_text().splitlines()), 2)
        self.assertEqual(self.run_codex(used(10**7, 0, 10**6), said("hi"), completed(), model="gpt-unpriced"), ("hi", 0.0))
        with patch.object(codex, "Codex") as client:
            codex.connect()
        hidden = client.call_args.args[0].env
        self.assertEqual(hidden["ANTHROPIC_API_KEY"], "")
        self.assertNotIn("OPENAI_API_KEY", hidden)

    def test_limit_interrupts_and_failure_carries_cost(self):
        events = [said("partial"), used(10000, 4000, 1000), said("late"), completed()]
        self.assertEqual(self.run_codex(*events), ("partial", 0.114))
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
        self.assertEqual(self.completion.call_args.kwargs["api_base"], "http://h")
        self.assertEqual(self.completion.call_args.kwargs["tools"][0]["function"]["name"], "read_file")
        history = self.completion.call_args_list[1].kwargs["messages"]
        self.assertEqual([m["content"] for m in history[2:5]], ["contents of a", "error: unknown tool nope",
                                                               "error: the arguments are not a JSON object"])  # fmt: skip
        self.assertEqual(history[1].tool_calls[2].function.arguments, "{}")
        lines = (self.folder / "events.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(line)["role"] for line in lines], ["user", "assistant", "tool", "tool", "tool", "assistant"])
        self.run_replies(answer("hi"), tools=None)
        self.assertIsNone(self.completion.call_args.kwargs["tools"])

    def test_limits_and_failure(self):
        repeat = answer("again", [call("read_file", '{"path": "a"}')])
        self.assertEqual(self.run_replies(repeat, usd=0.05), ("again", 0.1))  # the spending limit
        self.assertEqual(self.completion.call_count, 1)
        with patch.object(hosted, "TURNS", 2):
            self.run_replies(*[repeat] * 3, cost=0)
        self.assertEqual(self.completion.call_count, 2)
        with self.assertRaises(clients.SessionError) as raised:
            self.run_replies(repeat, RuntimeError("down"), cost=0.3, usd=5.0)
        self.assertEqual((str(raised.exception), raised.exception.cost), ("down", 0.3))


class Accounts(Case):
    def test_missing_program_names_install_command(self):
        with patch.object(accounts, "claude_program", return_value=str(self.root / "missing")), \
                self.assertRaisesRegex(accounts.AccountError, "claude.ai/install"):
            accounts.start("claude")


if __name__ == "__main__":
    unittest.main()
