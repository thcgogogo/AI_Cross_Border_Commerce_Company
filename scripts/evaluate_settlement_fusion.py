"""Compare settlement writers on sanitized, frozen fixtures. See docs/settlement-pilot.md."""
import argparse
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
import statistics
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_team import config, db, metrics_store, settlement_engine, settlement_evidence, settlement_templates
from agent_team.memory import SharedMemory
from agent_team.models import RUN_KIND_RECON
from agent_team.settlement_orchestrator import SettlementOrchestrator

# User-visible review copy omits the implementation label. The answer key stays with
# the evaluator; report formatting differences may still be apparent to reviewers.
_LABELS = ("多模型复核 · 来源字段已核验。", "单模型复核 · 来源字段已核验。")


def _read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _check_gold(result, expected):
    core = ("应收", "实收", "到账", "未解释差异", "未解释笔数")
    if not isinstance(expected, dict) or not isinstance(expected.get("summary"), dict):
        raise ValueError("Each case needs independently labeled expected summary and exceptions")
    if set(core) - expected["summary"].keys() or not isinstance(expected.get("exceptions"), list):
        raise ValueError("Each case needs the five required totals and a complete exception list")
    fields = ("layer", "bucket", "cause", "amount", "platform_ref", "ledger_ref")
    actual_exceptions = [{k: e[k] for k in fields} for e in result["exceptions"]]
    return (all(k in result["summary"] and result["summary"][k] == v for k, v in expected["summary"].items())
            and actual_exceptions == expected["exceptions"])


class _OfflineWriter:
    """Exercise the legacy fallback and a deterministic stand-in for council selection."""
    def __init__(self, fusion=False):
        self.fusion_enabled = fusion

    def complete(self, system_prompt, user_content, **kwargs):
        if not self.fusion_enabled:
            if system_prompt.startswith("你是一个严格的数字核验助手"):
                return "[]"
            raise RuntimeError("Offline baseline uses deterministic report")
        from agent_team.fusion_runtime import CouncilResult
        packet = json.loads(user_content)
        rows = []
        for case in packet["exceptions"]:
            row = {k: case[k] for k in ("id", "amount", "currency", "cause", "status", "source_ids")}
            rows.append(dict(row, action=case["allowed_actions"][0]))
        answer = json.dumps({"snapshot": packet["snapshot"], "highlights": [1], "reviews": rows})
        self.last_fusion = CouncilResult("single_model", [], answer, "simulated")
        return answer


def _preview(mode, live, cid, run, result, path):
    memory = SharedMemory(f"{run}-{mode}", goal="盲评", store_dir=str(path))
    cost = 0.0

    def count(model, inputs, outputs):
        nonlocal cost
        cost += config.cost_cny(model, inputs, outputs)

    # The same renderer is used by production. No call to .run(), _persist(),
    # file generation, scheduling or delivery on either side of the comparison.
    with patch.dict(os.environ, {"FUSION_WORKFLOWS": "settlement" if mode == "fusion" else ""}):
        orch = SettlementOrchestrator(memory, {}, company_id=cid, run_id=run,
                                      llm=None if live else _OfflineWriter(mode == "fusion"),
                                      cost_listener=count, period_label=result["summary"]["period_label"])
        before = time.monotonic()
        report = orch._write_report(result)
        elapsed = time.monotonic() - before
    for label in _LABELS:
        report = report.replace(label, "")
    review = result.get("review") or {}
    council = getattr(orch.llm, "last_fusion", None)
    usage_complete = True
    if live and council is not None:
        calls = council.answers + ([council.judge] if council.judge else [])
        usage_complete = bool(calls) and all(
            c.get("input_tokens") and c.get("output_tokens") and not c.get("usage_unconfirmed")
            for c in calls)
    return report.rstrip(), {"cost_yuan": cost, "seconds": elapsed,
                             "usage_complete": usage_complete,
                             "outcome": review.get("outcome"), "verification": review.get("verification")}


def prepare(fixture_path, output_path, *, live=False):
    cases = _read(fixture_path)["cases"]
    if not isinstance(cases, list) or not cases:
        raise ValueError("Expected a nonempty cases array")
    out = Path(output_path).resolve()
    for var, default in (("DATA_DIR", "data"), ("OUTPUT_DIR", "outputs"),
                         ("UPLOAD_DIR", "uploads"), ("MEMORY_DIR", "memory_store")):
        state_root = Path(config.data_path(var, default)).resolve()
        if out == state_root or state_root in out.parents:
            raise ValueError("Choose an output directory outside application state")
    if out.exists():
        raise ValueError("Output directory already exists")
    roster = os.getenv("FUSION_WORKFLOW_MODELS", "").strip()
    if live and not roster:
        raise ValueError("Set an explicit FUSION_WORKFLOW_MODELS roster before using --live")

    form, key = [], []
    with tempfile.TemporaryDirectory(prefix="settlement-eval-") as tmp:
        isolated = {k: str(Path(tmp, k.lower()))
                    for k in ("DATA_DIR", "OUTPUT_DIR", "UPLOAD_DIR", "MEMORY_DIR")}
        with patch.dict(os.environ, dict(isolated, SKIP_DOTENV="1", EVOLVER_ENABLED="0")):
            db.init_db(str(Path(tmp, "replay.sqlite")))
            company = metrics_store.get_or_create_company("settlement-eval@example.invalid")
            for number, case in enumerate(cases, 1):
                result = settlement_engine.reconcile_records(
                    case["records"], settlement_templates.load_pack(case["platform"]),
                    period_label=case["period"])
                gold_ok = _check_gold(result, case["expected"])
                run = metrics_store.create_run(company, "Settlement evaluation", kind=RUN_KIND_RECON)
                choices = ["legacy", "fusion"]
                secrets.SystemRandom().shuffle(choices)
                papers, stats = {}, {}
                for arm, mode in zip(("A", "B"), choices):
                    fresh = copy.deepcopy(result)
                    papers[arm], stats[mode] = _preview(mode, live, company, run, fresh, tmp)
                    fresh.pop("review", None)
                    gold_ok = gold_ok and fresh == result
                # Keep metadata in the separate evaluator key; no trace leaves the temp DB.
                form.append({"case": number, "period": case["period"], "records": case["records"],
                             "reports": papers, "preference": None, "unsupported_claims": None})
                key.append({"case": number, "fusion_arm": ("A", "B")[choices.index("fusion")],
                            "gold_ok": gold_ok, "stats": stats})
            db.engine.dispose()
    out.mkdir(parents=True, exist_ok=False)
    _write(out / "review.json", form)
    # Bind the randomization key to the actual rendered options and source fixtures.
    _write(out / "key.json", {"live": live, "cases": key, "review_id": _review_id(form)})


def _review_id(form):
    fixed = [{k: row[k] for k in ("case", "period", "records", "reports")} for row in form]
    return hashlib.sha256(json.dumps(fixed, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def score(reviews, key, min_quality, max_p95, max_cost):
    if (not all(math.isfinite(x) for x in (min_quality, max_p95, max_cost))
            or not 0 <= min_quality <= 1 or max_p95 < 0 or max_cost < 0):
        raise ValueError("Thresholds must be finite, quality in [0,1], time and cost nonnegative")
    if not reviews or _review_id(reviews) != key["review_id"] or len(reviews) != len(key["cases"]):
        raise ValueError("Review and key do not match")
    wins, violations = [], 0
    for row, label in zip(reviews, key["cases"]):
        vote, failures = row["preference"], row["unsupported_claims"]
        if (vote not in ("A", "B", "tie") or not isinstance(failures, dict)
                or set(failures) != {"A", "B"}
                or any(type(x) is not int or x < 0 for x in failures.values())):
            raise ValueError("Fill preference and unsupported_claims for both reports on every case")
        arm = label["fusion_arm"]
        wins.append(0.5 if vote == "tie" else float(vote == arm))
        violations += failures[arm]
    result = {"cases": len(reviews), "live": key["live"],
              "preference_score": statistics.mean(wins), "unsupported_claims": violations}
    for group in ("legacy", "fusion"):
        runs = [c["stats"][group] for c in key["cases"]]
        times = sorted(r["seconds"] for r in runs)
        result[group] = {"p95_seconds": times[math.ceil(.95 * len(times)) - 1],
                         "mean_yuan": statistics.mean(r["cost_yuan"] for r in runs)}
    result["fixture_mismatches"] = sum(not c["gold_ok"] for c in key["cases"])
    result["incomplete_reviews"] = sum(
        c["stats"]["fusion"]["outcome"] != "fused" or c["stats"]["fusion"]["verification"] != "passed"
        or not c["stats"]["fusion"]["usage_complete"]
        or c["stats"]["legacy"]["outcome"] != "legacy_model"
        or c["stats"]["legacy"]["verification"] == "not_checked"
        for c in key["cases"])
    passed = (key["live"] and not violations and not result["incomplete_reviews"]
              and not result["fixture_mismatches"] and result["preference_score"] >= min_quality
              and result["fusion"]["p95_seconds"] <= max_p95
              and result["fusion"]["mean_yuan"] <= max_cost)
    result["gate"] = "pass" if passed else ("fail" if key["live"] else "simulation_only")
    return result


def main():
    args = argparse.ArgumentParser(description=__doc__)
    sub = args.add_subparsers(dest="command", required=True)
    make = sub.add_parser("prepare")
    make.add_argument("fixture")
    make.add_argument("out")
    make.add_argument("--live", action="store_true",
                      help="Send sanitized evidence to configured providers and incur model cost")
    grade = sub.add_parser("score")
    grade.add_argument("reviews")
    grade.add_argument("key")
    grade.add_argument("--min-quality", type=float, required=True)
    grade.add_argument("--max-p95-seconds", type=float, required=True)
    grade.add_argument("--max-mean-yuan", type=float, required=True)
    options = args.parse_args()
    if options.command == "prepare":
        prepare(options.fixture, options.out, live=options.live)
    else:
        result = score(_read(options.reviews), _read(options.key), options.min_quality,
                       options.max_p95_seconds, options.max_mean_yuan)
        print(json.dumps(result, indent=2))
        return 1 if result["gate"] == "fail" else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
