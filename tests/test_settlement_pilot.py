import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.evaluate_settlement_fusion import score

ROOT = Path(__file__).resolve().parents[1]


def test_blinded_offline_preview_and_gate(tmp_path):
    output = tmp_path / "eval"
    script = ROOT / "scripts" / "evaluate_settlement_fusion.py"
    fixture = ROOT / "tests" / "fixtures" / "settlement_pilot.json"
    subprocess.run([sys.executable, str(script), "prepare", str(fixture), str(output)], check=True)
    reviews = json.loads((output / "review.json").read_text())
    key = json.loads((output / "key.json").read_text())
    assert key["cases"][0]["gold_ok"] is True
    assert set(reviews[0]["reports"]) == {"A", "B"}
    assert all("来源字段已核验" not in t for t in reviews[0]["reports"].values())
    with pytest.raises(ValueError, match="Fill preference"):
        score(reviews, key, .5, 60, 2)
    row = reviews[0]
    row.update(preference="tie", unsupported_claims={"A": 0, "B": 0})
    result = score(reviews, key, .5, 60, 2)
    assert result["gate"] == "simulation_only" and result["preference_score"] == .5
    row["reports"]["A"] += "edited"
    with pytest.raises(ValueError, match="match"):
        score(reviews, key, .5, 60, 2)


def test_release_requires_quality_cost_latency_and_invariants():
    from scripts.evaluate_settlement_fusion import _review_id
    form = [{"case": 1, "period": "2026-05", "records": {}, "reports": {"A": "x", "B": "y"},
             "preference": "A", "unsupported_claims": {"A": 0, "B": 1}}]
    key = {"review_id": _review_id(form), "live": True, "cases": [{
        "case": 1, "gold_ok": True, "fusion_arm": "A", "stats": {
            "legacy": {"seconds": 2, "cost_yuan": 1, "outcome": "legacy_model", "verification": "passed"},
            "fusion": {"seconds": 3, "cost_yuan": 2, "outcome": "fused", "verification": "passed",
                       "usage_complete": True},
        }}]}
    assert score(form, key, .8, 3, 2)["gate"] == "pass"
    assert score(form, key, .8, 2, 2)["gate"] == "fail"
    assert score(form, key, .8, 3, 1)["gate"] == "fail"
    form[0]["unsupported_claims"]["A"] = 1
    assert score(form, key, .8, 3, 2)["gate"] == "fail"
