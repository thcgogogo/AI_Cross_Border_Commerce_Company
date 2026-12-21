"""Deterministic engineering audit: syntax, frontend checks and failure discovery."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
SKIP_DIRS = {".git", ".venv", "node_modules", "__pycache__", "data", "memory_store",
             "outputs", "uploads", ".pytest_cache", ".mypy_cache", ".smoke"}
MARKER = re.compile(r"\b(TODO|FIXME|XXX)\b")


def python_syntax(root):
    errors = []
    for path in sorted(Path(root).rglob("*.py")):
        if any(part in SKIP_DIRS or part.startswith(".") for part in path.parts):
            continue
        try:
            compile(path.read_text(encoding="utf-8"), str(path), "exec")
        except (OSError, UnicodeError, SyntaxError) as exc:
            errors.append(f"{path.relative_to(root)}: {type(exc).__name__}: {exc}")
    return errors


def frontend_syntax(root):
    node = shutil.which("node")
    if not node:
        return {"available": False, "errors": []}
    errors = []
    js_dir = Path(root) / "frontend" / "js"
    for path in sorted(js_dir.rglob("*.js")) if js_dir.exists() else []:
        result = subprocess.run(
            [node, "--input-type=module", "--check"],
            input=path.read_text(encoding="utf-8"), text=True,
            capture_output=True, cwd=root, timeout=60,
        )
        if result.returncode:
            errors.append(f"{path.relative_to(root)}: {result.stderr.strip()[:200]}")
    return {"available": True, "errors": errors}


def marker_scan(root):
    findings = []
    for path in sorted(Path(root).rglob("*")):
        if path.suffix not in (".py", ".md", ".js") or not path.is_file():
            continue
        if any(part in SKIP_DIRS or part.startswith(".") for part in path.parts):
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError):
            continue
        for number, line in enumerate(lines, 1):
            if MARKER.search(line):
                findings.append({
                    "file": str(path.relative_to(root)), "line": number,
                    "text": line.strip()[:200],
                })
    return findings[:100]


def test_run(root, command=None):
    command = command or [sys.executable, "-m", "pytest", "-q"]
    env = dict(os.environ, SKIP_DOTENV="1")
    result = subprocess.run(command, cwd=root, env=env, text=True, capture_output=True,
                            timeout=1800)
    return {"returncode": result.returncode,
            "tail": (result.stdout + result.stderr).strip().splitlines()[-20:]}


def run_audit(root=None, *, run_tests=False, frontend=True):
    root = Path(root) if root is not None else ROOT
    result = {
        "root": str(root.resolve()),
        "python_syntax_errors": python_syntax(root),
        "frontend_syntax": frontend_syntax(root) if frontend else {"available": False,
                                                                    "errors": []},
        "markers": marker_scan(root),
    }
    if run_tests:
        result["tests"] = test_run(root)
    return result
