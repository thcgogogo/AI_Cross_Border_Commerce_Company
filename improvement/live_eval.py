"""Budget-approved live-model evaluation wrapper.

The offline Company Lab cannot establish live model quality. This wrapper
reuses the existing settlement-pilot comparison, but only with an explicit,
positive budget ceiling and a named approver. It never runs automatically.

Run only after Bruce has approved a live-evaluation budget and the provider
keys are configured::

    FUSION_WORKFLOW_MODELS=... python -I -B improvement/live_eval.py \
        --fixture tests/fixtures/settlement_pilot.json \
        --out /tmp/live-eval \
        --approve-budget-yuan 5 \
        --approved-by "Bruce Tang"

The budget is enforced through the catalog cost callback: once the next model
call would exceed the ceiling, the comparison aborts. A call can overshoot by
at most its own cost, so set a small buffer.
"""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]


class BudgetExceeded(RuntimeError):
    """Raised before another model call would carry the run past its ceiling."""


class Budget:
    def __init__(self, limit_yuan):
        if not isinstance(limit_yuan, (int, float)) or isinstance(limit_yuan, bool):
            raise ValueError("Budget must be a number")
        if not 0 < float(limit_yuan) < 100000:
            raise ValueError("Budget must be positive and below 100000 yuan")
        self.limit = float(limit_yuan)
        self.spent = 0.0

    def charge(self, cost_yuan):
        cost = max(0.0, float(cost_yuan))
        if self.spent + cost > self.limit:
            raise BudgetExceeded(
                f"approved budget {self.limit:.2f} yuan exceeded "
                f"(already spent {self.spent:.4f}, next call {cost:.4f})")
        self.spent += cost
        return cost


def validate_approval(budget_yuan, approved_by):
    if not isinstance(approved_by, str) or not approved_by.strip():
        raise ValueError("A named approver is required for a live evaluation")
    if not isinstance(budget_yuan, (int, float)) or isinstance(budget_yuan, bool):
        raise ValueError("An explicit approved budget in yuan is required")
    if not 0 < float(budget_yuan) < 100000:
        raise ValueError("The approved budget must be positive and below 100000 yuan")
    return float(budget_yuan)


def run_approved(fixture, out, budget_yuan, approved_by):
    """Run the existing settlement pilot in live mode under a hard budget."""
    limit = validate_approval(budget_yuan, approved_by)
    out = Path(out)
    if out.exists():
        raise ValueError("Output directory already exists")
    sys.path.insert(0, str(ROOT))
    import os
    if not os.getenv("FUSION_WORKFLOW_MODELS", "").strip():
        raise ValueError("Set an explicit FUSION_WORKFLOW_MODELS roster before live evaluation")
    from scripts import evaluate_settlement_fusion as pilot
    from agent_team import config

    budget = Budget(limit)
    original = config.cost_cny

    def capped(model, input_tokens, output_tokens):
        return budget.charge(original(model, input_tokens, output_tokens))

    config.cost_cny = capped
    try:
        pilot.prepare(str(fixture), str(out), live=True)
    finally:
        config.cost_cny = original
    key = json.loads((out / "key.json").read_text(encoding="utf-8"))
    # Independent recount from the recorded per-case stats.
    recorded = sum(
        case["stats"][arm]["cost_yuan"]
        for case in key["cases"] for arm in ("legacy", "fusion")
    )
    receipt = {
        "live": True,
        "status": "completed",
        "approved_by": approved_by.strip(),
        "approved_budget_yuan": limit,
        "spent_yuan": round(budget.spent, 4),
        "recorded_cost_yuan": round(recorded, 4),
        "cases": len(key["cases"]),
    }
    (out / "budget.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--approve-budget-yuan", type=float, required=True)
    parser.add_argument("--approved-by", required=True)
    args = parser.parse_args(argv)
    try:
        receipt = run_approved(args.fixture, args.out, args.approve_budget_yuan,
                               args.approved_by)
    except (ValueError, OSError, RuntimeError) as exc:
        print(json.dumps({"live": False, "status": "refused_or_stopped",
                          "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(receipt, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
