"""Frozen replay of settlement evidence with simulated council members and judge."""

import copy
import json

import pytest

from agent_team import config, db, metrics_store, providers, settlement_engine
from agent_team import settlement_evidence as evidence
from agent_team import settlement_templates, verification
from agent_team.memory import SharedMemory
from agent_team.models import RUN_KIND_RECON
from agent_team.settlement_orchestrator import SettlementOrchestrator


def settlement():
    pack = settlement_templates.load_pack("generic")
    pack["column_map"]["ledger"]["currency"] = "币种"
    records = {
        "platform": [{"交易时间": "2026-05-01", "商户订单号": "A",
                      "状态": "SUCCESS", "订单金额": "100", "结算金额": "100", "手续费": "0"}],
        "ledger": [{"商户订单号": "A", "订单金额": "100", "币种": "CNY"},
                   {"商户订单号": "B", "订单金额": "10", "币种": "CNY"}],
        "bank": [{"交易日期": "2026-05-31", "收入金额": "90"}],
    }
    return settlement_engine.reconcile_records(records, pack, period_label="2026-05")


def valid_response(packet):
    return {
        "snapshot": packet["snapshot"], "highlights": [packet["facts"][-1]["anchor"]],
        "reviews": [{**{k: row[k] for k in ("id", "amount", "currency", "cause", "status", "source_ids")},
                     "action": row["allowed_actions"][0]} for row in packet["exceptions"]],
    }


@pytest.mark.parametrize(("field", "bad"), [
    ("cause", "退款/退货"), ("amount", "90.00"), ("currency", "USD"),
    ("status", "resolved"), ("id", "other"), ("source_ids", ["ledger:1:gross_amount"]),
    ("action", "send_payment"), ("free_text", "This is a confirmed refund"),
])
def test_reject_claim_not_supported_by_exact_source(field, bad):
    packet = evidence.build_packet(settlement(), company_id=1, run_id=3)
    body = valid_response(packet)
    body["reviews"][0][field] = bad
    with pytest.raises(ValueError):
        evidence.validate_review(json.dumps(body), packet)


def test_same_amount_is_distinct_in_residual_and_order_and_across_runs():
    packet = evidence.build_packet(settlement(), company_id=1, run_id=3)
    first, second = packet["exceptions"]
    assert first["amount"] == second["amount"] == "10.00"
    assert first["source_ids"] == ["ledger:2:gross_amount"]
    assert second["source_ids"][0].startswith("engine:")
    reply = valid_response(packet)
    for owner, run, period in [(2, 3, "2026-05"), (1, 4, "2026-05"), (1, 3, "2026-06")]:
        other_result = settlement()
        other_result["summary"]["period_label"] = period
        other = evidence.build_packet(other_result, company_id=owner, run_id=run)
        with pytest.raises(ValueError, match="snapshot"):
            evidence.validate_review(json.dumps(reply), other)
    reply["reviews"][0]["source_ids"] = second["source_ids"]
    with pytest.raises(ValueError):
        evidence.validate_review(json.dumps(reply), packet)


@pytest.mark.parametrize(("failure", "outcome", "check"), [
    ("none", "fused", "passed"), ("one_key", "single_model", "passed"),
    ("misleading_agreement", "unavailable", "failed"),
    ("judge_timeout", "judge_failed", "not_checked"),
    ("judge_wrong_currency", "judge_failed", "failed"),
    ("truncated", "unavailable", "failed"), ("down", "unavailable", "not_checked"),
])
def test_settlement_council_replay(tmp_path, monkeypatch, failure, outcome, check):
    db.init_db(str(tmp_path / "local.db"))
    cid = metrics_store.get_or_create_company("pilot@fixtures.test")
    run = metrics_store.create_run(cid, "settlement replay", kind=RUN_KIND_RECON)
    memory = SharedMemory("replay", store_dir=str(tmp_path / "mem"))
    monkeypatch.setenv("FUSION_WORKFLOWS", "settlement")
    members = [config.HAIKU] if failure == "one_key" else [config.HAIKU, config.DOMESTIC_MODEL]
    monkeypatch.setenv("FUSION_WORKFLOW_MODELS", ",".join(members))
    monkeypatch.setattr(providers, "model_available", lambda m: m in members)

    def provider(model, messages, **kwargs):
        judge = "You are the Fusion judge." in messages[0]["content"]
        if failure == "down" or (judge and failure == "judge_timeout"):
            raise providers.LLMError("simulated provider outage")
        supplied = json.loads(messages[-1]["content"])
        if judge:
            packet = json.loads(supplied["task_and_evidence"][-1]["content"])
        else:
            packet = supplied
        reply = valid_response(packet)
        if failure == "misleading_agreement":
            reply["reviews"][0]["cause"] = "退款/退货"
        if judge and failure == "judge_wrong_currency":
            reply["reviews"][0]["currency"] = "USD"
        return {"text": json.dumps(reply), "input_tokens": 8, "output_tokens": 12,
                "stop_reason": "length" if failure == "truncated" else "stop"}
    monkeypatch.setattr(providers, "gateway_chat", provider)
    orch = SettlementOrchestrator(memory, {}, company_id=cid, run_id=run)
    result = settlement()
    baseline = copy.deepcopy(result)
    report = orch._write_report(result)
    review = result.pop("review")
    assert (review["outcome"], review["verification"]) == (outcome, check)
    assert result == baseline
    assert result["summary"]["应收"] == 100 and result["summary"]["未解释差异"] == 10
    assert [e["cause"] for e in result["exceptions"]] == ["未解释", "未解释"]
    assert all(fact in report for fact in baseline["facts_block"])
    if check == "passed":
        assert "原因待确认" in report and "异常复核顺序" in report and review["reviewed"] == 2
    else:
        assert "报告展示系统核算结果" in report and review["reviewed"] == 0
    assert "这是退款" not in report and "退款/退货" not in report
    # This comparison is read-only with respect to published business records.
    assert metrics_store.get_settlement_result(cid, run) is None


@pytest.mark.parametrize(("raw", "expected"), [
    ("[]", "passed"), ('["99"]', "failed"), ("", "not_checked"),
    ("I cannot check, maybe []", "not_checked"), ("[{}]", "not_checked"),
])
def test_audit_failure_distinct_from_clean(raw, expected):
    class Fake:
        def complete(self, **_):
            return raw
    audit = verification.audit_report_result("金额 99", {"1"}, Fake())
    assert audit["status"] == expected
    if expected == "not_checked":
        assert "未完成数字核验" in verification.build_audit_result_warning(audit)
