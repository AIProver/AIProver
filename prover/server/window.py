"""The application: the pages of the server in a native window (https://pywebview.flowrl.com/).

The server runs in this process on a loopback port that the operating system chooses, so that no port is
configured; closing the window ends the server, whereas the runs continue in their own processes. A second
start finds the lock of the first, raises its window, and ends.
"""
import fcntl
import json
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn
import webview

from prover.server import server
from prover.utils import RUNS

LOCK, ADDRESS = RUNS / ".app.lock", RUNS / ".app.json"
RAISE_SECONDS = 60


def serve() -> tuple[uvicorn.Server, threading.Thread, int]:
    """Start the server in a thread on a free loopback port; return it, its thread, and its port once it answers."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    instance = uvicorn.Server(uvicorn.Config(server.app))
    thread = threading.Thread(target=instance.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    while not instance.started:
        if not thread.is_alive():
            raise RuntimeError("the server did not start")
        time.sleep(0.05)
    return instance, thread, listener.getsockname()[1]


def save_download(view, download) -> None:
    """Ask where to save a download, proposing the name given by the server; pywebview's handler calls a method
    of Qt 5 that Qt 6 lacks."""
    from qtpy.QtCore import QStandardPaths
    from qtpy.QtWidgets import QFileDialog

    folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
    path, _ = QFileDialog.getSaveFileName(view, "Save", str(Path(folder) / download.downloadFileName()))
    if path:
        download.setDownloadDirectory(str(Path(path).parent))
        download.setDownloadFileName(Path(path).name)
        download.accept()


def follow_link(page, url, kind, main_frame) -> bool:
    """Open a link to another site in the browser, so that the window keeps its pages."""
    if kind == page.NavigationType.NavigationTypeLinkClicked and url.host() != "127.0.0.1":
        webbrowser.open(url.toString())
        return False
    return True


def window_size(screens) -> tuple[int, int]:
    """Four fifths of the first screen, and at least 1024 by 700 pixels."""
    if not screens:
        return 1280, 860
    return max(1024, screens[0].width * 4 // 5), max(700, screens[0].height * 4 // 5)


def open_window() -> None:
    """Show the landing page in a window until it is closed."""
    instance, thread, port = serve()
    gui = None
    if sys.platform == "linux":  # Qt comes as wheels, whereas WebKitGTK needs packages of the system
        from qtpy.QtWidgets import QApplication
        from webview.platforms import qt

        # The desktop shows the icon of aiprover.desktop for a window with this app id, whereas a window named
        # after Python has none. The setting is static, so it holds for the application that pywebview creates.
        QApplication.setDesktopFileName("aiprover")

        qt.BrowserView.on_download_requested = save_download
        qt.BrowserView.WebPage.acceptNavigationRequest = follow_link
        gui = "qt"
    width, height = window_size(qt.get_screens() if gui else webview.screens)
    window = webview.create_window("AIProver", f"http://127.0.0.1:{port}/", width=width, height=height)

    def raise_window():
        window.restore()
        window.show()

    server.app.add_api_route("/api/window", raise_window, methods=["POST"])
    ADDRESS.write_text(json.dumps({"pid": os.getpid(), "port": port}))
    webview.settings["ALLOW_DOWNLOADS"] = True  # links that open a new window go to the browser by default
    try:
        webview.start(gui=gui, private_mode=False, storage_path=str(RUNS / ".webview"))
    finally:
        ADDRESS.unlink(missing_ok=True)
        instance.should_exit = True
        thread.join(10)


def raise_open_window() -> None:
    """Raise the window of the instance that holds the lock, waiting while it starts."""
    deadline = time.monotonic() + RAISE_SECONDS
    while True:
        try:
            port = json.loads(ADDRESS.read_text())["port"]
            request = urllib.request.Request(f"http://127.0.0.1:{port}/api/window", method="POST")
            urllib.request.urlopen(request, timeout=5).close()
            return
        except (OSError, ValueError, KeyError):
            if time.monotonic() > deadline:
                raise SystemExit("AIProver is open, but its window does not answer") from None
            time.sleep(0.5)


def main() -> None:
    RUNS.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(LOCK, os.O_CREAT | os.O_WRONLY, 0o600)  # held until this process ends
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return raise_open_window()
    open_window()


if __name__ == "__main__":
    main()
