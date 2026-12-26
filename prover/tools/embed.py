"""Embedding search of declarations, from the prebuilt indexes of the dataset LoganLuna/aiprover-mathlib-index.

    python embed.py [release]    downloads the embedding index of a release, by default the pinned one, and the model
    python embed.py --serve      embeds queries on the Unix socket SOCKET until IDLE_SECONDS pass without one

Each revision of the dataset, named after a Lean release, holds `documents.jsonl`, `embeddings.npy` (L2-normalized
float16 vectors of Qwen3-Embedding-0.6B, row i for line i of the documents), and the model. A release keeps in
`.lake/embeddings/` the vectors and the CRC-32 checksums of the full names of their declarations (`names.npy`),
which join them with the keyword index. One service per machine holds the model and embeds queries as AIProver v1
did (aiprover_orchestration/search/embed.py): with its retrieval instruction, by the state of the last token, and
L2-normalized. Each process maps the vectors from disk, so that the page cache shares them.
"""

import contextlib
import json
import os
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path

import numpy as np
import psutil

from prover.utils import LEAN_DIR, locked

DATASET = "https://huggingface.co/datasets/LoganLuna/aiprover-mathlib-index/resolve"
# The commit of each release's revision; every revision holds the same model.
REVISIONS = {"v4.35.0": "e4d5a767726ebf015aa74442022e121421831c32",
             "v4.34.1": "9e67641f0d18b77c9887015208acb12d425d6852",
             "v4.23.0": "621237e1e7e6b45df5efaba3bb6d2ae123f20291"}  # fmt: skip
MODEL_REVISION = REVISIONS["v4.35.0"]
MODEL_FILES = ("config.json", "model.safetensors", "tokenizer.json", "tokenizer_config.json", "vocab.json",
               "merges.txt")
SHARED = LEAN_DIR / ".lake" / "embeddings"  # the model, the socket, and the service's pid and log
MODEL = SHARED / "qwen3-embedding-0.6b"
SOCKET = SHARED / "embed.sock"  # a link to a short path, since the system limits a socket's to about 100 characters
AGENT = "AIProver-v2"
INSTRUCTION = ("Given a mathematical statement, concept or proof goal, retrieve the "
               "Lean 4 Mathlib declarations that state or define it")  # fmt: skip
MAX_TOKENS = 512
THREADS = 4
IDLE_SECONDS = 1800
MEMORY_BYTES = 3 * 2**30  # the service ends above this resident memory
START_SECONDS = 120
CHUNK = 65536  # rows converted to float32 at once, 256 MB


def folder(project) -> Path:
    return Path(project) / ".lake" / "embeddings"


def fetch(url: str, path: Path) -> None:
    """Download `url` to `path` through `path.part`, which a later call resumes."""
    if path.exists():
        return
    part = path.with_name(path.name + ".part")
    done = part.stat().st_size if part.exists() else 0
    request = urllib.request.Request(url, headers={"User-Agent": AGENT, "Range": f"bytes={done}-"})
    try:
        with urllib.request.urlopen(request, timeout=600) as reply:
            with open(part, "ab" if reply.status == 206 else "wb") as file:  # 206: the server resumes the part
                shutil.copyfileobj(reply, file, 2**20)
    except urllib.error.HTTPError as error:
        if error.code != 416:  # 416: the part is already whole
            raise
    os.replace(part, path)


def download(project, release: str) -> bool:
    """Download the model and the embedding index of `release` into the project; False if the dataset has none."""
    if release not in REVISIONS:
        return False
    MODEL.mkdir(parents=True, exist_ok=True)
    for name in MODEL_FILES:
        fetch(f"{DATASET}/{MODEL_REVISION}/qwen3-embedding-0.6b/{name}", MODEL / name)
    target = folder(project)
    target.mkdir(parents=True, exist_ok=True)
    if not (target / "names.npy").exists():
        fetch(f"{DATASET}/{REVISIONS[release]}/documents.jsonl", target / "documents.jsonl")
        with open(target / "documents.jsonl") as documents:
            names = [zlib.crc32(json.loads(line)["formal_name"].encode()) for line in documents]
        with open(target / "names.npy.tmp", "wb") as file:
            np.save(file, np.array(names, dtype=np.uint32))
        os.replace(target / "names.npy.tmp", target / "names.npy")
        (target / "documents.jsonl").unlink()
    fetch(f"{DATASET}/{REVISIONS[release]}/embeddings.npy", target / "embeddings.npy")
    return True


def embedded(project) -> bool:
    return (folder(project) / "embeddings.npy").exists() and (folder(project) / "names.npy").exists()


def nearest(project, text: str, count: int):
    """The checksums of the names of the `count` declarations of the project nearest to the query by cosine, best
    first, or none without an embedding index or its service. The float16 matrix is converted a chunk at a time."""
    if not embedded(project) or (vector := query_vector(text)) is None:
        return []
    vectors = np.load(folder(project) / "embeddings.npy", mmap_mode="r")
    scores = np.concatenate([vectors[i : i + CHUNK].astype(np.float32) @ vector for i in range(0, len(vectors), CHUNK)])
    return np.load(folder(project) / "names.npy", mmap_mode="r")[np.argsort(-scores)[:count]]


def ask(text: str) -> np.ndarray | None:
    """The vector of a query from the service, or None if it does not answer."""
    try:
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(60)
            connection.connect(os.path.realpath(SOCKET))
            connection.sendall(json.dumps({"text": text}).encode() + b"\n")
            with connection.makefile("rb") as reply:
                return np.array(json.loads(reply.readline()), dtype=np.float32)
    except (OSError, ValueError):
        return None


def query_vector(text: str) -> np.ndarray | None:
    """The vector of a query, starting the service unless one answers; None if it cannot start."""
    if (vector := ask(text)) is not None or not (MODEL / "model.safetensors").exists():
        return vector
    try:
        with locked(SHARED / "embed.lock", START_SECONDS):
            if (vector := ask(text)) is not None:  # another process started the service meanwhile
                return vector
            with open(SHARED / "embed.log", "ab") as log:  # the launcher exits once the service has forked
                subprocess.run([sys.executable, __file__, "--serve"], stdin=subprocess.DEVNULL, stdout=log,
                               stderr=subprocess.STDOUT, start_new_session=True,
                               env=os.environ | {"HF_HUB_OFFLINE": "1"})
            deadline = time.monotonic() + START_SECONDS
            while time.monotonic() < deadline:
                time.sleep(0.5)
                if (vector := ask(text)) is not None or not alive():
                    return vector
    except TimeoutError:
        pass
    return None


def alive() -> bool:
    try:
        return psutil.Process(int((SHARED / "embed.pid").read_text())).status() != psutil.STATUS_ZOMBIE
    except (OSError, ValueError, psutil.Error):
        return False


def remove_socket() -> None:
    """Remove the socket of this or an earlier service with its folder and the link to it."""
    if SOCKET.is_symlink():
        address = Path(os.readlink(SOCKET))
        address.unlink(missing_ok=True)
        with contextlib.suppress(OSError):
            address.parent.rmdir()
    SOCKET.unlink(missing_ok=True)


def serve() -> None:
    """Fork into the background, so that the service belongs to no tool process, load the model, and answer
    queries one at a time until IDLE_SECONDS pass without one or the resident memory exceeds MEMORY_BYTES."""
    if service := os.fork():
        (SHARED / "embed.pid").write_text(str(service))  # before the launcher ends, after which `alive` reads it
        os._exit(0)
    import torch
    from transformers import AutoModel, AutoTokenizer

    torch.set_num_threads(THREADS)
    tokenizer = AutoTokenizer.from_pretrained(MODEL, padding_side="left")
    # bfloat16 halves the memory and the time of float32, with query vectors of cosine 0.9999 to those of float32.
    model = AutoModel.from_pretrained(MODEL, dtype=torch.bfloat16).eval()

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            text = json.loads(self.rfile.readline())["text"]
            batch = tokenizer([f"Instruct: {INSTRUCTION}\nQuery:{text}"], truncation=True, max_length=MAX_TOKENS,
                              return_tensors="pt")  # fmt: skip
            with torch.inference_mode():
                hidden = model(**batch).last_hidden_state[0, -1].float()
            self.wfile.write(json.dumps(torch.nn.functional.normalize(hidden, dim=-1).tolist()).encode() + b"\n")
            self.server.last = time.monotonic()

    remove_socket()
    address = os.path.join(tempfile.mkdtemp(prefix="aiprover-"), "s")  # a folder that only its owner can open
    with socketserver.UnixStreamServer(address, Handler) as server:
        SOCKET.symlink_to(address)
        server.timeout, server.last = 60, time.monotonic()
        while time.monotonic() - server.last < IDLE_SECONDS and psutil.Process().memory_info().rss < MEMORY_BYTES:
            server.handle_request()
    remove_socket()


if __name__ == "__main__":
    if sys.argv[1:] == ["--serve"]:
        serve()
    else:
        from prover.lean import lean

        release = sys.argv[1] if len(sys.argv) > 1 else lean.PINNED
        if not download(lean.lean_dir(release), release):
            sys.exit(f"The dataset has no embedding index of {release}.")
