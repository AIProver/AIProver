"""AIProver v2 web server: submit a statement, watch, stop, skip, and resume its run.

There is no authentication, so only the local machine may address it.
"""

import contextlib
import threading

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from prover.models import accounts
from prover.server import lifecycle, runs, settings
from prover.utils import ROOT, WEB


@contextlib.asynccontextmanager
async def lifespan(_):
    threading.Thread(target=lifecycle.sweep, daemon=True).start()
    yield


app = FastAPI(title="AIProver v2", lifespan=lifespan)
# Starlette compares the host without its port.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
app.mount("/static", StaticFiles(directory=WEB))
app.mount("/vendor", StaticFiles(directory=ROOT / "node_modules", check_dir=False))  # absent before ./setup
app.include_router(settings.router)
app.include_router(runs.router)


@app.middleware("http")
async def guard(request, call_next):
    """Refuses a change requested by another web site, since a page that the browser shows may send requests to
    this address, and a request larger than the context files allow before its body is read."""
    origin = request.headers.get("origin")
    if request.method not in ("GET", "HEAD") and origin and origin != f"{request.url.scheme}://{request.headers.get('host')}":
        return JSONResponse({"detail": "requests from other sites are refused"}, status_code=403)
    if int(request.headers.get("content-length") or 0) > runs.CONTEXT_BYTES + 2**20:
        return JSONResponse({"detail": f"the files exceed {runs.CONTEXT_BYTES / 2**30:g} GB"}, status_code=413)
    return await call_next(request)


@app.exception_handler(FileNotFoundError)
def run_deleted(request, error):  # a run deleted while a request on it was answered
    return JSONResponse({"detail": "no such run"}, status_code=404)


@app.exception_handler(accounts.AccountError)
def account_failed(request, error):
    return JSONResponse({"detail": str(error)}, status_code=400)


PAGES = {"/": "landing.html", "/runs": "index.html", "/guide": "guide.html"}
# The page of the runs shows text of models, so it loads and contacts nothing but this server and runs no inline script.
POLICY = {"Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'"}


@app.get("/")
@app.get("/runs")
@app.get("/guide")
def page(request: Request):
    path = request.url.path
    return FileResponse(WEB / PAGES[path], headers=POLICY if path == "/runs" else None)
