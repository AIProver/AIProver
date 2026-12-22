"""Sessions of any other model, through the LiteLLM library (https://github.com/BerriAI/litellm).

The loop ends at the spending limit where the price of the model is known, and always at TURNS.
"""

import contextlib
import inspect
import json
import os
from pathlib import Path

import litellm

litellm.telemetry = False
litellm.suppress_debug_info = True

from clients import SessionError
from tools import Tools

TURNS = 200


def schema(function) -> dict:
    """The tool definition of a function from its signature and docstring."""
    parameters = inspect.signature(function).parameters
    types = {int: "integer", float: "number", bool: "boolean"}
    properties = {n: {"type": types.get(p.annotation, "string")} for n, p in parameters.items()}
    required = [n for n, p in parameters.items() if p.default is p.empty]
    return {"type": "function", "function": {"name": function.__name__, "description": inspect.getdoc(function),
            "parameters": {"type": "object", "properties": properties, "required": required}}}  # fmt: skip


def reply(entry: dict, messages: list, tools: list | None = None):
    """One reply of the model of `entry`, with its key from the entry or from the variable it names."""
    key = entry.get("api_key") or os.environ.get(entry.get("api_key_env", ""))
    # LiteLLM would otherwise send the key of the environment's provider to a server without one.
    options = {"api_base": entry.get("api_base"), "api_key": key or ("none" if entry.get("api_base") else None)}
    return litellm.completion(model=entry["model"], messages=messages, tools=tools or None, **options)


def call_tool(functions: dict, call) -> str:
    """The result of a tool call, or its error; invalid arguments become `{}`, which the provider accepts."""
    try:
        arguments = json.loads(call.function.arguments or "{}")
        if not isinstance(arguments, dict):
            raise ValueError
    except ValueError:
        call.function.arguments = "{}"
        return "error: the arguments are not a JSON object"
    function = functions.get(call.function.name)
    try:
        return str(function(**arguments)) if function else f"error: unknown tool {call.function.name}"
    except Exception as error:
        return f"error: {error}"


def hosted_session(entry: dict, prompt: str, folder: Path, usd: float, tools: dict | None) -> tuple[str, float]:
    functions = {f.__name__: f for f in Tools(**tools).functions()} if tools is not None else {}
    schemas = [schema(f) for f in functions.values()]
    messages, cost, text = [{"role": "user", "content": prompt}], 0.0, ""
    with open(folder / "events.jsonl", "w") as events:
        record = lambda message: events.write(json.dumps(message, default=str) + "\n")
        record(messages[0])
        for _ in range(TURNS):
            try:
                answer = reply(entry, messages, schemas)
            except Exception as error:
                raise SessionError(str(error), cost) from error
            with contextlib.suppress(Exception):  # the price of this model may be unknown
                cost += litellm.completion_cost(completion_response=answer)
            message = answer.choices[0].message
            text = message.content or text
            record(message.model_dump())
            messages.append(message)
            if not message.tool_calls or cost >= usd:
                break
            for call in message.tool_calls:
                messages.append({"role": "tool", "tool_call_id": call.id, "content": call_tool(functions, call)})
                record(messages[-1])
    return text, cost
