"""Isolation and feedback-only scoring for an opt-in private experience base."""
import json

import pytest

import app
from agent_team import db, experience as ex, metrics_store as ms


@pytest.fixture()
def demo(tmp_path):
    db.init_db(str(tmp_path / "brain.db"))
    company = ms.get_or_create_company("owner@example.com")
    run = ms.create_run(company, "Weekly figures")
    fb = ms.record_feedback(company, run, "Report", "down", "Always separate refund and fee evidence.")
    return company, run, fb


def test_learning_is_frozen_until_operator_and_account_opt_in(demo, monkeypatch):
    company, run, _ = demo
    messages = [{"role": "user", "content": "refund"}]
    monkeypatch.delenv("EVOLVER_ENABLED", raising=False)
    assert ex.with_principles(company, run, "report", "writer", messages) == (messages, [])
    ex.record_use(company, run, "report", "writer", [], model="example")
    assert ex.controls(company)["steps"] == []
    monkeypatch.setenv("EVOLVER_ENABLED", "1")
    ex.record_use(company, run, "report", "writer", [], model="example")
    assert ex.controls(company)["steps"] == []


def test_feedback_principle_provenance_and_explicit_application(demo, monkeypatch):
    monkeypatch.setenv("EVOLVER_ENABLED", "1")
    c, run, feedback = demo
    other = ms.get_or_create_company("other@example.com")
    other_run = ms.create_run(other, "Weekly figures")
    for company in (c, other):
        ex.set_consent(company, True)
    ex.record_use(c, run, "report", "writer", [], model="original-writer")
    assert ex.submit_correction(c, feedback, "writer") == "queued"
    with pytest.raises(ValueError):
        ex.submit_correction(other, feedback, "writer")
    with pytest.raises(ValueError):
        ex.submit_correction(c, feedback, "analyst")
    def distill(model, messages):
        assert model == "original-writer"
        assert "Always separate refund and fee evidence." in messages[-1]["content"]
        assert "Weekly figures" not in str(messages)
        return json.dumps({"principle": "Separate refund evidence from fee evidence.",
                           "triples": [["refund", "check", "separate fee evidence"]],
                           "equivalent_id": None})
    assert ex.distill_one(c, distill) == "complete"
    assert ex.distill_one(c, distill) is None
    messages = [{"role": "user", "content": "New refund report"}]
    assert not ex.with_principles(other, other_run, "report", "writer", messages)[1]
    assert not ex.with_principles(c, run, "ar", "writer", messages)[1]
    run2 = ms.create_run(c, "Another report")
    enriched, ids = ex.with_principles(c, run2, "report", "writer", messages)
    assert "Separate refund evidence" in enriched[0]["content"]
    pid, = ids
    with pytest.raises(ValueError):
        ex.rate_application(c, run2, "writer", pid, True)
    ex.record_use(c, run2, "report", "writer", ids, model="original-writer")
    assert ex.controls(c)["principles"][0]["utility"] == 0.5
    for _ in range(2):
        ex.rate_application(c, run2, "writer", pid, True)
    assert ex.controls(c)["principles"][0]["helpful"] == 1
    with pytest.raises(ValueError):
        ex.rate_application(other, run2, "writer", pid, True)
    ex.controls(c, pid=pid, enabled=False)
    assert not ex.with_principles(c, run2, "report", "writer", messages)[1]
    ex.controls(c, forget=True)
    assert not ex.controls(c)["enabled"] and not ex.controls(c)["corrections"]


def test_revoke_during_distill_drops_result(demo, monkeypatch):
    monkeypatch.setenv("EVOLVER_ENABLED", "1")
    company, run, feedback = demo
    ex.set_consent(company, True)
    ex.record_use(company, run, "report", "writer", [], model="m")
    ex.submit_correction(company, feedback, "writer")
    def revoke(*args):
        ex.set_consent(company, False)
        return json.dumps({"principle": "Group refund rows.", "triples": [["a", "b", "c"]],
                           "equivalent_id": None})
    assert ex.distill_one(company, revoke) == "cancelled"
    assert ex.controls(company)["principles"] == []


def test_web_controls_use_session_owner_and_require_applied_feedback(demo, monkeypatch):
    company, run, fid = demo
    other = ms.get_or_create_company("second@example.test")
    endpoint = "/api/company-brain/experience"
    client = app.app.test_client()
    assert client.get(endpoint).status_code == 401
    monkeypatch.setenv("EVOLVER_ENABLED", "1")
    monkeypatch.setenv("FUSION_WORKFLOWS", "report")
    monkeypatch.setattr(app, "_brain_company", lambda: ({"id": "owner"}, company))
    consent = {"action": "consent", "enabled": True, "company_id": other}
    assert client.post(endpoint, json=consent).get_json()["enabled"]
    assert not ex.controls(other)["enabled"]
    ex.record_use(company, run, "report", "report_writer", [], model="original")
    correction = {"action": "correct", "step": "report_writer", "feedback_id": fid}
    assert client.post(endpoint, json=correction).get_json()["corrections"][0]["state"] == "queued"
    result = {"principle": "Separate fees from refunds.", "triples": [["refund", "check", "fees"]],
              "equivalent_id": None}
    assert ex.distill_one(company, lambda *a: json.dumps(result)) == "complete"
    second = ms.create_run(company, "refunds")
    messages = [{"role": "user", "content": "cash projection"}]
    assert ex.with_principles(company, second, "report", "report_writer", messages)[1] == []
    messages = [{"role": "user", "content": "refund"}]
    _, ids = ex.with_principles(company, second, "report", "report_writer", messages)
    ex.record_use(company, second, "report", "report_writer", ids, model="original")
    rating = {"action": "rate", "step": "report_writer", "run_id": second,
              "principle_id": ids[0], "helpful": True}
    assert client.post(endpoint, json=rating).status_code == 400
    rating["applied"] = True
    assert client.post(endpoint, json=rating).get_json()["principles"][0]["helpful"] == 1
    monkeypatch.setattr(app, "_brain_company", lambda: ({"id": "second"}, other))
    assert client.get(endpoint).get_json()["principles"] == []
    assert client.delete(endpoint, json={"principle_id": ids[0]}).status_code == 400
    assert len(ex.controls(company)["principles"]) == 1
