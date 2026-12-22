"""Parent-only scoring. A workflow may finish successfully and still fail a check."""
from decimal import Decimal, InvalidOperation
import re

from . import month, stats
from .scenarios import CROSS, validate
from .world import digest, require

FLAGS = {
    "invoice.duplicate": ["重复发票号"],
    "invoice.general": ["普票不可抵扣进项"],
    "invoice.void": ["作废/红冲发票"],
    "invoice.mixed": ["作废/红冲发票"],
    "invoice.failed_check": ["查验未通过(请核实)"],
    "threeflow.entity": ["代理出口/实际货主存疑"],
    "threeflow.quantity": ["数量不一致"],
    "threeflow.receipt_gap": ["缺流", "缺流"],
    "rebate.partial": ["收汇缺失"],
    "rebate.unsettled": ["收汇缺失"],
    "rebate.no_receipts": ["收汇未提供"],
    "rebate.zero_tax": ["进项不足", "进项税额为0"],
    "rebate.unset_rate": ["退税率缺失(用默认)"],
    "vatexempt.short_costs": ["成本票据不足(影响所得税)"],
    "vatexempt.no_costs": ["成本票据未提供"],
}
for name in ("amount", "customs", "outage", "invoice_total"):
    FLAGS["threeflow." + name] = ["金额不一致"]
for name in ("unregistered", "blank", "mixed", "outage"):
    FLAGS["vatexempt." + name] = ["未登记综服平台"]
for name in ("outage", "capped"):
    FLAGS["rebate." + name] = ["进项不足"]

_REPLICATE_SUFFIX = re.compile(r"#r\d+$")


def contracts(case):
    """Separate hard business outputs from scored improvements in service readiness."""
    flow, req = case["flow"], case["input"]
    want = dict(case["expected"])
    if "http" in want:
        return want
    if flow == "operator":
        return dict(http=200, days="complete", denied=True, **{name: [] for name in month.CHECKS})
    state = want.get("job_state", "done")
    want.update(
        http=200,
        job_state=state,
        run_state="succeeded" if state == "done" else "failed",
        owned=True,
        poll_denied=True,
    )
    if req.get("repeat_read"):
        want["stable"] = True
    if flow == "import":
        want.update(scoped=True, file_states=[state])
    else:
        want.update(result=200, recorded=True, body=True, denied=True, pdf=True, pdf_denied=True)
    if flow in ("settlement", "ar"):
        want.update(ledger=True, ledger_denied=True)
    if flow == "settlement":
        want["pdf_fee"] = want["总手续费"]
    if flow == "report":
        want["parsed"] = [want["metric"] + "," + want["value"]]
    if flow == "ar":
        want["sent"] = 0
    if flow in CROSS:
        # Replicated case ids carry an audit suffix; their labels are shared
        # with the base case id.
        base_id = _REPLICATE_SUFFIX.sub("", case["id"])
        want["flags"] = sorted(case["expected"].get("flags", FLAGS.get(base_id, [])))
        if req["mode"] == "fusion" and req["fault"] != "outage":
            want["review_count"] = min(len(want["flags"]), 100)
    return want


def equal(value, expected):
    if isinstance(expected, str) and re.fullmatch(r"-?\d+\.\d\d", expected):
        if type(value) not in (str, int, float):
            return False
        try:
            return Decimal(str(value)) == Decimal(expected)
        except InvalidOperation:
            return False
    return digest(value) == digest(expected)


def grade(case, observed):
    validate(case)
    if "worker_error" in observed:
        return dict(
            state="inconclusive",
            errors=["worker_error"],
            objective=False,
            checks=[],
            execution="interrupted",
        )
    expected = contracts(case)
    flow = case["flow"]
    checks = []
    if flow == "operator" and expected["http"] == 200:
        # The worker reports what the seller saw; only the parent knows what was planted.
        observed = dict(observed, **month.findings(case["expected"], observed))

    def test(key, target, actual):
        checks.append(dict(key=key, expected=target, actual=actual, ok=equal(actual, target)))

    for key, target in expected.items():
        # Numeric engine fields come from the stored result. Never substitute a side-channel value.
        value = observed.get("summary", {}).get(key, observed.get(key))
        test(key, target, value)
    if expected["http"] == 200 and flow != "operator":
        if flow == "report":
            test("evidence", True, observed.get("source_count", 0) > 0)
        if flow == "settlement" and case["input"]["mode"] == "fusion":
            test(
                "review",
                "not_checked" if case["name"] == "outage" else "passed",
                (observed.get("review") or {}).get("verification"),
            )
        mode = case["input"]["mode"]
        steps = [item["outcome"] for item in observed.get("steps", [])]
        active = (flow not in CROSS or bool(observed.get("flags"))) and (
            flow != "market_intel" or bool(observed.get("urls"))
        )
        if mode == "standard" or not active:
            test("steps", [], steps)
        else:
            test("workflow trace", True, bool(steps))
            fault = case["input"]["fault"]
            if fault == "audit_down":
                test("audit unavailable", "unavailable", steps[-1] if steps else None)
            elif fault == "retry":
                test("recovered", True, bool(steps) and steps[-1] in ("fused", "single_model"))
            else:
                expected_state = {"outage": "unavailable", "one_provider": "single_model"}.get(
                    fault, "fused"
                )
                test("model outcome", [expected_state], sorted(set(steps)))
    errors = [c["key"] for c in checks if not c["ok"]]
    objective = not errors
    if case["input"].get("availability"):
        disabled = case["name"] == "disabled"
        objective = (
            objective
            and observed.get("enabled") is (not disabled)
            and (observed.get("code") == ("mi_disabled" if disabled else None))
            and observed.get("hint") is disabled
        )
    return dict(
        state="fail" if errors else "pass",
        errors=errors,
        objective=objective,
        checks=checks,
        execution=observed.get("job_state", "refused" if observed.get("http") else "unknown"),
    )


def compare(before, after, *, same_source=False, protected=True, min_confidence=0.0):
    """No aggregate score can cover up a new failure. Inputs indexed by the frozen case IDs."""
    if not protected:
        return "BLOCKED", ["Protected architecture changed"]
    if not before or before.keys() != after.keys():
        return "INCONCLUSIVE", ["Incomplete paired evidence"]
    losses, gains, unresolved = [], [], []
    for key, b in before.items():
        a = after[key]
        if any(row.get("state") not in ("pass", "fail") for row in (a, b)):
            return "INCONCLUSIVE", [key]
        if set(a["errors"]) - set(b["errors"]) or (b["objective"] and not a["objective"]):
            losses.append(key)
        if not b["objective"] and a["objective"]:
            gains.append(key)
        if a["state"] == "fail":
            unresolved.append(key)
    if losses:
        return "REGRESSION", losses
    if unresolved:
        return "INCONCLUSIVE", unresolved
    if same_source and gains:
        return "INCONCLUSIVE", ["Inconsistent identical versions"]
    if gains:
        for name in gains:
            flow = name.split(".")[0]
            if not all(v["objective"] for k, v in after.items() if k.startswith(flow + ".")):
                return "NO_MEASURED_GAIN", ["Partial workflow improvement"]
        if min_confidence and min_confidence > 0:
            for name in gains:
                flow = name.split(".")[0]
                flow_cases = [v for k, v in after.items() if k.startswith(flow + ".")]
                passed = sum(1 for row in flow_cases if row.get("state") == "pass")
                if stats.wilson_lower(passed, len(flow_cases)) < min_confidence:
                    return "NO_MEASURED_GAIN", ["Insufficient confidence"]
        return "IMPROVED", gains
    return "NO_MEASURED_GAIN", []


def validate_evidence(plan, rows, manifest, *, min_confidence=0.0):
    require(len(rows) == len(plan) > 0, "incomplete execution")
    require(len({case["id"] for case in plan}) == len(plan), "duplicate scenario")
    require(manifest.get("python") and manifest.get("system"), "missing environment")
    require(set(manifest["sources"]) == {"baseline", "candidate"}, "missing source")
    for fingerprint in [*manifest["sources"].values(), manifest["evaluator"], manifest["protected"]]:
        require(re.fullmatch("[0-9a-f]{64}", fingerprint), "invalid fingerprint")
    require(manifest["plan"] == digest(plan), "changed plan")
    for case, pair in zip(plan, rows):
        require(
            pair["id"] == case["id"]
            and pair["document_sha256"] == case["document_sha256"]
            and digest(pair["documents"]) == case["document_sha256"],
            "mismatched case",
        )
        for side in ("baseline", "candidate"):
            entry = pair[side]
            require(
                entry["input"] == case["document_sha256"]
                and entry["source"] == manifest["sources"][side]
                and entry["ms"] >= 0,
                "unmatched evidence",
            )
            require(grade(case, entry["observation"]) == entry["grade"], "mismatched evaluation")
    return compare(
        {r["id"]: r["baseline"]["grade"] for r in rows},
        {r["id"]: r["candidate"]["grade"] for r in rows},
        same_source=len(set(manifest["sources"].values())) == 1,
        min_confidence=min_confidence,
    )
