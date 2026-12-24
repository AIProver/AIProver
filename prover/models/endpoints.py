"""The addresses of model servers that speak the OpenAI protocol, such as Ollama, LM Studio, and vLLM."""

import http.client
import ipaddress
import json
import os
import urllib.error
import urllib.request
from urllib.parse import urlsplit

SECONDS = 10


def is_local(address: str) -> bool:
    """Whether the address names this computer or its network, where a model costs nothing per token."""
    host = ""
    try:
        host = urlsplit(address if "://" in address else f"//{address}").hostname or ""
        return not ipaddress.ip_address(host).is_global
    except ValueError:  # a name instead of a number, or no address
        return bool(host) and ("." not in host or host.endswith((".local", ".lan", ".localhost")))


def key_of(entry: dict) -> str:
    """The API key of a model, from its entry or from the variable that the entry names."""
    return entry.get("api_key") or os.environ.get(entry.get("api_key_env", ""), "")


def prices_of(entry: dict) -> list[float] | None:
    """The prices of input and output that the entry of a model gives, or none for a local model; None if unknown."""
    prices = [entry.get("input_price"), entry.get("output_price")]
    return [p or 0 for p in prices] if prices != [None, None] or is_local(entry.get("api_base", "")) else None


def listed(base: str, key: str) -> dict[str, int | None]:
    """The models that the server at `base` lists, and the tokens that the context of each holds, if it tells them, as
    vLLM, OpenRouter, and llama.cpp do."""
    headers = {"User-Agent": "AIProver-v2"} | ({"Authorization": f"Bearer {key}"} if key else {})
    with urllib.request.urlopen(urllib.request.Request(f"{base}/models", headers=headers), timeout=SECONDS) as reply:
        return {m["id"]: m.get("max_model_len") or m.get("context_length") or (m.get("meta") or {}).get("n_ctx")
                for m in json.load(reply)["data"]}  # fmt: skip


def find(address: str, key: str = "") -> dict:
    """The models that a server lists, as in `listed`, and its address in the form that sessions use. The scheme and `/v1` may be
    left out of `address`; ValueError with the reason if no server lists models there."""
    base = address.strip().rstrip("/")
    for ending in ("/chat/completions", "/completions", "/models"):
        base = base.removesuffix(ending)
    if "://" not in base:
        base = ("http://" if is_local(base) else "https://") + base
    if not base.startswith(("http://", "https://")) or not urlsplit(base).hostname:
        raise ValueError("the address should look like http://localhost:8000")
    reason = "it lists no models"
    for candidate in [base] if base.endswith("/v1") else [f"{base}/v1", base]:
        try:
            return {"api_base": candidate, "models": listed(candidate, key)}
        except urllib.error.HTTPError as error:
            if error.code in (401, 403):
                raise ValueError("the server requires a valid API key") from None
        except OSError as error:  # nothing answers, so another path would not either
            raise ValueError(f"no server answers at {base}: {getattr(error, 'reason', error)}") from None
        except (ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):
            reason = "its answer is not a list of models"
    raise ValueError(f"a server answers at {base}, but {reason}")
