"""Paired measurement coordinator. The CLI and local monitor use the same code path."""
import math
import platform
import threading
import time
from pathlib import Path

import evaluate
import runner
from . import execute, judge, scenarios, stats
from .world import digest, require, balance

DEFAULT_GATES = {
    "min_confidence": 0.9,
    "max_latency_ratio": 5.0,
    "min_latency_delta_ms": 1000.0,
    "max_model_call_ratio": 2.0,
    "max_token_ratio": 2.0,
}


def gate_settings(config):
    """Validated, defaulted quality-gate settings for one simulation."""
    settings = {}
    for name, default in DEFAULT_GATES.items():
        value = config.get(name, default)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"invalid gate setting: {name}")
        value = float(value)
        if not math.isfinite(value) or value < 0:
            raise ValueError(f"invalid gate setting: {name}")
        settings[name] = value
    if settings["min_confidence"] > 1:
        raise ValueError("invalid gate setting: min_confidence")
    return settings


def performance_regressions(per_workflow, gates):
    """Reasons why the candidate materially regressed latency or model cost."""
    reasons = []
    for flow, sides in sorted(per_workflow.items()):
        base, candidate = sides.get("baseline"), sides.get("candidate")
        if not base or not candidate:
            continue
        ratio = gates["max_latency_ratio"]
        if (ratio > 0 and min(base["cases"], candidate["cases"]) >= 3):
            base_p95 = base["latency_ms"]["p95"]
            candidate_p95 = candidate["latency_ms"]["p95"]
            if (base_p95 > 0 and candidate_p95 > base_p95 * ratio
                    and candidate_p95 - base_p95 > gates["min_latency_delta_ms"]):
                reasons.append("latency:" + flow)
        calls = gates["max_model_call_ratio"]
        if calls > 0 and base["model_calls"] > 0 and candidate["model_calls"] > base["model_calls"] * calls:
            reasons.append("model_calls:" + flow)
        tokens = gates["max_token_ratio"]
        base_tokens = base["input_tokens"] + base["output_tokens"]
        candidate_tokens = candidate["input_tokens"] + candidate["output_tokens"]
        if tokens > 0 and base_tokens > 0 and candidate_tokens > base_tokens * tokens:
            reasons.append("tokens:" + flow)
    return reasons


def evaluator_id():
    paths = [p for p in Path(__file__).parent.glob("*.py") if not p.name.startswith("test")]
    parts = {p.name: p.read_bytes() for p in paths}
    parts["lab.py"] = (runner.HERE / "lab.py").read_bytes()
    parts["reference"] = evaluate.evaluator_id().encode()
    return runner.fingerprint(parts)


def compact_plan(worlds, cases, files, *, gates=None):
    plan = dict(
        evaluator=evaluator_id(),
        baseline=runner.BASE,
        baseline_version=runner.BASELINE_VERSION,
        plan=digest(cases),
        sources={s: runner.fingerprint(f) for s, f in files.items()},
        protected=runner.fingerprint({k: files["baseline"][k] for k in runner.CORE}),
        protected_count=len(runner.CORE),
        python=platform.python_version(),
        system=platform.system(),
        companies=[
            dict(
                code=k,
                name=w["name"],
                city=w["city"],
                channel=w["channel"],
                hash=digest(w),
                total_orders=len(w["orders"]),
                postings=len(w["entries"]),
                closing=balance(w, 90),
            )
            for k, w in worlds.items()
        ],
        cases=[
            {
                k: c[k]
                for k in ("id", "day", "family", "flow", "company", "name", "linked", "document_sha256")
            }
            for c in cases
        ],
        release_authorized=False,
    )
    if gates is not None:
        plan["gates"] = gates
    return plan


def measure(invoke, case, source):
    start = time.monotonic()
    raw = invoke(case["input"])
    return dict(
        input=case["document_sha256"],
        source=source,
        ms=round(1000 * (time.monotonic() - start), 1),
        observation=raw,
        grade=judge.grade(case, raw),
    )


class Control:
    def __init__(self):
        self.cancel = threading.Event()
        self.pause = threading.Event()

    def change(self, command):
        if command == "cancel":
            self.cancel.set()
        elif command == "pause":
            self.pause.set()
        elif command == "resume":
            self.pause.clear()
        else:
            raise ValueError("unknown command")


def simulate(store, key, config, control, replay=None):
    started = time.monotonic()

    def finish(state, verdict, *reasons):
        store.append(key, "finish", dict(state=state, verdict=verdict, reasons=list(reasons)))

    try:
        try:
            worlds, cases = scenarios.build(config)
        except (ValueError, KeyError, ArithmeticError) as exc:
            finish("simulator_error", "INCONCLUSIVE", str(exc))
            return
        try:
            gates = gate_settings(config)
        except (TypeError, ValueError) as exc:
            finish("simulator_error", "INCONCLUSIVE", str(exc))
            return
        files = execute.snapshots()
        manifest = compact_plan(worlds, cases, files, gates=gates)
        if replay is not None:
            require(
                manifest == replay,
                "The source, environment or simulation has changed. Start a new run.",
            )
        store.append(key, "plan", manifest)
        with execute.worker(files["baseline"]) as before, execute.worker(files["candidate"]) as after:
            for case in cases:
                if control.pause.is_set():
                    store.append(key, "control", {"state": "paused"})
                    while control.pause.is_set() and not control.cancel.wait(0.25):
                        pass
                if control.cancel.is_set():
                    finish("cancelled", "INCONCLUSIVE", "Cancelled by operator")
                    return
                if time.monotonic() - started > 1800:
                    raise TimeoutError("simulation time limit")
                store.append(key, "start", case["id"])
                pair = dict(
                    id=case["id"], document_sha256=case["document_sha256"], documents=case["input"]
                )
                for side, call in (("baseline", before), ("candidate", after)):
                    pair[side] = measure(call, case, manifest["sources"][side])
                store.append(key, "pair", pair)
        require(
            manifest["evaluator"] == evaluator_id() and execute.snapshots() == files,
            "Source changed during evaluation",
        )
        pairs = store.read(key)["pairs"]
        verdict, reasons = judge.validate_evidence(
            cases, pairs, manifest, min_confidence=gates["min_confidence"])
        regressions = performance_regressions(_metrics(pairs, cases)["per_workflow"], gates)
        if regressions:
            verdict = "REGRESSION"
            reasons = regressions + [reason for reason in reasons if reason not in regressions]
        if control.cancel.is_set():
            finish("cancelled", "INCONCLUSIVE", "Cancelled by operator")
        else:
            finish("completed", verdict, *reasons)
    except execute.Blocked as exc:
        finish("blocked", "BLOCKED", str(exc))
    except Exception as exc:
        finish("interrupted", "INCONCLUSIVE", type(exc).__name__ + ": " + str(exc)[:180])


def summary(record):
    """One authoritative projection for charts, counts and drill-down links."""
    result = {k: v for k, v in record.items() if k != "pairs"}
    manifest = record.get("manifest") or {}
    plan = manifest.get("cases", [])
    result["manifest"] = {k: v for k, v in manifest.items() if k != "cases"}
    pairs = record["pairs"]
    require(len(pairs) <= len(plan), "extra evidence")
    require(len({c["id"] for c in plan}) == len(plan), "duplicate case")
    if record["state"] == "completed":
        require(len(pairs) == len(plan) > 0, "missing evidence")
    rows = []
    counts = {s: 0 for s in ("pass", "fail", "inconclusive", "running", "queued", "unmeasured")}
    for index, case in enumerate(plan):
        row = dict(case)
        state = "running" if case["id"] == record["active"] else "queued"
        if index < len(pairs):
            pair = pairs[index]
            require(
                (case["id"], case["document_sha256"]) == (pair["id"], pair["document_sha256"])
                and digest(pair["documents"]) == case["document_sha256"],
                "out-of-order evidence",
            )
            for side in ("candidate", "baseline"):
                item = pair[side]
                require(
                    item["source"] == manifest["sources"][side]
                    and item["input"] == case["document_sha256"],
                    "unmatched snapshot",
                )
                row[side] = {k: v for k, v in item["grade"].items() if k != "checks"}
                row[side]["ms"] = item["ms"]
            state = row["candidate"]["state"]
        elif record["state"] in ("interrupted", "cancelled", "blocked", "simulator_error"):
            state = "unmeasured"
        counts[state] += 1
        row["state"] = state
        rows.append(row)
    result.update(
        rows=rows,
        counts=counts,
        metrics=_metrics(pairs, plan),
        done=len(pairs),
        planned=len(rows),
        integrity="verified",
        release_authorized=False,
    )
    return result


def _number(observation, key):
    """A finite non-negative metric from an observation, or 0."""
    try:
        value = float((observation or {}).get(key, 0) or 0)
    except (TypeError, ValueError):
        return 0.0
    return value if value >= 0 and value != float("inf") and value == value else 0.0


def _side_metrics(pairs, side, flow):
    items = [(pair["id"], pair[side]) for pair in pairs if pair["id"].split(".")[0] == flow]
    if not items:
        return None
    grades = [item["grade"] for _, item in items]
    observations = [item.get("observation") or {} for _, item in items]
    passed = sum(1 for grade in grades if grade.get("state") == "pass")
    return {
        "cases": len(items),
        "passed": passed,
        "pass_rate": round(passed / len(items), 4),
        "pass_rate_lower_95": round(stats.wilson_lower(passed, len(items)), 4),
        "latency_ms": {
            "p50": round(stats.percentile([item["ms"] for _, item in items], 50), 1),
            "p95": round(stats.percentile([item["ms"] for _, item in items], 95), 1),
        },
        "model_calls": int(sum(_number(obs, "model_calls") for obs in observations)),
        "input_tokens": int(sum(_number(obs, "model_input_tokens") for obs in observations)),
        "output_tokens": int(sum(_number(obs, "model_output_tokens") for obs in observations)),
        "recorded_cost_yuan": round(
            sum(_number(obs, "recorded_cost_yuan") for obs in observations), 4),
        "operator_review_items": int(
            sum(_number(obs, "operator_review_items") for obs in observations)),
    }


def _metrics(pairs, plan):
    """Per-workflow descriptive metrics for the current paired evidence.

    These are reported, not yet used to change a verdict. Incomplete runs
    produce metrics only for the pairs actually measured.
    """
    measured = {pair["id"].split(".")[0] for pair in pairs}
    executed = {case["flow"] for case in plan if case.get("flow")} & measured
    per_workflow = {}
    for flow in sorted(executed):
        per_workflow[flow] = {
            side: _side_metrics(pairs, side, flow) for side in ("baseline", "candidate")
        }
    return {
        "per_workflow": per_workflow,
        "measured_pairs": len(pairs),
        "planned_pairs": len(plan),
        "monitoring_accuracy": _monitoring_accuracy(pairs, plan),
    }


def _monitoring_accuracy(pairs, plan):
    """Accuracy of the service-readiness probes (market-intelligence on/off state).

    This is computed from the raw observation, independently of the grade, so a
    false "healthy" or "off" status is visible as a monitoring defect.
    """
    names = {case["id"]: case for case in plan}
    result = {}
    for side in ("baseline", "candidate"):
        checked = correct = 0
        for pair in pairs:
            case = names.get(pair["id"])
            if not case or case.get("flow") != "market_intel" or case.get("name") not in (
                    "disabled", "waiting"):
                continue
            observation = pair[side].get("observation") or {}
            disabled = case["name"] == "disabled"
            checked += 1
            if (observation.get("enabled") is (not disabled)
                    and observation.get("code") == ("mi_disabled" if disabled else None)
                    and observation.get("hint") is disabled):
                correct += 1
        result[side] = {
            "checked": checked,
            "correct": correct,
            "accuracy": round(correct / checked, 4) if checked else None,
        }
    return result
