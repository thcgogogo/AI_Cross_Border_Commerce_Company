"""Git snapshots and disposable worker sessions for reviewed code only."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import selectors
import subprocess
import sys
import tempfile

import runner
from .world import require, encode

HERE = Path(__file__).resolve().parent


class Blocked(Exception):
    pass


def snapshots():
    # The trusted runner may point at an isolated candidate worktree while this
    # evaluator code stays in the reviewed checkout.
    repo = Path(os.environ.get("TANGENT_EVAL_REPO") or runner.HERE.parent).resolve()
    base = runner.snapshot(repo, runner.BASE)
    current = runner.snapshot(repo, "WORKTREE")
    for name in runner.JUDGE:
        if current.pop("improvement/" + name, None) != (runner.HERE / name).read_bytes():
            raise Blocked("Evaluator mismatch")
    _, denied, _ = runner.changes(base, current)
    if denied:
        raise Blocked("Protected change: " + ", ".join(denied))
    return {"baseline": base, "candidate": current}


@contextmanager
def worker(files, debug=False):
    with tempfile.TemporaryDirectory(prefix="virtual-seller-") as temp:
        root = Path(temp).resolve()
        source = root / "source"
        for name, data in files.items():
            path = source / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(data)
        env = dict(
            HOME=str(root),
            TMPDIR=str(root),
            PATH=os.defpath,
            SKIP_DOTENV="1",
            SECRET_KEY="synthetic-simulation-only",
            RUN_SCHEDULER="0",
            EVOLVER_ENABLED="0",
            LC_ALL="en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8",
            **{k + "_DIR": str(root / k) for k in ("UPLOAD", "OUTPUT", "MEMORY", "DATA")},
        )
        with subprocess.Popen(
            [sys.executable, "-I", "-B", "-u", str(HERE / "observe.py")],
            cwd=source,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=None if debug else subprocess.DEVNULL,
        ) as proc, selectors.DefaultSelector() as sel:
            sel.register(proc.stdout, selectors.EVENT_READ)

            def run(req):
                proc.stdin.write((encode(req) + "\n").encode())
                proc.stdin.flush()
                if not sel.select(45):
                    raise TimeoutError("worker deadline")
                line = proc.stdout.readline(1024 * 1024)
                require(line.endswith(b"\n"), "missing worker evidence")
                return json.loads(
                    line, object_pairs_hook=runner.unique, parse_constant=runner.invalid_number
                )

            try:
                yield run
                for name, data in files.items():
                    path = source / name
                    require(
                        path.resolve() == path and path.read_bytes() == data,
                        "source changed during run",
                    )
            finally:
                proc.stdin.close()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
