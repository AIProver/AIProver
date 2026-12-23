"""Sessions of Claude, through Anthropic's Claude Agent SDK (https://github.com/anthropics/claude-agent-sdk-python),
which brings its own `claude` program and runs it under the user's subscription or key with a spending limit.
The session reaches the tools of tools.py, and no tool of its own, over the Model Context Protocol.
"""

import dataclasses
import json
import os
from pathlib import Path

import anyio
import claude_agent_sdk
from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    StreamEvent,
    TextBlock,
)

from prover.models.clients import (
    SERVER_ENV,
    TOOL_SECONDS,
    Progress,
    SessionError,
    hidden_env,
    seconds_of,
    tool_server,
)

PROGRAM = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"
# The waits for tools, and no notes of other work in a session.
SETTINGS = {"MCP_TOOL_TIMEOUT": str(TOOL_SECONDS * 1000), "MCP_TIMEOUT": "120000", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}


def options(choice: dict, folder: Path, usd: float, tools: dict | None) -> ClaudeAgentOptions:
    """No tool of Claude's own, no settings or sessions on disk, and the credentials of other providers hidden."""
    env = {k: os.environ[k] for k in SERVER_ENV if k in os.environ}
    servers = {} if tools is None else {"lab": tool_server(tools) | {"env": env}}
    return ClaudeAgentOptions(
        model=choice["model"], effort=choice["effort"] or None, max_budget_usd=round(usd, 4), cwd=str(folder),
        max_turns=choice.get("turns"),
        tools=[], allowed_tools=["mcp__lab"] if servers else [], mcp_servers=servers, strict_mcp_config=True,
        setting_sources=[], permission_mode="dontAsk", system_prompt={"type": "preset", "preset": "claude_code"},
        extra_args={"no-session-persistence": None}, env=hidden_env("claude") | SETTINGS,
        include_partial_messages=True,
        cli_path=PROGRAM if PROGRAM.exists() else None,
    )  # fmt: skip


def claude_session(choice: dict, prompt: str, folder: Path, usd: float, tools: dict | None) -> tuple[str, float, str]:
    """At a limit, the last text so far is the reply."""
    settings, said, final, progress = options(choice, folder, usd, tools), [], None, Progress(folder)

    async def converse(log):
        nonlocal final
        with anyio.fail_after(seconds_of(choice)):
            async for message in claude_agent_sdk.query(prompt=prompt, options=settings):
                if isinstance(message, StreamEvent):  # a piece of the reply, which follows whole
                    delta = message.event.get("delta") or {}
                    progress.add(delta.get("text") or delta.get("thinking") or delta.get("partial_json") or "")
                    continue
                progress.end()
                log.write(json.dumps({"type": type(message).__name__} | dataclasses.asdict(message), default=str) + "\n")
                log.flush()
                if isinstance(message, AssistantMessage):
                    said.extend(block.text for block in message.content if isinstance(block, TextBlock))
                elif isinstance(message, ResultMessage):
                    final = message

    try:
        with open(folder / "events.jsonl", "w") as log:
            anyio.run(converse, log)
    except TimeoutError:
        return (said[-1] if said else ""), usd, "time"  # its cost is unknown, so the limit of the stage counts all it was given
    except claude_agent_sdk.ClaudeSDKError as error:
        if final is None:  # otherwise the program only repeats, by its exit code, the failure that its result tells
            raise SessionError(str(error)[-2000:]) from None
    if final is None:
        raise SessionError("claude gave no result")
    cost = float(final.total_cost_usd or 0.0)
    if limit := {"error_max_budget_usd": "spending", "error_max_turns": "turns"}.get(final.subtype):
        return (said[-1] if said else ""), cost, limit
    if final.is_error:
        raise SessionError(str(final.result or "; ".join(final.errors or []) or final.subtype), cost)
    return final.result or "", cost, ""
