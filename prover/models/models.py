"""The models that a run can use, and one session of any of them.

A choice is {"provider": "claude" | "codex" | "litellm", "model", "effort"}.
"""

import contextlib
import importlib
from pathlib import Path

from prover.models.clients import SessionError, files_of, reply_file, seconds_of
from prover.models.endpoints import find, key_of, prices_of
from prover.utils import ROOT, locked, read_json, write_json

MODELS_FILE = ROOT / "models.json"
LIMITS = ("turns", "minutes")  # of a session, which a run may set
EFFORTS = ("low", "medium", "high", "xhigh", "max")
# The first of each is the default; earlier ones stay, since a run started again keeps its model.
CLAUDE = {
    "claude-opus-5-6": ("Opus 5.6", EFFORTS),
    "claude-sonnet-5-6": ("Sonnet 5.6", EFFORTS),
    "claude-haiku-5-5": ("Haiku 5.5", EFFORTS),
    "claude-opus-5-5": ("Opus 5.5", EFFORTS),
    "claude-sonnet-5-5": ("Sonnet 5.5", EFFORTS),
    "claude-haiku-4-5-20251001": ("Haiku 4.5", ()),
}
CODEX = {
    "gpt-6.2-sol": ("GPT-6.2 Sol", EFFORTS),
    "gpt-6.2-astra": ("GPT-6.2 Astra", EFFORTS),
    "gpt-6.1-terra": ("GPT-6.1 Terra", EFFORTS),
    "gpt-6.1-sol": ("GPT-6.1 Sol", EFFORTS),
    "gpt-6-astra": ("GPT-6 Astra", EFFORTS),
}


def stored() -> list[dict]:
    """The entries of models.json; ValueError if a person has to repair it."""
    if not MODELS_FILE.is_file():
        return []
    try:
        entries = read_json(MODELS_FILE)
        assert all(isinstance(e["name"], str) and isinstance(e["model"], str)
                   and isinstance(e.get("api_base", ""), str) for e in entries)
        return entries
    except (ValueError, TypeError, KeyError, AssertionError):
        raise ValueError(f"{MODELS_FILE.name} is damaged, so the added models are missing; repair or delete it") from None


def hosted_models() -> list[dict]:
    try:
        return stored()
    except ValueError:  # the other models stay available
        return []


def entry_of(name: str) -> dict:
    if entry := next((m for m in hosted_models() if m["name"] == name), None):
        return entry
    raise ValueError(f"the model {name} is no longer configured")


def described(choice: dict) -> dict:
    """What the log of a run records of its model: for one of another provider also its LiteLLM name and address."""
    entry = next((m for m in hosted_models() if choice["provider"] == "litellm" and m["name"] == choice["model"]), {})
    return choice | {k: entry[k] for k in ("api_base", "input_price", "output_price", "max_tokens", "context") if k in entry} \
        | ({"litellm_model": entry["model"]} if entry else {})  # fmt: skip


def kept_key(name: str, address: str) -> dict:
    """The fields of the key of a stored model, which serves its own address alone."""
    entry = entry_of(name)
    return {k: entry[k] for k in ("api_key", "api_key_env") if k in entry and entry.get("api_base", "") == address}


def find_models(address: str, key: str, name: str) -> dict:
    """The models at an address, as `endpoints.find` gives them, with the key that the model `name` has there."""
    return find(address, key or (key_of(kept_key(name, address)) if name else ""))


def add_model(entry: dict, replace: bool = False) -> None:
    """Stores a model of another provider once it passes the test of `hosted.probe`; ValueError otherwise. With
    `replace`, it takes the place of the model of its name, whose key it keeps for the same address."""
    entry = {k: v.strip() if isinstance(v, str) else v for k, v in entry.items()}
    entry = {k: v for k, v in entry.items() if v not in ("", None)}
    if not entry.get("name") or not entry.get("model"):
        raise ValueError("a model needs a name and a model")
    lock = MODELS_FILE.with_name(".models.lock")

    def entries() -> dict[str, dict]:
        named = {m["name"]: m for m in stored()}
        if not replace and entry["name"] in named:
            raise ValueError(f"a model named {entry['name']!r} exists")
        return named

    entries()
    if replace:
        kept = kept_key(entry["name"], entry.get("api_base", ""))
        entry = entry if "api_key" in entry else entry | kept
    if entry.get("api_base"):  # completed, and with the context that the server tells
        with contextlib.suppress(ValueError):  # a server need not list its models, and the test names other faults
            found = find(entry["api_base"], key_of(entry))
            entry["api_base"] = found["api_base"]
            if context := found["models"].get(entry["model"].split("/", 1)[-1]):
                entry["context"] = context
    test_model(entry)  # without the lock, since a silent server may take minutes
    with locked(lock):
        named = entries() | {entry["name"]: entry}
        write_json(MODELS_FILE, list(named.values()), mode=0o600)  # it may hold API keys


def test_model(entry: dict) -> None:
    from prover.models.hosted import probe  # litellm takes seconds to import

    probe(entry)


def remove_model(name: str) -> None:
    with locked(MODELS_FILE.with_name(".models.lock")):
        write_json(MODELS_FILE, [m for m in stored() if m["name"] != name], mode=0o600)


def catalog() -> dict:
    listed = lambda table: [{"model": m, "label": label, "efforts": list(e)} for m, (label, e) in table.items()]
    try:
        added, problem = stored(), ""
    except ValueError as error:
        added, problem = [], str(error)
    return {"claude": listed(CLAUDE), "codex": listed(CODEX), "problem": problem,
            "litellm": [{"model": m["name"], "label": m["name"], "efforts": [], "free": prices_of(m) == [0, 0],
                         "entry": {k: v for k, v in m.items() if not k.startswith("api_key")}}
                        for m in added]}  # fmt: skip


def validate(choice: dict) -> dict:
    """The choice with every key set; ValueError if it names no available model."""
    provider, model, effort = choice.get("provider"), choice.get("model"), choice.get("effort") or ""
    offered = catalog().get(provider, []) if provider in ("claude", "codex", "litellm") else []
    found = next((m for m in offered if m["model"] == model), None)
    if not found:
        raise ValueError(f"unknown model {model!r} of {provider!r}")
    if effort and effort not in found["efforts"]:
        raise ValueError(f"{model} takes no effort {effort!r}")
    return {"provider": provider, "model": model, "effort": effort}


def session(choice: dict, prompt: str, folder: Path, usd: float, tools: dict | None = None) -> tuple[str, float, str]:
    """One session in `folder`, of at most `usd`, with the tools `Tools(folder, **tools)`, or none. The choice may
    also limit its `turns` and `minutes`. Returns its text, which is the report.md of its folder if it wrote one,
    else its last message; its cost; and the limit that ended it, `spending`, `turns`, `time`,
    `context`, `faults`, or ""."""
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    tools, given = None if tools is None else {"folder": folder} | tools, files_of(folder)
    try:
        if choice["provider"] in ("claude", "codex"):
            client = importlib.import_module(f"prover.models.{choice['provider']}")  # its SDK, imported only when used
            text, cost, limit = getattr(client, f"{choice['provider']}_session")(choice, prompt, folder, usd, tools)
        else:
            from prover.models.hosted import hosted_session  # litellm takes seconds to import

            entry = entry_of(choice["model"])
            text, cost, limit = hosted_session(entry | {k: choice.get(k) for k in LIMITS}, prompt, folder, usd, tools)
    finally:
        reply_file(folder).unlink(missing_ok=True)
        for path in folder.rglob("*"):  # a link that a script made could lead the program outside
            if path.is_symlink():
                path.unlink()
    report = folder / "report.md"
    written = report.read_text() if report.is_file() else ""
    if not (written.strip() or text.strip()) and files_of(folder) == given and limit in ("", "time"):
        raise SessionError(f"it took more than {seconds_of(choice):.0f} s" if limit else "the session ended without a reply", cost)
    return written if written.strip() else text, cost, limit
