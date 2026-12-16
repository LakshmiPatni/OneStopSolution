"""Live Workspace App Runner: runs one generated workspace app at a time on port 8100."""
import atexit
import os
import re
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

from app import workspace

RUNNER_PORT = 8100
RUNNER_URL = f"http://127.0.0.1:{RUNNER_PORT}"

_lock = threading.Lock()
_proc: subprocess.Popen | None = None
_cid: str | None = None
_cmd_desc: str = ""
_logs: deque[str] = deque(maxlen=200)
_exit_code: int | None = None


def _clean_env(root: Path) -> dict[str, str]:
    """Build a minimal subprocess environment with zero .env API secrets."""
    return {
        "PATH": os.environ.get("PATH", ""),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "COMSPEC": os.environ.get("COMSPEC", ""),
        "TEMP": os.environ.get("TEMP", ""),
        "TMP": os.environ.get("TMP", ""),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUNBUFFERED": "1",
        "PYTHONPATH": str(root),
    }


def _detect_command(root: Path) -> tuple[list[str], Path, str]:
    """Detect FastAPI/Uvicorn, Flask, or static HTML entry point inside root."""
    py_files = [
        p for p in sorted(root.rglob("*.py"))
        if not any(part in ("__pycache__", ".snapshots", "tests") for part in p.parts)
        and not p.name.startswith("test_")
    ]

    for p in py_files:
        text = p.read_text(encoding="utf-8", errors="replace")
        m_fastapi = re.search(r"^(\w+)\s*=\s*FastAPI\s*\(", text, re.M)
        if m_fastapi:
            rel = p.relative_to(root).with_suffix("").as_posix().replace("/", ".")
            var = m_fastapi.group(1)
            return (
                [sys.executable, "-m", "uvicorn", f"{rel}:{var}", "--host", "127.0.0.1", "--port", str(RUNNER_PORT)],
                root,
                f"uvicorn {rel}:{var} --port {RUNNER_PORT}",
            )

    for p in py_files:
        text = p.read_text(encoding="utf-8", errors="replace")
        m_flask = re.search(r"^(\w+)\s*=\s*Flask\s*\(", text, re.M)
        if m_flask:
            rel = p.relative_to(root).with_suffix("").as_posix().replace("/", ".")
            var = m_flask.group(1)
            return (
                [sys.executable, "-m", "flask", "--app", f"{rel}:{var}", "run", "--host", "127.0.0.1", "--port", str(RUNNER_PORT)],
                root,
                f"flask --app {rel}:{var} run --port {RUNNER_PORT}",
            )

    for html_name in ("index.html", "static/index.html", "frontend/index.html"):
        candidate = root / html_name
        if candidate.exists():
            serve_dir = candidate.parent
            return (
                [sys.executable, "-m", "http.server", str(RUNNER_PORT), "--bind", "127.0.0.1"],
                serve_dir,
                f"http.server {RUNNER_PORT} ({serve_dir.name})",
            )

    raise ValueError("No runnable entry point (FastAPI, Flask, or index.html) found in workspace")


def _reader_thread(proc: subprocess.Popen) -> None:
    global _exit_code
    try:
        if proc.stdout is not None:
            for line in iter(proc.stdout.readline, ""):
                if not line:
                    break
                with _lock:
                    _logs.append(line.rstrip("\r\n"))
    except Exception:
        pass
    finally:
        rc = proc.poll()
        with _lock:
            if _proc is proc:
                _exit_code = rc


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.25):
            return True
    except OSError:
        return False


def stop_app() -> dict:
    """Terminate the currently running workspace app, if any."""
    global _proc, _exit_code
    with _lock:
        proc = _proc
        _proc = None
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=2.5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2.0)
        with _lock:
            _exit_code = proc.returncode
    return get_status()


def start_app(cid: str) -> dict:
    """Stop any previous app and launch this conversation's workspace app on port 8100."""
    global _proc, _cid, _cmd_desc, _exit_code
    stop_app()
    root = workspace.workspace_dir(cid)
    cmd, cwd, desc = _detect_command(root)

    with _lock:
        _logs.clear()
        _cid = cid
        _cmd_desc = desc
        _exit_code = None

    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=_clean_env(root),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    with _lock:
        _proc = proc

    t = threading.Thread(target=_reader_thread, args=(proc,), daemon=True)
    t.start()

    # Wait briefly for port 8100 to open or process to crash fast
    deadline = time.monotonic() + 3.5
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            break
        if _port_open(RUNNER_PORT):
            break
        time.sleep(0.15)

    return get_status()


def get_status() -> dict:
    with _lock:
        proc = _proc
        rc = proc.poll() if proc is not None else _exit_code
        running = proc is not None and rc is None
        lines = list(_logs)
        has_error = (rc is not None and rc != 0) or any("Traceback" in ln for ln in lines)
        return {
            "status": "running" if running else ("error" if has_error else "stopped"),
            "running": running,
            "cid": _cid,
            "url": RUNNER_URL,
            "cmd": _cmd_desc,
            "exit_code": rc,
            "has_error": has_error,
            "logs": lines,
        }


atexit.register(stop_app)
