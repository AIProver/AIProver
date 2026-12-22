"""The models that a run can use, and one session of any of them.

A choice is {"provider": "claude" | "codex" | "litellm", "model", "effort"}.
"""

import importlib
from pathlib import Path

from clients import SessionError
from utils import ROOT, locked, read_json, write_json

MODELS_FILE = ROOT / "models.json"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
CLAUDE = {
    "claude-opus-5-5": ("Opus 5.5", EFFORTS),
    "claude-sonnet-5-5": ("Sonnet 5.5", EFFORTS),
    "claude-haiku-4-5-20251001": ("Haiku 4.5", ()),
}
CODEX = {
    "gpt-6.1-sol": ("GPT-6.1 Sol", EFFORTS),
    "gpt-6-astra": ("GPT-6 Astra", EFFORTS),
    "gpt-6.1-terra": ("GPT-6.1 Terra", EFFORTS),
}


def hosted_models() -> list[dict]:
    return read_json(MODELS_FILE) if MODELS_FILE.is_file() else []


def add_model(entry: dict) -> None:
    """Stores a model of another provider once one reply of it arrives; ValueError otherwise."""
    entry = {k: v.strip() for k, v in entry.items() if v and v.strip()}
    if not entry.get("name") or not entry.get("model"):
        raise ValueError("a model needs a name and a LiteLLM model")
    from hosted import reply  # litellm takes seconds to import

    with locked(MODELS_FILE.with_name(".models.lock")):
        existing = hosted_models()
        if any(m["name"] == entry["name"] for m in existing):
            raise ValueError(f"a model named {entry['name']!r} exists")
        try:
            reply(entry, [{"role": "user", "content": "Reply with OK."}])
        except Exception as error:
            raise ValueError(f"the model did not reply: {error}") from error
        write_json(MODELS_FILE, [*existing, entry], mode=0o600)  # it may hold API keys


def remove_model(name: str) -> None:
    with locked(MODELS_FILE.with_name(".models.lock")):
        write_json(MODELS_FILE, [m for m in hosted_models() if m["name"] != name], mode=0o600)


def catalog() -> dict:
    listed = lambda table: [{"model": m, "label": label, "efforts": list(e)} for m, (label, e) in table.items()]
    return {"claude": listed(CLAUDE), "codex": listed(CODEX),
            "litellm": [{"model": m["name"], "label": m["name"], "efforts": []} for m in hosted_models()]}  # fmt: skip


def validate(choice: dict) -> dict:
    """The choice with every key set; ValueError if it names no available model."""
    provider, model, effort = choice.get("provider"), choice.get("model"), choice.get("effort") or ""
    found = next((m for m in catalog().get(provider, []) if m["model"] == model), None)
    if not found:
        raise ValueError(f"unknown model {model!r} of {provider!r}")
    if effort and effort not in found["efforts"]:
        raise ValueError(f"{model} takes no effort {effort!r}")
    return {"provider": provider, "model": model, "effort": effort}


def session(choice: dict, prompt: str, folder: Path, usd: float, tools: dict | None = None) -> tuple[str, float]:
    """One session in `folder`, of at most `usd`, with the tools `Tools(folder, **tools)`, or none;
    returns its text, which is the report.md of its folder if it wrote one, else its last message,
    and its cost."""
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    tools = None if tools is None else {"folder": folder} | tools
    if choice["provider"] in ("claude", "codex"):
        client = importlib.import_module(choice["provider"])  # its SDK, imported only when used
        text, cost = getattr(client, f"{choice['provider']}_session")(choice, prompt, folder, usd, tools)
    else:
        from hosted import hosted_session  # litellm takes seconds to import

        entry = next((m for m in hosted_models() if m["name"] == choice["model"]), None)
        if entry is None:
            raise SessionError(f"the model {choice['model']} is no longer configured", 0.0)
        text, cost = hosted_session(entry, prompt, folder, usd, tools)
    report = folder / "report.md"
    written = report.read_text() if report.is_file() else ""
    return written if written.strip() else text, cost
