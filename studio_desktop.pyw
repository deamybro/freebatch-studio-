"""Launch the local FreeBatch Studio from its Windows desktop shortcut."""

import ctypes
import http.client
import json
import os
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path


ROOT = Path(__file__).resolve().parent
HOST = "127.0.0.1"
PORT = 8740
URL = f"http://{HOST}:{PORT}/productions"
STARTUP_LOG = ROOT / "data" / "desktop-launch.log"


def studio_ready() -> bool:
    connection = http.client.HTTPConnection(HOST, PORT, timeout=1)
    try:
        connection.request("GET", "/healthz")
        response = connection.getresponse()
        if response.status != 200:
            return False
        data = json.loads(response.read(1024))
        return isinstance(data, dict) and data.get("status") == "ok" and data.get("service") == "freebatch-studio"
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def start_studio() -> None:
    if studio_ready():
        return
    try:
        with socket.create_connection((HOST, PORT), timeout=1):
            port_in_use = True
    except OSError:
        port_in_use = False

    process = None
    if not port_in_use:
        STARTUP_LOG.parent.mkdir(parents=True, exist_ok=True)
        with STARTUP_LOG.open("ab") as log:
            process = subprocess.Popen(
                [str(Path(sys.executable).with_name("python.exe")), str(ROOT / "run.py"),
                 "--host", HOST, "--port", str(PORT), "--no-browser"],
                cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )

    deadline = time.monotonic() + (30 if process else 5)
    while time.monotonic() < deadline:
        if studio_ready():
            return
        time.sleep(0.25)
    if port_in_use:
        raise RuntimeError(f"Port {PORT} is already in use. Close the program using it and try again.")
    raise RuntimeError(f"Studio could not start. See the startup log at\n{STARTUP_LOG}")


def open_studio_window() -> None:
    for directory in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(directory)
        if not base:
            continue
        edge = Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        if edge.is_file():
            subprocess.Popen([str(edge), "--app=" + URL], cwd=ROOT)
            return
    if not webbrowser.open(URL):
        raise RuntimeError(f"Studio is running. Open {URL} in your browser.")


if __name__ == "__main__":
    try:
        start_studio()
        open_studio_window()
    except (OSError, RuntimeError) as error:
        ctypes.windll.user32.MessageBoxW(None, str(error), "FreeBatch Studio", 0x10)
