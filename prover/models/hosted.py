"""Sessions of any other model, through the LiteLLM library (https://github.com/BerriAI/litellm).

The loop ends at a limit of spending, turns, or time, shortly before which the model is told to write its results. A
reply that is cut off or a tool call that cannot be read is explained to the model; a model that goes on so is a
SessionError, so that its fault is never mistaken for a mathematical result.
"""

import contextlib
import inspect
import json
import logging
import re
import secrets
import time
import warnings
from pathlib import Path

import httpx
import litellm
from litellm.exceptions import MidStreamFallbackError

from prover.models.clients import Progress, SessionError, files_of, seconds_of
from prover.models.endpoints import is_local, key_of, prices_of
from prover.tools.tools import Tools
from prover.utils import log

litellm.telemetry = False
litellm.suppress_debug_info = True
logging.getLogger("LiteLLM").setLevel(logging.ERROR)
warnings.filterwarnings("ignore", module="pydantic")  # LiteLLM's own objects warn whenever they are written

TURNS = 200  # replies of a session, unless its run sets another limit
NEAR = 0.8  # of a limit, from which on the model is told to finish
CONTEXT = 128_000  # tokens, of a model whose entry does not tell them
LOCAL_CONTEXT = 16_000  # the same on this network, where a server may silently drop what exceeds its context
FULL = 0.6  # of the context, from which on old tool results are cut
RECENT = 4  # messages whose tool results stay whole then
REPLY_SECONDS = 1200  # for one reply, since a local model may think for minutes
BROKEN_CALLS = 5  # replies or tool calls in a row that are cut off or cannot be read
NOT_JSON = "error: the arguments are not a JSON object"
CALL_AS_TEXT = re.compile(r"<tool_call>|<function=|\[TOOL_CALLS\]|<\|python_tag\|>")
THOUGHTS = re.compile(r"<think>.*?</think>", re.S)
AS_TEXT = "the model writes its tool calls as text, which its server does not read as calls"
UNREAD = "Your last message holds a tool call as text, which was not carried out. Call the tool through the tool interface."
CUT_OFF = "the reply was cut off at the limit of its tokens; allow longer replies or a larger context"
CUT_CALL = ("error: your reply was cut off at the limit of its tokens, so this call was not carried out. Think more briefly, and "
            "write a long file in parts: first `write_file` with its beginning, then `write_file` with `append` for each further part.")
CUT_TEXT = "Your last reply was cut off at the limit of its tokens and is lost. Give the whole answer again, more briefly."
IN_PARTS = " Write a long text to its file in parts instead, with `write_file` and its option `append`."
NOTICE = "\n\n[This session is near its limit. Write each file that you were asked for now, with what you have, and then end.]"
LAST = "\n\n[Only one reply is left to you. Use it to write the file that you were asked for, with what you have.]"
CUT = "\n[the rest was removed, since the context of the model is full; the tool gives it again]"
FORGOTTEN = ("\n\n[Your earlier messages of this session were removed, since the context of the model is full. The files that you "
             "wrote are still in the working folder. Continue from them, and write the file that you were asked for soon.]")
KEPT = 500  # characters of a tool result that is cut
PROBE_SECONDS = 180
PROBE_LINES = 700  # about 8000 tokens, which the prompts and results of a session easily reach


def schema(function) -> dict:
    """The tool definition of a function from its signature and docstring."""
    parameters = inspect.signature(function).parameters
    types = {int: "integer", float: "number", bool: "boolean"}
    properties = {n: {"type": types.get(p.annotation, "string")} for n, p in parameters.items()}
    required = [n for n, p in parameters.items() if p.default is p.empty]
    return {"type": "function", "function": {"name": function.__name__, "description": inspect.getdoc(function),
            "parameters": {"type": "object", "properties": properties, "required": required}}}  # fmt: skip


def reply(entry: dict, messages: list, tools: list | None = None, progress=lambda piece: None, **options):
    """One reply of the model of `entry`, with its key from the entry or from the variable it names. It arrives in
    pieces, each of which `progress` receives."""
    key = key_of(entry) or None
    # LiteLLM would otherwise send the key of the environment's provider to a server without one.
    options = {"timeout": REPLY_SECONDS, "max_tokens": entry.get("max_tokens"), "api_base": entry.get("api_base"),
               "api_key": key or ("none" if entry.get("api_base") else None)} | options  # fmt: skip
    chunks, deadline = [], time.monotonic() + options["timeout"]
    wait = options["timeout"] / (options.get("max_retries", 2) + 1)  # for a silent server, which LiteLLM asks three times
    # Without a count of the server, LiteLLM estimates the tokens of a reply in pieces.
    for chunk in litellm.completion(model=entry["model"], messages=messages, tools=tools or None, stream=True,
                                    stream_options={"include_usage": True}, drop_params=True, **options | {"timeout": wait}):  # fmt: skip
        if time.monotonic() > deadline:
            raise TimeoutError(f"a reply took more than {options['timeout']} s")
        chunks.append(chunk)
        if chunk.choices:
            delta = chunk.choices[0].delta
            progress((getattr(delta, "reasoning_content", None) or "") + (delta.content or "")
                     + "".join(call.function.arguments or "" for call in delta.tool_calls or []))  # fmt: skip
    answer = litellm.stream_chunk_builder(chunks, messages=messages)
    if not (answer and answer.choices):
        raise ValueError("the server sent a reply without content")
    return answer


def disconnected(error: BaseException | None) -> bool:
    """Whether a server could not be reached or broke off its reply, which LiteLLM reports by several types of error."""
    while error and not isinstance(error, (httpx.TransportError, MidStreamFallbackError)):
        error = error.__cause__ or error.__context__
    return error is not None


def cost_of(entry: dict, answer) -> float:
    """The cost of a reply in US dollars, by the prices of the entry (per million tokens) or else those that LiteLLM
    knows. A model on this computer or its network is free unless the entry gives a price."""
    if not (prices := prices_of(entry)):
        with contextlib.suppress(Exception):  # LiteLLM raises for some unknown models and gives 0 for others
            if cost := litellm.completion_cost(completion_response=answer):
                return cost
        raise SessionError(f"no price is known for {entry['model']}, so the spending limit cannot apply; "
                           "add the model with its prices, or with 0 if it is free")  # fmt: skip
    used = answer.usage.prompt_tokens, answer.usage.completion_tokens
    return sum(count * price for count, price in zip(used, prices)) / 1e6


def shorten(messages: list) -> bool:
    """Cut the older half of the long tool results, for a model whose context is full; False if none is left."""
    long = [m for m in messages if isinstance(m, dict) and m["role"] == "tool" and len(m["content"]) > KEPT + len(CUT)]
    for message in long[: (len(long) + 1) // 2]:
        message["content"] = message["content"][:KEPT] + CUT
    return bool(long)


def forget(messages: list) -> bool:
    """Remove the older half of the replies, each with the results of its calls, for a model whose context is full, and
    tell so in the prompt; False if only one reply is left."""
    replies = [i for i, message in enumerate(messages) if message["role"] == "assistant"]
    if len(replies) < 2:
        return False
    del messages[1 : replies[len(replies) // 2]]
    messages[0]["content"] = messages[0]["content"].removesuffix(FORGOTTEN) + FORGOTTEN
    return True


def call_tool(functions: dict, call) -> tuple[str, bool]:
    """The result of a tool call, or its error, and whether the call could be read; invalid arguments become `{}`, which the provider accepts."""
    try:
        arguments = json.loads(call.function.arguments or "{}")
        if not isinstance(arguments, dict):
            raise ValueError
    except ValueError:
        call.function.arguments = "{}"
        return NOT_JSON, False
    function = functions.get(call.function.name)
    if not function:
        return f"error: unknown tool {call.function.name}", False
    try:
        inspect.signature(function).bind(**arguments)
    except TypeError as error:
        return f"error: the arguments do not fit the tool: {error}", False
    try:
        return str(function(**arguments)), True
    except Exception as error:
        return f"error: {error}", True


def fault(answer, tools: bool) -> str:
    """Why a last reply is no result, or ""."""
    text = THOUGHTS.sub("", answer.choices[0].message.content or "")
    if answer.choices[0].finish_reason == "length":
        return CUT_OFF
    if tools and CALL_AS_TEXT.search(text):
        return AS_TEXT
    return ""


class Session:
    """A session in progress: its messages, what it has used of its limits, and the limit that ended it."""

    def __init__(self, entry: dict, prompt: str, folder: Path, usd: float, functions: dict, events):
        self.entry, self.folder, self.usd, self.functions, self.events = entry, folder, usd, functions, events
        self.schemas = [schema(f) for f in functions.values()]
        self.context = entry.get("context") or (LOCAL_CONTEXT if is_local(entry.get("api_base", "")) else CONTEXT)
        self.turns, self.seconds, self.started = entry.get("turns") or TURNS, seconds_of(entry), time.monotonic()
        self.progress, self.given = Progress(folder), files_of(folder)
        self.messages, self.cost, self.text, self.limit = [], 0.0, "", ""
        self.broken, self.told = 0, False  # unusable replies or calls in a row; whether a notice was given
        self.add({"role": "user", "content": prompt})

    def add(self, message: dict) -> None:
        self.messages.append(message)
        self.events.write(json.dumps(message, default=str) + "\n")

    def stop(self, limit: str, problem: str, cause: Exception | None = None) -> None:
        """End the session at a fault of the model: at `limit` if it wrote files, which then stand, or else by an error."""
        if files_of(self.folder) == self.given:
            raise SessionError(problem, self.cost) from cause
        self.limit = limit

    def ask(self):
        """The next reply, before which a full context is cut; None if the session is over."""
        left = self.seconds - (time.monotonic() - self.started)
        try:
            answer = reply(self.entry, self.messages, self.schemas, self.progress.add, timeout=max(1, min(REPLY_SECONDS, left)))
            self.cost += cost_of(self.entry, answer)
        except litellm.ContextWindowExceededError as error:
            shortened = shorten(self.messages)
            if not shortened:
                if not forget(self.messages):
                    return self.stop("context", "the context of the model is too small for this step; add the model with a larger one", error)
                self.told = False  # the notice may be among the messages removed
            log(self.folder.parent, "context full", step=self.folder.name, removed="tool results" if shortened else "oldest replies")
            return self.ask()
        except Exception as error:
            if isinstance(error, (litellm.Timeout, TimeoutError)) and left < REPLY_SECONDS:  # the session set this limit
                self.limit = "time"
                return None
            text = str(error)
            if self.entry.get("api_base") and disconnected(error):
                text = (f"The model server at {self.entry['api_base']} cannot be reached or broke off its reply. "
                        f"Start it again if it has stopped, and then resume the run.\n\n{error}")  # fmt: skip
            raise SessionError(text, self.cost) from error
        message = answer.choices[0].message
        self.text = THOUGHTS.sub("", message.content or "").strip() or self.text
        self.progress.end()
        self.events.write(json.dumps(message.model_dump(), default=str) + "\n")
        self.messages.append(message)
        return answer

    def notice(self, turn: int, used: float) -> str:
        """What the model is told near a limit, of which it has used the share `used`: once, and before its last reply."""
        notice = LAST if turn == self.turns - 1 else NOTICE if used >= NEAR and not self.told else ""
        self.told = self.told or bool(notice)
        return notice

    def respond(self, answer, problem: str, notice: str) -> str:
        """Explain the `problem` of a reply, or carry out its tool calls; returns the last problem or result."""
        message = answer.choices[0].message
        if problem:
            self.broken += 1
            message.content = message.content or "(cut off)"  # some servers refuse an empty message
            remedy = UNREAD if problem == AS_TEXT else CUT_TEXT + (IN_PARTS if self.functions else "")
            self.add({"role": "user", "content": remedy + notice})
        for call in message.tool_calls or []:
            result, usable = call_tool(self.functions, call)
            problem = result
            if answer.choices[0].finish_reason == "length" and result == NOT_JSON:
                problem, result = CUT_OFF, CUT_CALL
            self.broken = 0 if usable else self.broken + 1
            self.add({"role": "tool", "tool_call_id": call.id,
                      "content": result + (notice if call is message.tool_calls[-1] else "")})  # fmt: skip
        return problem

    def step(self, turn: int) -> bool:
        """One reply and what follows from it; whether the session goes on."""
        if not (answer := self.ask()):
            return False
        calls = answer.choices[0].message.tool_calls
        problem = "" if calls else fault(answer, bool(self.functions))
        if not calls and not problem:
            return False
        used = max(self.cost / self.usd, turn / self.turns, (time.monotonic() - self.started) / self.seconds)
        problem = self.respond(answer, problem, self.notice(turn, used))
        if self.broken >= BROKEN_CALLS:
            self.stop("faults", f"the model's last {self.broken} replies or tool calls could not be used: {problem}")
        elif used >= 1:
            self.limit = "spending" if self.cost >= self.usd else "turns" if turn == self.turns else "time"
        elif answer.usage.prompt_tokens > FULL * self.context:
            shorten(self.messages[:-RECENT])
        return not self.limit


def hosted_session(entry: dict, prompt: str, folder: Path, usd: float, tools: dict | None) -> tuple[str, float, str]:
    functions = {f.__name__: f for f in Tools(**tools).functions()} if tools is not None else {}
    with open(folder / "events.jsonl", "w", buffering=1) as events:  # line by line, since the page follows it
        session = Session(entry, prompt, folder, usd, functions, events)
        turn = 1
        while session.step(turn):  # which ends at the limit of turns at the latest
            turn += 1
    return session.text, session.cost, session.limit


def probe(entry: dict) -> None:
    """Checks that the model answers, calls a tool, reads a long message whole, and has a price; ValueError with the
    reason otherwise."""

    def report_word(word: str) -> str:
        """Report the code word."""
        return "The word is recorded. Reply with OK."

    word = secrets.token_hex(3)
    messages = [{"role": "user", "content": f"The code word is {word}.\n\n" + "The sum of two even numbers is even.\n" * PROBE_LINES
                 + "\nCall the tool `report_word` with the code word from the start of this message."}]  # fmt: skip
    ask = lambda: reply(entry, messages, [schema(report_word)], timeout=PROBE_SECONDS, max_retries=0)
    try:
        answer = ask()
        cost_of(entry, answer)
        message = answer.choices[0].message
        if not message.tool_calls:
            raise ValueError(fault(answer, True) or ("it replied but called no tool, which every run needs" if message.content
                                                     else "its reply was empty"))  # fmt: skip
        messages.append(message)
        for call in message.tool_calls:
            result, usable = call_tool({"report_word": report_word}, call)
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
        if not usable:
            raise ValueError(f"its tool call could not be read: {result}")
        if word not in message.tool_calls[0].function.arguments:
            raise ValueError("it did not read a message of about 8000 tokens to the start; give it a larger context")
        last = ask().choices[0].message
        if not (last.content or last.tool_calls):
            raise ValueError("its reply to the result of a tool was empty")
    except (SessionError, ValueError) as error:
        raise ValueError(str(error)) from None
    except litellm.ContextWindowExceededError:
        raise ValueError("its context is smaller than about 8000 tokens; give it a larger one") from None
    except (litellm.Timeout, TimeoutError):
        raise ValueError(f"it did not reply within {PROBE_SECONDS} s") from None
    except litellm.AuthenticationError:
        raise ValueError("the server refused the API key") from None
    except litellm.NotFoundError:
        raise ValueError(f"the server has no model {entry['model'].split('/', 1)[-1]!r}") from None
    except Exception as error:
        raise ValueError(f"the request failed: {error}") from None
