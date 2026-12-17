"""Measure the pinned reference, optionally judge a paired candidate. No release actions."""

import argparse
import datetime
import importlib.metadata
import json
import re
from pathlib import Path
import subprocess
import sys
from xml.etree.ElementTree import ParseError

sys.path.insert(0, str(Path(__file__).resolve().parent))
import benchmark
import runner


EXIT = {"BASELINE_OK": 0, "IMPROVED": 0, "NO_MEASURED_GAIN": 1,
        "REGRESSION": 2, "BLOCKED": 3, "INCONCLUSIVE": 4}


def check(run):
    for key in ("core_sha256", "source_sha256"):
        if not re.fullmatch("[a-f0-9]{64}", str(run.get(key, ""))):
            raise ValueError("Missing or invalid fingerprint")
    if run.get("probe_repetitions") != 2 or not run.get("python") or not run.get("system"):
        raise ValueError("Incomplete probe or environment evidence")
    if run["gates"].keys() != benchmark.reference().keys() or (
            run["objectives"].keys() != benchmark.OBJECTIVES.keys()):
        raise ValueError("Incomplete measurements")
    if not all(type(x) is bool for x in [*run["gates"].values(), *run["objectives"].values()]):
        raise ValueError("Invalid check result")
    if run["regression"]["ids_sha256"] != runner.SUITE_ID or (
            run["regression"]["collected"] != runner.BASELINE_TEST_COUNT):
        raise ValueError("Unmatched test inventory")
    failures = [key for key, ok in run["gates"].items() if not ok]
    for suite in (run["regression"], run["additional"]):
        if suite is None:
            continue
        counts = suite.get("by_module")
        if (not isinstance(counts, dict) or not counts
                or not all(type(v) is int and v > 0 for v in counts.values())
                or sum(counts.values()) != suite["collected"]
                or not re.fullmatch("[a-f0-9]{64}", str(suite.get("ids_sha256", "")))
                or suite["skipped"] or suite["collected"] < 1
                or suite["passed"] + len(suite["failed"]) != suite["collected"]):
            raise ValueError("Missing or skipped test results")
        failures.extend(suite["failed"])
    return failures


def judge(base, candidate=None):
    failures = check(base)
    if failures:
        return "INCONCLUSIVE", ["Reference failed", *failures]
    if candidate is None:
        return "BASELINE_OK", []
    if base["core_sha256"] != candidate["core_sha256"]:
        return "BLOCKED", ["Protected architecture mismatch"]
    failures = check(candidate)
    if any(base[k] != candidate[k] for k in ("system", "python")) or (
            base["regression"]["by_module"] != candidate["regression"]["by_module"]):
        return "INCONCLUSIVE", ["Unmatched environment or module inventory"]
    before, after = base["objectives"], candidate["objectives"]
    failures.extend(k for k in before if before[k] and not after[k])
    if failures:
        return "REGRESSION", failures
    gains = [target for target, keys in benchmark.TARGETS.items()
             if all(after[k] for k in keys) and not all(before[k] for k in keys)]
    if not gains:
        return "NO_MEASURED_GAIN", ["No registered operator outcome improved"]
    if base["source_sha256"] == candidate["source_sha256"]:
        return "INCONCLUSIVE", ["Identical source produced inconsistent observations"]
    return "IMPROVED", gains


def evaluator_id():
    return runner.fingerprint({name: (runner.HERE / name).read_bytes() for name in runner.JUDGE})


def evaluate(repo, candidate, report):
    base = runner.snapshot(repo, runner.BASE)
    if not runner.CORE <= base.keys():
        raise ValueError("Protected reference files missing")
    if candidate:
        if candidate != "WORKTREE":
            candidate = runner.git(repo, "rev-parse", "--verify", "--end-of-options",
                                   candidate + "^{commit}").decode().strip()
        files = runner.snapshot(repo, candidate)
        provided = {name: files.pop("improvement/" + name) for name in runner.JUDGE
                    if "improvement/" + name in files}
        if provided and runner.fingerprint(provided) != report["evaluator_sha256"]:
            return "BLOCKED", ["Candidate evaluator differs from trusted source"]
        changed, blocked, extra = runner.changes(base, files)
        report.update(candidate_ref=candidate, changed=changed,
                      candidate_sha256=runner.fingerprint(files))
        if blocked:
            return "BLOCKED", blocked
    print("Measuring approved baseline", runner.BASELINE_VERSION, runner.BASE, flush=True)
    report["baseline"] = runner.measure(base, base, [])
    result = judge(report["baseline"])
    if candidate and result[0] == "BASELINE_OK":
        print("Measuring candidate", candidate, flush=True)
        report["candidate"] = runner.measure(files, base, extra)
        if candidate == "WORKTREE":
            original = {**files, **{"improvement/" + k: v for k, v in provided.items()}}
            if runner.snapshot(repo, candidate) != original:
                return "INCONCLUSIVE", ["Working tree changed during evaluation"]
        result = judge(report["baseline"], report["candidate"])
    if evaluator_id() != report["evaluator_sha256"]:
        return "INCONCLUSIVE", ["Evaluator changed during evaluation"]
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=runner.HERE.parent)
    parser.add_argument("--candidate", help="Git revision or WORKTREE. Omit for baseline only.")
    parser.add_argument("--out", type=Path, required=True, help="New JSON file. Refuses overwrite.")
    args = parser.parse_args(argv)
    try:
        handle = args.out.open("x", encoding="utf-8")
    except OSError as exc:
        parser.error(str(exc))
    with handle:
        report = {"schema": 1, "baseline_ref": runner.BASE,
                  "baseline_version": runner.BASELINE_VERSION,
                  "evaluator_sha256": evaluator_id(),
                  "started_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                  "scope": "offline, simulated providers", "release_authorized": False}
        try:
            report["versions"] = {name: importlib.metadata.version(name)
                                  for name in ("pytest", "aiosmtpd", "flask", "sqlalchemy")}
            verdict, reasons = evaluate(args.repo, args.candidate, report)
        except (ValueError, KeyError, OSError, SyntaxError, subprocess.SubprocessError, ParseError,
                importlib.metadata.PackageNotFoundError) as exc:
            verdict, reasons = "INCONCLUSIVE", [str(exc)]
        report.update(verdict=verdict, reasons=reasons)
        json.dump(report, handle, indent=2, ensure_ascii=False, sort_keys=True, allow_nan=False)
        handle.write("\n")
    print(verdict, *reasons, sep="\n")
    return EXIT[verdict]


if __name__ == "__main__":
    sys.exit(main())
