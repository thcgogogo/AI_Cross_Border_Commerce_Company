"""Snapshot a revision and collect evidence in disposable, credential-free processes."""

import ast
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile
import time
from decimal import Decimal
from xml.etree import ElementTree

import benchmark


HERE = Path(__file__).resolve().parent
JUDGE = ("evaluate.py", "runner.py", "benchmark.py", "worker.py")
BASELINE_FILE = HERE / "baselines" / "approved.json"


def load_baseline(path=None):
    """Load and validate the versioned approved baseline manifest."""
    path = Path(path) if path is not None else BASELINE_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Missing or unreadable baseline manifest: {path}") from exc
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise ValueError("Baseline manifest schema must be 1")
    version = data.get("version")
    if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,32}", version):
        raise ValueError("Baseline manifest version is invalid")
    if not isinstance(data.get("commit"), str) or not re.fullmatch(
            r"[0-9a-f]{40}", data["commit"]):
        raise ValueError("Baseline commit must be a full lowercase hash")
    if not isinstance(data.get("test_inventory_sha256"), str) or not re.fullmatch(
            r"[0-9a-f]{64}", data["test_inventory_sha256"]):
        raise ValueError("Baseline test inventory fingerprint is invalid")
    count = data.get("regression_test_count")
    if type(count) is not int or count < 1:
        raise ValueError("Baseline regression test count must be a positive integer")
    if data.get("approved") is not True or not data.get("approved_by"):
        raise ValueError("Baseline manifest is not approved")
    if not isinstance(data.get("approved_at"), str) or not data["approved_at"]:
        raise ValueError("Baseline approval date is missing")
    return data


BASELINE = load_baseline()
BASE = BASELINE["commit"]
SUITE_ID = BASELINE["test_inventory_sha256"]
BASELINE_TEST_COUNT = BASELINE["regression_test_count"]
BASELINE_VERSION = BASELINE["version"]
PARTS = 4  # The pinned suite runs in this many processes at the same time.
CORE = {
    "agent_team/" + name + ".py" for name in (
        "fusion_runtime", "fusion_tools", "fusion_attachments", "workflow_fusion",
        "commerce_workflows", "settlement_evidence", "experience", "verification",
    )
} | {
    "migrations/versions/0013_fusion_conversations.py",
    "migrations/versions/0014_anon_fusion_usage.py",
    "migrations/versions/0015_fusion_attachments.py",
    "migrations/versions/0016_fusion_pin.py",
    "migrations/versions/0017_fusion_persona.py",
    "migrations/versions/0021_workflow_tool_receipts.py",
    "migrations/versions/0022_private_experience.py",
    "scripts/distill_experience.py", "scripts/evaluate_settlement_fusion.py",
    "frontend/js/views/experience.js", "frontend/js/views/fusion.js",
    "frontend/js/views/fusion_workflows.js",
}
CONFIG = {"pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini", "conftest.py",
          "requirements.txt", "requirements-dev.txt"}
SCOPE = sorted(CONFIG | {"agent_team", "scripts", "tests", "assets", "frontend", "docs", "improvement",
                         "migrations", "alembic.ini", "scheduler.py", "app.py",
                         "templates_industry", "templates_platforms", "templates_ar"})


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def fingerprint(files):
    return digest(json.dumps({k: digest(v) for k, v in files.items()}, sort_keys=True).encode())


def git(repo, *args, data=None):
    return subprocess.run(["git", "--no-replace-objects", "-C", str(repo), *args],
                          input=data, stdout=subprocess.PIPE, check=True, timeout=60).stdout


def included(name):
    parts = Path(name).parts
    if not parts or parts[0] not in SCOPE or ".." in parts:
        raise ValueError("Invalid project path")
    if parts[0] == "improvement":
        return len(parts) == 2 and parts[1] in JUDGE
    return (not any(p.startswith(".") or p == "__pycache__" for p in parts)
            and not name.endswith((".db", ".sqlite", ".pem", ".key", ".pyc")))


def snapshot(repo, ref):
    """Read exactly the tracked blobs for a commit. Never check out over the user's files."""
    repo = repo.resolve()
    if ref == "WORKTREE":
        listing = git(repo, "ls-files", "-z", "--cached", "--others", "--exclude-standard",
                      "--", *SCOPE)
        files = {}
        for name in listing.decode().split("\0"):
            if not name or not included(name):
                continue
            path = repo / name
            if path.resolve() != path or path.is_symlink():
                raise ValueError("Symlink in evaluation scope: " + name)
            if path.exists():
                if not path.is_file():
                    raise ValueError("Expected a regular file: " + name)
                files[name] = path.read_bytes()
        return files

    listing = git(repo, "ls-tree", "-rz", ref, "--", *SCOPE)
    entries = {}
    for entry in listing.split(b"\0"):
        if not entry:
            continue
        info, raw = entry.split(b"\t", 1)
        mode, kind, oid = info.split()
        name = raw.decode()
        if included(name):
            if mode not in (b"100644", b"100755") or kind != b"blob":
                raise ValueError("Unsupported Git entry: " + name)
            entries[name] = oid
    batch = git(repo, "cat-file", "--batch", data=b"".join(x + b"\n" for x in entries.values()))
    files = {}
    offset = 0
    for name, oid in entries.items():
        start = batch.index(b"\n", offset) + 1
        actual, kind, size = batch[offset:start].split()
        if actual != oid or kind != b"blob":
            raise ValueError("Unexpected Git response")
        files[name] = batch[start:start + int(size)]
        offset = start + int(size) + 1
    return files


def protected_handlers(source):
    """Protect named entry points in shared Python files. Ignore comments and docstrings."""
    nodes = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = node.name.lower()
            if any(k in name for k in ("fusion", "evolver", "experience", "commerce_workflow")):
                if ast.get_docstring(node) is not None:
                    node.body = node.body[1:]
                nodes.append(ast.dump(node))
    return nodes


def changes(base, candidate):
    changed = sorted(k for k in base.keys() | candidate.keys() if base.get(k) != candidate.get(k))
    blocked, extra = [], []
    for name in changed:
        if name in CORE | CONFIG or name.endswith("/conftest.py"):
            blocked.append(name)
        elif name.startswith("tests/"):
            if name in base:
                blocked.append(name)
            elif is_test(name):
                extra.append(name)
        elif name.endswith(".py") and (protected_handlers(base.get(name, b""))
                                       != protected_handlers(candidate.get(name, b""))):
            blocked.append(name)
    return changed, blocked, extra


def is_test(name):
    return name.startswith("tests/") and (
        Path(name).match("test_*.py") or name.endswith("_test.py"))


def split(files):
    """Deal the test files into fixed parts of similar size. The same files give the same parts."""
    parts = [[] for _ in range(PARTS)]
    for name in sorted(filter(is_test, files), key=lambda name: (-len(files[name]), name)):
        min(parts, key=lambda part: sum(len(files[n]) for n in part)).append(name)
    return [part for part in parts if part]


def run_suite(files):
    """Run every test once, each part in its own process and folder. One lost part stops it all."""
    parts = split(files)
    if not parts:
        raise ValueError("No tests to run")
    with ThreadPoolExecutor(len(parts)) as pool:
        return summary(list(pool.map(lambda part: child(files, suite=part), parts)))


def child(files, *, suite=None):
    """Use a new directory for each observation. Return no app logs or customer data."""
    with tempfile.TemporaryDirectory(prefix="commerce-eval-") as temp:
        home = Path(temp).resolve()
        source = home / "src"
        for name, payload in files.items():
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(payload)
        env = {"HOME": str(home), "TMPDIR": str(home), "PATH": os.defpath,
               "LC_ALL": "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8",
               "SKIP_DOTENV": "1", "SECRET_KEY": "ephemeral-test-only",
               "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTHONDONTWRITEBYTECODE": "1",
               **{key + "_DIR": str(home / key.lower())
                  for key in ("DATA", "UPLOAD", "OUTPUT", "MEMORY")}}
        cmd = [sys.executable, "-I", "-B", str(HERE / "worker.py")]
        if suite is None:
            output = home / "observations.json"
            cmd.append(str(output))
            payload = json.dumps({"workflows": benchmark.WORKFLOWS, "cases": {
                k: [records, list(label)] for k, (records, label) in benchmark.cases().items()
            }}).encode()
        else:
            output = home / "results.xml"
            # pytest 9.2 shortens the names of tests with long values. The pinned names are in full.
            cmd.extend(["pytest", "-q", "--tb=short", "-p", "no:cacheprovider",
                        "-o", "parametrize_long_str_id_strategy=legacy",
                        "--junitxml", str(output), *suite])
            payload = b""
        result = subprocess.run(cmd, input=payload, cwd=source, env=env, timeout=900 if suite else 60,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for name, original in files.items():
            path = source / name
            if path.resolve() != path or path.read_bytes() != original:
                raise ValueError("Source changed during measurement: " + name)
        if not output.is_file() or output.is_symlink() or output.stat().st_size > 10_000_000:
            raise ValueError(f"Missing or invalid worker output (exit {result.returncode})")
        if suite is None:
            if result.returncode:
                raise ValueError(f"Probe failed (exit {result.returncode})")
            return json.loads(output.read_bytes(), parse_float=Decimal,
                              object_pairs_hook=unique, parse_constant=invalid_number)
        return read_suite(output, result.returncode)


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return result


def invalid_number(value):
    raise ValueError("Nonfinite value in observations")


def read_suite(path, exit_code):
    """The names one pytest process reported: all, failed and skipped."""
    ids, failed, skipped = [], [], []
    for test in ElementTree.parse(path).iter("testcase"):
        name = test.attrib["classname"] + "::" + test.attrib["name"]
        ids.append(name)
        if test.find("failure") is not None or test.find("error") is not None:
            failed.append(name)
        elif test.find("skipped") is not None:
            skipped.append(name)
    if not ids or len(ids) != len(set(ids)) or exit_code != int(bool(failed)):
        raise ValueError(f"Incomplete or inconsistent pytest evidence (exit {exit_code})")
    return ids, failed, skipped


def summary(parts):
    """Join what the parts reported into one result."""
    ids, failed, skipped = (sum(names, []) for names in zip(*parts))
    if len(ids) != len(set(ids)):
        raise ValueError("A test ran in more than one part")
    groups = {}
    for name in ids:
        module = name.split("::")[0].split(".")[-1]
        groups[module] = groups.get(module, 0) + 1
    return {"collected": len(ids), "passed": len(ids) - len(failed) - len(skipped),
            "by_module": groups,
            "failed": failed, "skipped": skipped,
            "ids_sha256": digest("\n".join(sorted(ids)).encode())}


def measure(files, base, extra):
    # Run the reference suite without any candidate-owned tests or plugins.
    frozen = {k: v for k, v in files.items() if not k.startswith("tests/")}
    frozen.update({k: v for k, v in base.items() if k.startswith("tests/")})
    started = time.monotonic()
    observations = child(frozen)
    if not benchmark.matches(child(frozen), observations):
        raise ValueError("Different observations on repeated probes")
    gates = benchmark.reference()
    goals = benchmark.OBJECTIVES
    if not isinstance(observations, dict) or set(observations) != gates.keys() | goals.keys():
        raise ValueError("Incomplete or unknown observations")
    suite = run_suite(frozen)
    if suite["ids_sha256"] != SUITE_ID:
        raise ValueError("Regression inventory differs from the pinned suite")
    additional = summary([child(files, suite=extra)]) if extra else None
    if extra and any(Path(p).stem not in additional["by_module"] for p in extra):
        raise ValueError("Incomplete additional test collection")
    return {
        "source_sha256": fingerprint(files), "source_files": len(files),
        "core_sha256": fingerprint({k: files[k] for k in CORE}),
        "python": platform.python_version(), "system": platform.system(),
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "regression": suite, "additional": additional, "probe_repetitions": 2,
        "gates": {k: benchmark.matches(observations[k], v) for k, v in gates.items()},
        "objectives": {k: benchmark.matches(observations[k], v) for k, v in goals.items()},
    }
