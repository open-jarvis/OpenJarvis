"""One-click OpenJarvis lifecycle launcher (Windows, no administrator needed)."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import secrets
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

from openjarvis.core.paths import get_config_dir

ROOT = Path(__file__).resolve().parents[1]

STATE = get_config_dir()
JARVIS = ROOT / ".venv/Scripts/jarvis.exe"
BASE = "http://127.0.0.1:5173"
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
    subprocess, "CREATE_NEW_PROCESS_GROUP", 0
)
LOG = STATE / "launcher.log"


@contextlib.contextmanager
def lifecycle_lock(timeout=120):
    import msvcrt

    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / "launcher-operation.lock").open("a+b") as fh:
        if fh.tell() == 0:
            fh.write(b"0")
            fh.flush()
        end = time.monotonic() + timeout
        while True:
            fh.seek(0)
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= end:
                    raise RuntimeError("Another OpenJarvis operation is still running.")
                time.sleep(0.25)
        try:
            yield
        finally:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)


def registered_server():
    try:
        data = json.loads((STATE / "server.json").read_text(encoding="utf-8"))
        return data.get("pid"), data.get("launch_token")
    except (OSError, ValueError):
        return None, None


def listening(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def stop_jarvis():
    result = subprocess.run(
        [str(JARVIS), "stop"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=60,
        creationflags=FLAGS,
    )
    output = (result.stdout + result.stderr).strip()
    if output:
        print(output, flush=True)
    if result.returncode and "No running server found" not in output:
        raise RuntimeError("OpenJarvis stop failed. See the message above.")
    deadline = time.monotonic() + 15
    while listening(5173) or listening(8000):
        if time.monotonic() >= deadline:
            raise RuntimeError(
                "Port 5173 or 8000 is still occupied. "
                "No unrelated process will be stopped."
            )
        time.sleep(0.3)


def ready():
    # Wait until the frontend AND its API proxy are available. Model discovery
    # must be ready before launching the browser (unless the API requires auth).
    try:
        with urllib.request.urlopen(BASE + "/v1/models", timeout=3) as response:
            data = json.load(response)
            return isinstance(data.get("data"), list) and bool(data["data"])
    except urllib.error.HTTPError as error:
        return error.code == 401
    except (OSError, ValueError):
        return False


def paths(launch_id):
    if len(launch_id) != 32 or any(ch not in "0123456789abcdef" for ch in launch_id):
        raise ValueError("Invalid launch identifier")
    prefix = STATE / ("launcher-" + launch_id)
    return prefix.with_suffix(".ready"), prefix.with_suffix(".stop")


def supervisor(launch_id):
    marker, shutdown = paths(launch_id)
    env = dict(os.environ, OPENJARVIS_LOCAL_LAUNCH_ID=launch_id)
    print("Starting OpenJarvis GUI...", flush=True)
    gui = subprocess.Popen(
        [
            str(JARVIS),
            "gui",
            "--no-browser",
            "--frontend-port",
            "5173",
            "--api-port",
            "8000",
        ],
        cwd=ROOT,
        env=env,
        creationflags=FLAGS,
    )
    try:
        deadline = time.monotonic() + 120
        while not ready():
            if gui.poll() is not None:
                raise RuntimeError(f"GUI exited: {gui.returncode}")
            if time.monotonic() >= deadline:
                raise RuntimeError("OpenJarvis readiness timed out")
            time.sleep(0.5)
        identity = registered_server()
        if not all(identity):
            raise RuntimeError("Could not verify the registered daemon identity")
        marker.write_text(
            json.dumps({"pid": identity[0], "daemon_token": identity[1]}),
            encoding="utf-8",
        )
        print("GUI and model API ready.", flush=True)
        while gui.poll() is None:
            if shutdown.exists():
                with lifecycle_lock():
                    # Reject stale shutdown requests after a restart. The
                    # controller is not a child of the daemon it is stopping.
                    if registered_server() == identity:
                        print("Shutdown requested from GUI.", flush=True)
                        stop_jarvis()
                    else:
                        print("Ignoring stale shutdown request.", flush=True)
                break
            time.sleep(0.3)
    finally:
        marker.unlink(missing_ok=True)
        shutdown.unlink(missing_ok=True)


def launch():
    if not JARVIS.is_file():
        raise RuntimeError(f"OpenJarvis executable not found: {JARVIS}")
    with lifecycle_lock():
        print("Checking OpenJarvis...")
        if listening(8000) or listening(5173):
            print("Restarting existing OpenJarvis session...")
        else:
            print("Starting a new OpenJarvis session...")
        stop_jarvis()
        launch_id = secrets.token_hex(16)
        marker, _ = paths(launch_id)
        with LOG.open("a", encoding="utf-8") as log:
            child = subprocess.Popen(
                [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "--supervise",
                    launch_id,
                ],
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                creationflags=FLAGS,
            )
        print("Waiting for OpenJarvis and its models...")
        deadline = time.monotonic() + 140
        while not marker.is_file():
            if child.poll() is not None:
                raise RuntimeError(f"Launcher exited. See {LOG}")
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Startup timed out. See {LOG}")
            time.sleep(0.5)
        print("OpenJarvis is ready. Opening browser.")
        webbrowser.open(BASE)


if __name__ == "__main__":
    if sys.platform != "win32":
        sys.exit("This launcher is for Windows.")
    parser = argparse.ArgumentParser()
    parser.add_argument("--supervise", help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        if args.supervise:
            supervisor(args.supervise)
        else:
            launch()
    except Exception as exc:
        print(f"OpenJarvis launcher: {exc}", file=sys.stderr, flush=True)
        sys.exit(1)
