"""Cross-platform task runner (no `make` needed on Windows).

Usage: python tasks.py <install|lint|format|test|run|web|build|check>
"""

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
PY = sys.executable


def sh(*cmd: str, cwd: Path = ROOT) -> None:
    print("$", " ".join(cmd), flush=True)
    result = subprocess.run(cmd, cwd=cwd)
    if result.returncode != 0:
        sys.exit(result.returncode)


def npm(*args: str) -> None:
    exe = shutil.which("npm")
    if exe is None:
        sys.exit("npm not found: install Node.js 22+")
    sh(exe, *args, cwd=WEB)


def install() -> None:
    sh(PY, "-m", "pip", "install", "-e", ".[dev]")
    npm("ci")


def lint() -> None:
    sh(PY, "-m", "ruff", "check", ".")
    sh(PY, "-m", "ruff", "format", "--check", ".")


def fmt() -> None:
    sh(PY, "-m", "ruff", "check", "--fix", ".")
    sh(PY, "-m", "ruff", "format", ".")


def test() -> None:
    sh(PY, "-m", "pytest")


def run() -> None:
    sh(PY, "-m", "uvicorn", "app.api.main:app", "--reload", "--port", "8000")


def web() -> None:
    npm("run", "dev")


def build() -> None:
    npm("run", "build")


def check() -> None:
    lint()
    test()
    build()


TASKS = {
    "install": install,
    "lint": lint,
    "format": fmt,
    "test": test,
    "run": run,
    "web": web,
    "build": build,
    "check": check,
}

if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in TASKS:
        sys.exit(f"usage: python tasks.py <{'|'.join(TASKS)}>")
    TASKS[sys.argv[1]]()
