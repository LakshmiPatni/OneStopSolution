"""Runs the Python code blocks from an answer, so the verdict is based on real output.

This is a guard rail, not a security boundary. Code runs as your Windows user in a separate Python
process: it has a time limit, an empty working folder, a minimal environment (no API keys), and a
deny-list that refuses code using os, subprocess, sockets, file writes, or eval/exec. A determined
program could still get around the deny-list. Treat it as protection against honest mistakes.
"""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ENABLED = os.environ.get("SANDBOX_ENABLED", "true").lower() != "false"
TIMEOUT_S = 8
MAX_OUTPUT = 2000

BLOCK = re.compile(r"```(?:python|py)[ \t]*\r?\n(.*?)```", re.S | re.I)
DENY = re.compile(
    r"\b(import\s+(os|sys|subprocess|shutil|socket|requests|urllib|http|ctypes|pathlib|multiprocessing|signal)\b"
    r"|from\s+(os|sys|subprocess|shutil|socket|requests|urllib|http|ctypes|pathlib|multiprocessing|signal)\b"
    r"|__import__|__builtins__|getattr\s*\(|\beval\s*\(|\bexec\s*\(|\bopen\s*\(|\bcompile\s*\(|\binput\s*\()"
)


def extract_blocks(answer: str) -> list[str]:
    return [b.strip() for b in BLOCK.findall(answer or "") if b.strip()]


def combine_blocks(blocks: list[str]) -> str:
    """Join multiple Python code blocks into one script, hoisting any __future__ imports to the top."""
    future_lines: list[str] = []
    body_blocks: list[str] = []
    for block in blocks:
        kept: list[str] = []
        for line in block.splitlines():
            stripped = line.strip()
            if stripped.startswith("from __future__ import "):
                if stripped not in future_lines:
                    future_lines.append(stripped)
            else:
                kept.append(line)
        body = "\n".join(kept).strip()
        if body:
            body_blocks.append(body)
    parts = (["\n".join(future_lines)] if future_lines else []) + body_blocks
    return "\n\n".join(parts)


def run_python(code: str) -> dict:
    """Return {'status': 'pass'|'fail'|'skipped', 'output': str, 'reason': str}."""
    if DENY.search(code):
        return {"status": "skipped", "output": "", "reason": "the code uses a module or call blocked by the sandbox (os, subprocess, network, file writes, eval/exec, input)"}
    with tempfile.TemporaryDirectory(prefix="sandbox-") as folder:
        path = Path(folder) / "snippet.py"
        path.write_text(code, encoding="utf-8")
        env = {"PATH": os.environ.get("PATH", ""), "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
               "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
        # -I ignores PYTHONIOENCODING, so -X utf8 asks for UTF-8 output directly.
        try:
            proc = subprocess.run([sys.executable, "-I", "-X", "utf8", str(path)], cwd=folder, env=env,
                                  capture_output=True, text=True, timeout=TIMEOUT_S)
        except subprocess.TimeoutExpired:
            return {"status": "fail", "output": "", "reason": f"timed out after {TIMEOUT_S} seconds"}
    combined = ((proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")).strip()
    if proc.returncode == 0:
        return {"status": "pass", "output": combined[-MAX_OUTPUT:], "reason": ""}
    tail = (proc.stderr or proc.stdout or "").strip().splitlines()
    return {"status": "fail", "output": combined[-MAX_OUTPUT:], "reason": tail[-1][:300] if tail else f"exit code {proc.returncode}"}
