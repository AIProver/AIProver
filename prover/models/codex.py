"""Sessions of Codex, through its official SDK (https://github.com/openai/codex/tree/main/sdk/python),
which installs the program, signs in to ChatGPT, and reports the tokens of every reply."""

import json
import threading
from pathlib import Path

from openai_codex import ApprovalMode, Codex, CodexConfig, Sandbox

from prover.models.clients import (
    SERVER_ENV,
    TOOL_SECONDS,
    Progress,
    SessionError,
    hidden_env,
    seconds_of,
    tool_server,
)

# The features that give the model a tool of its own.
DISABLED_FEATURES = (
    "shell_tool", "unified_exec", "apps", "plugins", "plugin_discovery_prefetch", "remote_plugin", "collaboration_modes",
    "goals", "image_generation", "view_image", "hooks", "skill_search", "skill_mcp_dependency_install", "sleep_tool",
    "tool_suggest", "browser_use", "browser_use_external", "browser_use_full_cdp_access", "computer_use",
    "in_app_browser")  # fmt: skip


def connect(folder: Path | None = None, overrides: tuple[str, ...] = ()) -> Codex:
    """The program, without the credentials of other providers; it ends with the `with` block, or with this process."""
    return Codex(CodexConfig(cwd=str(folder) if folder else None, env=hidden_env("codex"), config_overrides=overrides))


def price_of(model: str):
    """The price in USD of a count of tokens at the rates of the API, or None if the model has none."""
    import litellm  # takes seconds to import

    rates = litellm.model_cost.get(model, {})
    if "input_cost_per_token" not in rates:
        return None
    fresh, output = rates["input_cost_per_token"], rates["output_cost_per_token"]
    cached = rates.get("cache_read_input_token_cost", fresh)
    # The input tokens include the cached ones.
    return lambda used: ((used.input_tokens - used.cached_input_tokens) * fresh + used.cached_input_tokens * cached
                         + used.output_tokens * output)  # fmt: skip


def codex_session(choice: dict, prompt: str, folder: Path, usd: float, tools: dict | None) -> tuple[str, float, str]:
    """The session is interrupted at a limit. The one of its spending applies only to a model of known price; the cost
    of another is 0. Its turns are its tool calls."""
    # A sub-agent would spend outside the count of this thread.
    settings = {"web_search": "disabled", "agents": {"enabled": False}}
    if choice["effort"]:
        settings["model_reasoning_effort"] = choice["effort"]
    if tools is not None:
        settings["mcp_servers"] = {"lab": tool_server(tools) | {"env_vars": list(SERVER_ENV),
            "default_tools_approval_mode": "approve", "tool_timeout_sec": TOOL_SECONDS}}  # fmt: skip
    price, text, cost, error, progress = price_of(choice["model"]), "", 0.0, None, Progress(folder)
    limits, calls = [], 0
    try:
        with (open(folder / "events.jsonl", "w", buffering=1) as log,
              connect(folder, tuple(f"features.{name}=false" for name in DISABLED_FEATURES)) as codex):  # fmt: skip
            thread = codex.thread_start(approval_mode=ApprovalMode.deny_all, sandbox=Sandbox.read_only, cwd=str(folder),
                                        ephemeral=True, model=choice["model"], config=settings)  # fmt: skip
            turn = thread.turn(prompt)
            
            def stop(limit: str) -> None:
                limits.append(limit)
                turn.interrupt()

            timer = threading.Timer(seconds_of(choice), stop, ["time"])
            timer.start()
            try:
                for event in turn.stream():
                    if event.method.lower().endswith("delta"):  # a piece of an item, which follows whole
                        progress.add(getattr(event.payload, "delta", ""))
                    elif event.method == "item/completed":
                        progress.end()
                        item = event.payload.item.root
                        log.write(json.dumps(item.model_dump(mode="json")) + "\n")
                        text = item.text if item.type == "agentMessage" else text
                        calls += item.type == "mcpToolCall"
                        if calls == choice.get("turns") and item.type == "mcpToolCall":
                            stop("turns")
                    elif event.method == "thread/tokenUsage/updated" and price:
                        cost = price(event.payload.token_usage.total)
                        if cost >= usd:
                            stop("spending")
                    elif event.method == "turn/completed":
                        error = event.payload.turn.error
            finally:
                timer.cancel()
    except Exception as failure:
        raise SessionError(str(failure), cost) from failure
    if error or not (text or limits):
        raise SessionError(error.message if error else "codex gave no reply", cost)
    return text, cost, limits[0] if limits else ""
