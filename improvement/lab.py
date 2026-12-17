"""Local simulation CLI. Launch with .venv/bin/python -I -B improvement/lab.py serve."""
import argparse
from contextlib import contextmanager
import fcntl
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from simulator import engine, history, scenarios, web
from simulator.world import PROFILES
import evaluate


@contextmanager
def exclusive(db):
    db.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    with (db.parent / (db.name + ".lock")).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit(
                "Another lab owns this history. Use its dashboard or choose a different --db."
            )
        yield


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=ROOT / ".local" / "lab.sqlite")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("--seed", type=int, default=42)
    run.add_argument("--profile", choices=["all", *PROFILES], default="all")
    run.add_argument(
        "--scope", choices=["full", "pilot", "smoke", *scenarios.CATALOGUE], default="full"
    )
    run.add_argument("--mode", choices=["fusion", "standard"], default="fusion")
    run.add_argument("--replicates", type=int, default=1,
                     help="independent scenario replicates (1-16)")
    run.add_argument("--dataset", type=Path,
                     help="sealed private dataset pack; labels stay in the controller")
    run.add_argument("--min-confidence", type=float, default=0.9,
                     help="Wilson lower-bound gate for an improved workflow (0 disables)")
    run.add_argument("--max-latency-ratio", type=float, default=5.0)
    run.add_argument("--min-latency-delta-ms", type=float, default=1000.0)
    run.add_argument("--max-model-call-ratio", type=float, default=2.0)
    run.add_argument("--max-token-ratio", type=float, default=2.0)
    pack = commands.add_parser("pack")
    pack.add_argument("--out", type=Path, required=True)
    pack.add_argument("--seed", type=int, default=42)
    pack.add_argument("--profile", choices=["all", *PROFILES], default="all")
    pack.add_argument(
        "--scope", choices=["full", "pilot", "smoke", *scenarios.CATALOGUE], default="full"
    )
    pack.add_argument("--mode", choices=["fusion", "standard"], default="fusion")
    pack.add_argument("--replicates", type=int, default=1)
    serve = commands.add_parser("serve")
    serve.add_argument("--port", type=int, default=8765)
    export = commands.add_parser("export")
    export.add_argument("key")
    args = parser.parse_args()
    if args.command == "export":
        print(json.dumps(history.History(args.db).read(args.key), ensure_ascii=False, indent=2))
        return 0
    if args.command == "pack":
        config = {k: getattr(args, k) for k in ("seed", "scope", "profile", "mode")}
        worlds, cases = scenarios.generate_repeated(
            args.seed, args.profile, args.scope, args.mode, args.replicates)
        scenarios.write_pack(args.out, worlds, cases, name=args.out.stem, config=config)
        print(json.dumps({"path": str(args.out), "cases": len(cases),
                          "worlds": len(worlds)}, ensure_ascii=False))
        return 0
    with exclusive(args.db):
        store = history.History(args.db)
        store.recover()
        if args.command == "serve":
            web.create_app(store, args.port).run(
                host="127.0.0.1",
                port=args.port,
                debug=False,
                load_dotenv=False,
                use_reloader=False,
                threaded=True,
            )
            return 0
        config = {k: getattr(args, k) for k in
                  ("seed", "scope", "profile", "mode", "replicates",
                   "min_confidence", "max_latency_ratio",
                   "min_latency_delta_ms", "max_model_call_ratio",
                   "max_token_ratio")}
        if args.dataset:
            config["dataset"] = str(args.dataset)
        key = store.create(config)
        print("Simulation", key, flush=True)
        engine.simulate(store, key, config, engine.Control())
        result = engine.summary(store.read(key))
        print(json.dumps({k: result[k] for k in ("state", "done", "counts", "verdict", "reasons")}))
        return evaluate.EXIT[result["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
