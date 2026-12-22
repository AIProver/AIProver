"""Tests of the application window: its server, and on Linux the window itself, drawn off screen by Qt."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path

import window

PROVER = Path(window.__file__).parent
# Opens the window, then checks the page, a download, links to another site, and a second start; Qt starts once
# per process, hence a process of its own.
SCRIPT = """
import json, subprocess, sys, time, webbrowser
from pathlib import Path
import webview
import window
from qtpy.QtWidgets import QFileDialog

saved, opened, found = Path(sys.argv[1]) / "saved.css", [], {}
QFileDialog.getSaveFileName = staticmethod(lambda *_: (str(saved), ""))
webbrowser.open = lambda url, *_: opened.append(url)
CLICK = "(() => {const a = document.createElement('a'); a.href = '%s'; %s; document.body.append(a); a.click()})()"

def check():
    page = webview.windows[0]
    page.events.loaded.wait(60)
    found["page"] = "/static/app.css" in page.evaluate_js("document.documentElement.outerHTML")
    from qtpy.QtWidgets import QApplication
    found["app id"] = QApplication.instance().desktopFileName()
    page.evaluate_js(CLICK % ("/static/app.css", "a.download = ''"))
    page.evaluate_js(CLICK % ("https://example.org/", "a.target = '_blank'"))
    page.evaluate_js(CLICK % ("https://example.org/paper", ""))
    second = subprocess.run([sys.executable, window.__file__], timeout=60)
    found["second"] = second.returncode
    for _ in range(100):
        if saved.is_file() and len(opened) == 2:
            break
        time.sleep(0.2)
    found["download"], found["opened"] = saved.is_file() and saved.stat().st_size > 0, opened
    page.destroy()

start = webview.start
webview.start = lambda **options: start(check, **options)
window.main()
found["address left"] = window.ADDRESS.exists()
print(json.dumps(found))
"""


def qt_loads() -> bool:
    """Whether Qt's web engine loads, which a machine without a desktop, such as a remote server, may not allow."""
    probe = "from qtpy.QtWebEngineWidgets import QWebEngineView"
    env = os.environ | {"QT_QPA_PLATFORM": "offscreen"}
    return subprocess.run([sys.executable, "-c", probe], env=env, capture_output=True, timeout=60).returncode == 0


class WindowTest(unittest.TestCase):
    def test_window_takes_four_fifths_of_the_screen(self):
        screen = type("Screen", (), {"width": 3000, "height": 2000})
        small = type("Screen", (), {"width": 1100, "height": 800})
        self.assertEqual(window.window_size([screen]), (2400, 1600))
        self.assertEqual(window.window_size([small]), (1024, 700))
        self.assertEqual(window.window_size([]), (1280, 860))

    def test_server_answers_on_its_own_port(self):
        instance, thread, port = window.serve()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as response:
                self.assertIn(b"/static/app.css", response.read())
        finally:
            instance.should_exit = True
            thread.join(10)
        self.assertFalse(thread.is_alive())

    @unittest.skipUnless(sys.platform == "linux" and qt_loads(), "a window off screen needs Qt's offscreen platform")
    def test_window(self):
        with tempfile.TemporaryDirectory() as folder:
            environment = os.environ | {"AIPROVER_RUNS": folder, "QT_QPA_PLATFORM": "offscreen"}
            done = subprocess.run([sys.executable, "-c", SCRIPT, folder], cwd=PROVER, env=environment,
                                  capture_output=True, text=True, timeout=180)  # fmt: skip
            self.assertEqual(done.returncode, 0, done.stderr[-3000:])
            found = json.loads(done.stdout.splitlines()[-1])
        self.assertEqual(found, {"page": True, "second": 0, "download": True,
                                 "opened": ["https://example.org/", "https://example.org/paper"], "address left": False, "app id": "aiprover"})  # fmt: skip


if __name__ == "__main__":
    unittest.main()
