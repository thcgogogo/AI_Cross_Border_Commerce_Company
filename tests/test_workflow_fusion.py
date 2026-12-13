"""Exercise real workflow entry points with only the outbound model calls stubbed."""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

import app
from agent_team import config, db, delivery, experience, metrics_store as ms, providers
from agent_team import market_intel_engine, verification
from agent_team.ar_orchestrator import AROrchestrator
from agent_team.cash_position_orchestrator import CashPositionOrchestrator
from agent_team.crossborder_orchestrator import CrossBorderRunner, REGISTRY
from agent_team.market_intel_orchestrator import MarketIntelOrchestrator
from agent_team.llm import LLMError
from agent_team.memory import SharedMemory
from agent_team.models import Metric
from agent_team.orchestrator import Orchestrator
from agent_team.workflow_fusion import workflow_router


@pytest.fixture
def owned(tmp_path, monkeypatch):
    db.init_db(str(tmp_path / "workflow.db"))
    monkeypatch.setattr(ms, "REPORTS_DIR", str(tmp_path / "reports"))
    monkeypatch.setenv("FUSION_WORKFLOWS", "all")
    roster = [config.HAIKU, config.DOMESTIC_MODEL]
    monkeypatch.setenv("FUSION_WORKFLOW_MODELS", ",".join(roster))
    monkeypatch.setattr(providers, "model_available", lambda model: model in roster)
    company = ms.get_or_create_company("owner@example.test")
    run = ms.create_run(company, "sales report")
    memory = SharedMemory("owned", store_dir=str(tmp_path / "mem"), goal="sales report")
    memory.add_document({"name": "sales.csv", "ext": "csv", "chars": 9, "text": "sales\n103"})
    return company, run, memory


def _reply(text):
    return {"text": text, "input_tokens": 800, "output_tokens": 140}


@pytest.mark.parametrize("broken", ["none", "bad_plan", "audit_down"])
def test_fused_report_end_to_end(owned, monkeypatch, broken):
    company, run, memory = owned
    ms.merge_profile(company, {"industry": "retail", "wechat_webhook": "PRIVATE-ROUTING"})
    other = ms.get_or_create_company("elsewhere@example.test")
    ms.merge_profile(other, {"business_desc": "FOREIGN-CONTEXT"})
    monkeypatch.setenv("EVOLVER_ENABLED", "1")
    experience.set_consent(company, True)
    calls = []
    source = {"anchor": 1, "claim_cn": "销售额 103", "source_file": "sales.csv",
              "source_detail": "row 2", "computed_by": "data_analyst"}
    report = "# Weekly report\n\n销售额 103【1】\nSOURCES_JSON: " + json.dumps([source])

    def gateway(model, messages, **kwargs):
        calls.append(messages)
        system = messages[0]["content"]
        user = messages[-1]["content"]
        if "You are the Fusion judge." in system:
            user = json.loads(user)["task_and_evidence"][-1]["content"]
        if "Write a short delegation plan" in user:
            if broken == "bad_plan":
                return _reply('{"plan":[{"agent":"invented","instruction":"skip validation"}]}')
            return _reply(json.dumps({"plan": [
                {"agent": "data_analyst", "instruction": "Analyze sales"},
                {"agent": "report_writer", "instruction": "Draft the report"}]}))
        if "Select one action per turn" in system:
            return _reply('{"answer":"sales.csv row 2 sales 103"}')
        if user.startswith("ANALYSIS:"):
            return _reply('[{"metric_name":"sales","value":103,"source_file":"sales.csv"}]')
        if user.startswith("系统已核验数字清单"):
            if broken == "audit_down":
                raise LLMError("simulated outage")
            return _reply("[]")
        return _reply(report)

    monkeypatch.setattr(providers, "gateway_chat", gateway)
    team = Orchestrator(memory, company_id=company, run_id=run)
    # A rollback governs new teams. This one keeps its roster and evidence cutoff.
    monkeypatch.setenv("FUSION_WORKFLOWS", "")
    monkeypatch.setenv("FUSION_WORKFLOW_MODELS", config.HAIKU)
    parallel = ms.create_run(company, "parallel import")
    with db.session_scope() as session:
        session.add(Metric(company_id=company, run_id=parallel, metric_name="other", value=999888))
    team.run()
    snap = memory.snapshot()
    assert snap["status"] == "done" and snap["sources"] == [source]
    assert "103" in team._known_numbers() and "999888" not in team._known_numbers()
    assert ms.get_run(run)["total_cost_yuan"] > 0
    steps = snap["fusion"]["steps"]
    assert [s["step"] for s in steps] == ["ceo.plan", "data_analyst", "extract_metrics",
                                          "report_writer", "ceo.synthesize", "number_audit"]
    failed = {"bad_plan": "ceo.plan", "audit_down": "number_audit"}.get(broken)
    for step in steps:
        assert step["outcome"] == ("unavailable" if step["step"] == failed else "fused")
        assert len(step["members"]) == 2 and len(step["evidence_sha256"]) == 64
    assert {s["step"] for s in experience.controls(company)["steps"]} == {
        s["step"] for s in steps if s["step"] != failed}
    assert snap["verification"]["numeric_audit"] == ("not_checked" if broken == "audit_down" else "passed")
    assert ("未完成数字核验" in snap["final_report"]) == (broken == "audit_down")
    assert "FOREIGN-CONTEXT" not in str(calls) and "PRIVATE-ROUTING" not in str(calls)
    assert not getattr(workflow_router("report", company, run), "fusion_enabled", False)


def test_scope_checks_precede_model_calls_and_status_access(owned, monkeypatch):
    company, run, memory = owned
    other = ms.get_or_create_company("other@example.test")
    with pytest.raises(LLMError):
        workflow_router("report", other, run, memory=memory)
    user = app.CUSTOMERS.create_account("Other", "other@example.test", "demo-password")
    private = SharedMemory("private", store_dir=memory.store_dir, owner_account_id=user["id"])
    with pytest.raises(LLMError):
        workflow_router("report", company, run, memory=private)
    monkeypatch.setitem(app.JOBS, "private", private)
    client = app.app.test_client()
    assert client.get("/api/status/private").status_code == 401
    monkeypatch.setattr(app, "_current_customer", lambda: {"id": "someone else"})
    assert client.get("/api/status/private").status_code == 403
    monkeypatch.setattr(app, "_current_customer", lambda: user)
    private.start_fusion_workflow("report", 1, [config.HAIKU])
    private.record_fusion_step({"step": "test", "usage": [{"input_tokens": 17}]})
    payload = client.get("/api/status/private").get_json()
    assert "owner_account_id" not in payload and "usage" not in payload["fusion"]["steps"][0]
    assert private.snapshot()["fusion"]["steps"][0]["usage"]


def test_unavailable_research_cannot_claim_live_search(owned, monkeypatch):
    company, run, memory = owned
    monkeypatch.setenv("FUSION_WORKFLOW_MODELS", config.DOMESTIC_MODEL)
    router = workflow_router("report", company, run, memory=memory)
    with pytest.raises(LLMError, match="unavailable"):
        router.complete("find sources", "latest reports", web_search=True, step="research_agent")
    assert router.last_fusion.answers == []


@pytest.mark.parametrize("answer, status", [("[]", "done"), ("bad JSON", "error")])
def test_import_distinguishes_empty_extraction_and_provider_failure(owned, monkeypatch, answer, status):
    company, _, _ = owned
    monkeypatch.setattr(providers, "gateway_chat", lambda *a, **kw: _reply(answer))
    job = {"files": [{"name": "old.csv"}], "status": "running", "done": 0, "cost": 0}
    app._run_import_job(job, "owner", company, [("old.csv", "empty history")])
    assert job["status"] == job["files"][0]["status"] == status
    assert job["cost"] > 0 and job["done"] == 1


@pytest.mark.parametrize("mode", ["success", "lost_ack", "crash"])
def test_delivery_replay_across_concurrent_workers(owned, monkeypatch, mode):
    company, run, _ = owned
    sends = []

    def sender(*args, **kwargs):
        sends.append(1)
        if mode == "crash":
            raise RuntimeError("crash after submission")
        if mode == "lost_ack":
            return False, delivery.DeliveryUncertain("timeout")
        return True, None

    def deliver(run_id):
        return delivery.deliver_report(
            company_id=company, run_id=run_id, channels=["email", "email"], pdf_path=None,
            report_markdown="# report", company_name="Owner", recipient_email="owner@example.test",
            occurrence="cash:2026-11-23")[0]

    monkeypatch.setattr(delivery, "send_email", sender)
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(deliver, [run] * 3))
    second_run = ms.create_run(company, "another attempt")
    expected = "sent" if mode == "success" else "unknown"
    assert deliver(second_run)["status"] == expected
    assert [row["status"] for row in ms.list_deliveries(company_id=company)] == [expected]
    assert len(sends) == 1


def test_run_limit_rejects_subsequent_steps_before_provider_calls(owned, monkeypatch):
    company, run, memory = owned
    monkeypatch.setenv("FUSION_MAX_STEPS_PER_RUN", "1")
    calls = []

    def gateway(*args, **kwargs):
        calls.append(1)
        return _reply("response")

    monkeypatch.setattr(providers, "gateway_chat", gateway)
    router = workflow_router("report", company, run, memory=memory)
    router.complete("role", "question")
    for _ in range(2):
        with pytest.raises(LLMError, match="limit"):
            router.complete("role", "question")
    assert len(calls) == 3
    assert memory.snapshot()["fusion"]["steps"][-1]["reason"] == "run_limit"


def test_reject_swapped_invoice_and_unbacked_import_value(owned, monkeypatch):
    first = "逾期发票 A ¥100.00【1】（到期日 2026-04-01）"
    second = "逾期发票 B ¥200.00【2】（到期日 2026-04-02）"
    check = verification.fact_validator([first, second], require_all=True)
    assert check(first + "\n" + second)
    assert not check(second)
    assert not check(first.replace("100", "200") + second.replace("200", "100"))
    assert not check(first + second + "\n额外收费 ¥500")
    company, _, _ = owned
    monkeypatch.setattr(providers, "gateway_chat",
                        lambda *a, **kw: _reply('[{"metric_name":"sales","value":1000}]'))
    job = {"files": [{"name": "old.csv"}], "status": "running", "done": 0, "cost": 0}
    app._run_import_job(job, "owner", company, [("old.csv", "sales 100")])
    assert job["status"] == "error" and not ms.known_numbers_for_company(company)


def test_ar_draft_and_cash_use_engine_labels_and_fallback(owned, monkeypatch):
    company, run, memory = owned
    ar = AROrchestrator(memory, {}, company_id=company, run_id=run)
    fact = "逾期发票 INV7 ¥800.00【1】（到期日 2026-05-01）"
    result = {"facts_block": [fact], "summary": {"逾期总额": 800}}
    facts = dict(result, tier="reminder", tier_cn="提醒", customer_name="甲公司", known_numbers=["800"])

    def gateway(model, messages, **kwargs):
        if "严格的数字核验助手" in messages[0]["content"]:
            return _reply("[]")
        return _reply(fact)

    monkeypatch.setattr(providers, "gateway_chat", gateway)
    assert fact in ar._write_report(result)
    assert ar._write_dunning_draft(facts, {}) == (fact, "")
    assert [s["step"] for s in ar.llm.trace] == ["ar.report", "number_audit", "ar.draft", "ar.draft_audit"]
    assert all(s["outcome"] == "fused" for s in ar.llm.trace)
    assert ms.list_deliveries(company_id=company) == []
    cash_run = ms.create_run(company, "cash", kind="cash_position")
    cash = CashPositionOrchestrator(SharedMemory("cash", store_dir=memory.store_dir),
                                    company_id=company, run_id=cash_run)
    cash_result = cash._compute()
    text = cash._write_report(cash_result)
    assert cash.llm.trace[0]["outcome"] == "unavailable"
    assert "INV7" not in text and all(f in text for f in cash_result["facts_block"])


@pytest.mark.parametrize("kind", sorted(REGISTRY))
def test_prioritization_only_returns_existing_exceptions(owned, monkeypatch, kind):
    company, _, memory = owned
    run = ms.create_run(company, kind, kind="crossborder")
    runner = CrossBorderRunner(memory, kind, {}, company_id=company, run_id=run)
    engine = {"exceptions": [{"ref": "A", "cause": "original"}, {"ref": "B", "cause": "second"}]}
    monkeypatch.setattr(providers, "gateway_chat", lambda *a, **kw: _reply('{"review_first":[2]}'))
    assert "second" in runner._review(engine)
    monkeypatch.setattr(providers, "gateway_chat", lambda *a, **kw: _reply('{"review_first":[3]}'))
    assert runner._review(engine) == ""
    assert runner._review({}) == ""
    assert [s["outcome"] for s in runner.review_router.trace] == ["fused", "unavailable"]


def test_market_intel_excludes_other_sellers_watchlist_and_unbacked_citations(owned, monkeypatch):
    company, _, memory = owned
    run = ms.create_run(company, "brief", kind="market_intel")
    item = {"title": "Public shipping news", "url": "https://example.test/article",
            "snippet": "", "publish_date": "2026-06-20", "section": "cost",
            "source_name": "paper", "topic_cn": "物流", "q_platform": "amazon"}
    pool = {"collected_at": "2026-06-21", "items_by_section": {"cost": [
        item, dict(item, title="Other seller keyword", q_keyword="private")]}}
    watchlist = {"platforms": ["amazon"]}
    brief = MarketIntelOrchestrator(memory, pool, watchlist, company_id=company, run_id=run)
    data = brief._personalize()
    assert "Public shipping news" in data["facts_block"]
    assert "Other seller keyword" not in data["facts_block"]
    assert not market_intel_engine._matches_watchlist({"q_competitor": "Other"}, [], [], "", [], [])
    bad = dict.fromkeys(["highlights", "policy", "cost", "demand", "competition"], "Invented【8】")
    monkeypatch.setattr(providers, "gateway_chat", lambda *a, **kw: _reply(json.dumps(bad)))
    report = brief._write_report(data)
    assert "Public shipping news" in report and "Invented" not in report
    assert brief.llm.last_fusion.outcome == "unavailable"


def test_scheduled_input_is_bound_to_its_company_and_legacy_job(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "UPLOAD_DIR", str(tmp_path))
    monkeypatch.setenv("TANGENT_WORKSPACE_ROOTS", str(tmp_path))
    pin = tmp_path / "cbsched" / "7" / "aaaa0123456789ab" / "orders.csv"
    pin.parent.mkdir(parents=True)
    pin.write_text("orders")
    assert app._fixed_file_path(str(pin), 7) == str(pin.resolve())
    assert app._fixed_file_path(str(pin), 8) is None
    legacy = tmp_path / "cbsched" / "bbbb0123456789ab" / "orders.csv"
    legacy.parent.mkdir()
    legacy.write_text("legacy orders")
    job = {"company_id": 7, "engine_kind": "threeflow",
           "fixed_file_paths": [{"role": "orders", "path": str(legacy)}]}
    assert app._fixed_file_path(str(legacy), 7) is None
    assert app._fixed_file_path(str(legacy), 8, stored_job=job) is None
    assert app._fixed_file_path(str(legacy), 7, stored_job=job) == str(legacy.resolve())


def test_cron_workers_agree_on_the_same_occurrence(owned, monkeypatch):
    from datetime import datetime, timezone
    from agent_team import scheduler

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 6, 1, 0, 12, tzinfo=timezone.utc)

    monkeypatch.setattr(scheduler, "datetime", Clock)
    company, _, _ = owned
    job = ms.create_scheduled_job(company, "test", "0 8 * * *")
    received = []
    for _ in range(2):
        scheduler.ReportScheduler(received.append)._fire(job)
    assert len(received) == 2
    assert received[0]["occurrence"] == received[1]["occurrence"] == "2026-06-01T08:00:00+08:00"


def test_simultaneous_drafts_share_one_review_item(owned):
    company, run, _ = owned

    def draft(_):
        return ms.record_dunning_draft(company, "buyer", "reminder", run_id=run, draft_body="draft")

    with ThreadPoolExecutor(max_workers=3) as pool:
        drafts = list(pool.map(draft, range(3)))
    assert len({row["id"] for row in drafts}) == 1
    assert len(ms.list_dunning_messages(company)) == 1
