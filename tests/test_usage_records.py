"""
test_usage_records.py — 使用记录 (docs/usage-records.md): what is written down, and what never is.

  - Nothing is recorded for an account that has not seen the current notice, nor while its switch
    is off, nor with USAGE_RECORDS=0. A new version of the notice asks again.
  - Pages, actions, uploads, model calls, runs and errors are recorded for the right account.
  - What was typed, file names, product names, messages of errors and unknown words are nowhere.
  - A failure to record never breaks the request; a request that is refused is told apart.
  - Old records go every night, all of them at a click.

Network-free, no real model. Run from the project root:

    .venv/bin/python -m pytest tests/test_usage_records.py -v
"""
import io
import json
import os
import sys
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (acq_writer, config, db, metrics_store, model_keys, providers,  # noqa: E402
                        usage)
from agent_team.customers import CustomerStore  # noqa: E402
from agent_team.db import Base  # noqa: E402
from agent_team.models import (RUN_FAILED, RUN_KIND_REPORT, RUN_SUCCEEDED, SalesTotal,  # noqa: E402
                               UsageChoice, UsageEvent, UsageModelCall)
from agent_team.operator_items import business_today  # noqa: E402
from tests import test_acquisition as costs  # noqa: E402
from tests.test_chat import OWN, Model, _say  # noqa: E402

NOTICE = usage.pack()["notice"]
TABLES = ("usage_choices", "usage_events", "usage_model_calls", "sales_totals")
SECRET = "purple-elephant"


@pytest.fixture
def site(tmp_path, monkeypatch):
    """A fresh install whose files are all in one place."""
    db.init_db(str(tmp_path / "brain.db"))
    for name in ("DATA_DIR", "UPLOAD_DIR", "OUTPUT_DIR", "MEMORY_DIR"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
        if hasattr(app, name):
            monkeypatch.setattr(app, name, str(tmp_path / name.lower()))
    data = str(tmp_path / "data_dir")
    monkeypatch.setattr(metrics_store, "DATA_DIR", data)
    monkeypatch.setattr(metrics_store, "UPLOADS_DIR", os.path.join(data, "uploads"))
    monkeypatch.setattr(metrics_store, "REPORTS_DIR", os.path.join(data, "reports"))
    monkeypatch.setattr(app, "CUSTOMERS", CustomerStore())
    monkeypatch.setenv("SIGNUP_ALLOWED_EMAILS", "b@example.com,c@example.com")
    return tmp_path


def sign_up(email, notice=NOTICE):
    client = app.app.test_client()
    r = client.post("/api/signup", json={"name": email[0], "email": email, "password": "password1",
                                         **({"notice": notice} if notice else {})})
    assert r.status_code == 200, r.get_json()
    return client


@pytest.fixture
def seller(site):
    return sign_up("a@example.com")


def events(**of):
    with db.session_scope() as s:
        rows = s.query(UsageEvent).filter_by(**of).order_by(UsageEvent.id).all()
        s.expunge_all()
        return rows


def names(**of):
    return [e.name for e in events(**of)]


def calls():
    with db.session_scope() as s:
        rows = s.query(UsageModelCall).order_by(UsageModelCall.id).all()
        s.expunge_all()
        return rows


def everything():
    """All that is recorded, as one text."""
    with db.session_scope() as s:
        return json.dumps([[str(v) for v in row] for name in TABLES
                           for row in s.execute(select(Base.metadata.tables[name]))])


def switch(client, on, place="settings"):
    r = client.post("/api/usage", json={"recording": on, "place": place})
    assert r.status_code == 200, r.get_json()
    return r.get_json()


# ---- asked first -----------------------------------------------------------------------------
def test_sign_up_with_the_notice_starts_recording(site):
    client = sign_up("a@example.com")
    standing = client.get("/api/usage").get_json()
    assert standing["recording"] and standing["asked"] and standing["is_owner"]
    assert names() == ["sign_up"]


@pytest.mark.parametrize("notice", [None, "2020-01-01", "", 5], ids=["none", "old", "blank", "number"])
def test_without_the_current_notice_nothing_is_recorded(site, notice):
    client = sign_up("a@example.com", notice)
    client.post("/api/usage/page", json={"path": "/chat"})
    client.post("/api/chat/ready", json={"topic": "today"})
    standing = client.get("/api/usage").get_json()
    assert not standing["recording"] and not standing["asked"]
    assert not events()


def test_an_older_account_is_asked_and_decides(site):
    client = sign_up("a@example.com", None)
    assert switch(client, True, "notice")["recording"]
    client.post("/api/usage/page", json={"path": "/chat"})
    assert names() == ["/chat"]


def test_switched_off_nothing_more_is_recorded(seller):
    before = len(events())
    standing = switch(seller, False)
    assert standing["asked"] and not standing["recording"]
    seller.post("/api/usage/page", json={"path": "/chat"})
    seller.post("/api/chat/ready", json={"topic": "today"})
    assert len(events()) == before
    with db.session_scope() as s:
        assert [(c.recording, c.place) for c in s.query(UsageChoice).order_by(UsageChoice.id)] == [
            (True, "signup"), (False, "settings")]


def test_a_new_notice_asks_again(seller, monkeypatch):
    changed = {**usage.pack(), "notice": "2099-01-01"}
    monkeypatch.setattr(usage, "pack", lambda: changed)
    before = len(events())
    seller.post("/api/usage/page", json={"path": "/chat"})
    assert len(events()) == before
    assert not seller.get("/api/usage").get_json()["asked"]


def test_an_install_can_do_without(site, monkeypatch):
    monkeypatch.setenv("USAGE_RECORDS", "0")
    client = sign_up("a@example.com")
    client.post("/api/usage/page", json={"path": "/chat"})
    assert not events()
    standing = client.get("/api/usage").get_json()
    assert not standing["available"] and not standing["recording"]
    assert client.get("/api/meta").get_json()["usage"]["notice"] is None


def test_the_answer_has_to_be_an_answer(seller):
    for body in ({}, {"recording": "yes", "place": "settings"}, {"recording": 1, "place": "notice"},
                 {"recording": True, "place": "signup"}, {"recording": True, "place": "x"}):
        assert seller.post("/api/usage", json=body).status_code == 400, body
    for method, path in (("GET", "/api/usage"), ("POST", "/api/usage"), ("DELETE", "/api/usage"),
                         ("POST", "/api/usage/page")):
        assert app.app.test_client().open(path, method=method, json={}).status_code == 401


# ---- what happened ---------------------------------------------------------------------------
def test_pages_are_recorded_without_numbers_and_only_from_the_list(seller):
    for path in ("/chat", "/chat/12", f"/chat?q={SECRET}", f"/{SECRET}", "/owner", None):
        assert seller.post("/api/usage/page", json={"path": path}).status_code == 204
    assert names(kind="page") == ["/chat", "/chat"]


def test_actions_carry_time_outcome_and_day(seller):
    seller.post("/api/chat/ready", json={"topic": "today"})
    seller.post("/api/chat/ready", json={"topic": "nope"})
    seller.get("/api/chat")
    good, bad = events(name="chat_report")
    assert (good.ok, good.status, good.day) == (True, 200, business_today())
    assert good.took_ms >= 0 and good.created_at
    assert not bad.ok and 400 <= bad.status < 500
    assert good.company_id == bad.company_id


def test_signing_in_is_recorded_and_a_wrong_password_is_nobodys(seller):
    other = app.app.test_client()
    assert other.post("/api/login", json={"email": "a@example.com", "password": "no"}).status_code == 401
    assert names() == ["sign_up"]
    other.post("/api/login", json={"email": "a@example.com", "password": "password1"})
    assert names() == ["sign_up", "sign_in"]


def test_each_account_has_its_own_records(seller):
    other = sign_up("b@example.com")
    other.post("/api/usage/page", json={"path": "/today"})
    of = {e.company_id for e in events(name="/today")}
    assert len(of) == 1 and of.isdisjoint({e.company_id for e in events(name="sign_up")[:1]})


def test_uploads_are_counted_weighed_and_never_named(seller):
    raw = costs._xlsx(["Amazon", "B0ABCD1234", SECRET, "USD", 25, 6, 4.25, 15, 5])
    r = seller.post("/api/chat/files", data={"files": [(io.BytesIO(raw), f"{SECRET}.xlsx")]})
    assert r.status_code == 200, r.get_json()
    r = seller.post("/api/acquisition/products/import", data={
        "file": (io.BytesIO(raw), f"{SECRET}.xlsx")})
    chat, page = events(name="chat_files")[0], events(name="costs_file")[0]
    assert (chat.files, chat.file_kinds) == (1, "costs")
    assert (page.files, page.file_kinds) == (1, "xlsx")
    assert chat.file_bytes >= len(raw)
    assert SECRET not in everything()


def test_an_odd_file_ending_is_not_kept(seller):
    seller.post("/api/chat/files", data={"files": [(io.BytesIO(b"x"), f"a.{SECRET}")]})
    (row,) = events(name="chat_files")
    assert not row.ok and row.files == 1 and row.file_kinds is None
    assert SECRET not in everything()


def test_a_question_back_is_no_upload(seller, monkeypatch):
    from agent_team import chat, chat_files

    def ask(*_args):
        raise chat_files.Question("currency:ads", "?", [])
    monkeypatch.setattr(chat, "files", ask)
    r = seller.post("/api/chat/files", data={"files": [(io.BytesIO(b"x"), "a.csv")]})
    assert "ask" in r.get_json() and not events(name="chat_files")


def test_a_failure_keeps_the_class_of_the_error_and_not_its_text(seller, monkeypatch):
    def fail(*_args, **_kwargs):
        raise KeyError(SECRET)
    monkeypatch.setitem(app.app.config, "PROPAGATE_EXCEPTIONS", False)
    monkeypatch.setattr(app.chat, "ready", fail)
    monkeypatch.setattr(app.chat, "home", fail)
    assert seller.post("/api/chat/ready", json={"topic": "today"}).status_code == 500
    assert seller.get("/api/chat").status_code == 500
    action, other = events(name="chat_report")[0], events(kind="error")[0]
    assert (action.reason, action.status, action.ok) == ("KeyError", 500, False)
    assert (other.name, other.reason) == ("chat_home", "KeyError")
    assert SECRET not in everything()


def test_a_refusal_keeps_the_code_of_the_app(seller):
    r = seller.post("/api/chat/ask", json={"question": f"why is {SECRET} so slow"})
    assert r.get_json()["code"] == "no_models_configured"
    (row,) = events(name="chat_question")
    assert row.reason == "no_models_configured" and row.status == r.status_code
    assert SECRET not in everything()


def test_too_many_requests_do_not_fill_the_table(seller, monkeypatch):
    from werkzeug.exceptions import TooManyRequests

    def stop(*_args):
        raise TooManyRequests()
    monkeypatch.setattr(app.chat, "ready", stop)
    assert seller.post("/api/chat/ready", json={"topic": "today"}).status_code == 429
    assert not events(name="chat_report")


@pytest.mark.parametrize("broken", ["pack", "recorded", "business_today"])
def test_a_fault_in_recording_breaks_nothing(seller, monkeypatch, broken):
    def fail(*_args, **_kwargs):
        raise RuntimeError("no")
    monkeypatch.setattr(usage, broken, fail)
    assert seller.post("/api/chat/ready", json={"topic": "today"}).status_code == 200
    assert seller.post("/api/usage/page", json={"path": "/chat"}).status_code == 204


# ---- background work and models ----------------------------------------------------------------
def _company():
    return metrics_store.get_or_create_company("a@example.com")


def test_a_run_is_recorded_once_when_it_ends(seller):
    good = metrics_store.create_run(_company(), SECRET)
    bad = metrics_store.create_run(_company(), SECRET)
    assert not events(kind="run")
    metrics_store.finish_run(good, RUN_SUCCEEDED, report_path=SECRET)
    metrics_store.finish_run(good, RUN_SUCCEEDED, total_cost_yuan=1)
    metrics_store.finish_run(bad, RUN_FAILED)
    assert [(e.name, e.ok, e.reason) for e in events(kind="run")] == [
        (RUN_KIND_REPORT, True, None), (RUN_KIND_REPORT, False, "failed")]
    assert all(e.took_ms is not None for e in events(kind="run"))
    assert SECRET not in everything()


def test_a_model_call_knows_account_work_price_and_whose_key(seller):
    run = metrics_store.create_run(_company(), "x")
    known = config.MODEL_CHOICES[0]["id"]
    usage.model_call(run, known, 1000, 200)
    usage.model_call(run, "a-model-of-tomorrow", 10, 20)
    usage.model_call(None, known, 1, 1)
    first, second = calls()
    assert (first.work, first.provider, first.own_key) == ("report", config.provider_for(known), False)
    assert (first.input_tokens, first.output_tokens) == (1000, 200)
    assert first.cost_cny == round(Decimal(str(config.cost_cny(known, 1000, 200))), 6)
    assert second.cost_cny is None              # unknown is not free


def test_a_typed_question_records_its_call_on_the_sellers_key(seller, monkeypatch):
    model_keys._store("a@example.com", "qwen", "cn", OWN, True)
    fake = Model(_say("今天没有要做的事。"))
    fake.keys = []

    class Now:
        def __init__(self, target, kwargs, daemon):
            self.start = lambda: target(**kwargs)

    def router(listener):
        fake.listener = listener
        fake.keys.append(providers.own_providers())
        return fake
    monkeypatch.setattr(app.threading, "Thread", Now)
    monkeypatch.setattr(acq_writer, "router", router)
    r = seller.post("/api/chat/ask", json={"question": f"{SECRET} 怎么样？"})
    assert r.status_code == 202, r.get_json()
    found = calls()
    assert found and {(c.work, c.provider, c.own_key) for c in found} == {("chat", "qwen", True)}
    assert events(name="chat_question")[0].ok and SECRET not in everything()


def test_an_answer_of_several_models_is_taken_from_the_conversation(seller):
    customer = seller.get("/api/me").get_json()["customer"]
    chat = metrics_store.create_fusion_conversation(customer["id"])
    metrics_store.append_fusion_message(chat, "user", SECRET)
    metrics_store.append_fusion_message(chat, "assistant", SECRET, models_used=["a", "b"],
                                        input_tokens=30, output_tokens=40, cost_yuan=0.5)
    usage.joint_answer(_company(), customer["id"], chat)
    usage.joint_answer(_company(), "cus_somebody", chat)
    (row,) = calls()
    assert (row.work, row.model, row.provider) == ("fusion", "several", None)
    assert (row.input_tokens, row.output_tokens, row.cost_cny) == (30, 40, Decimal("0.5"))
    assert SECRET not in everything()


def test_switched_off_no_call_and_no_run_is_recorded(seller):
    run = metrics_store.create_run(_company(), "x")
    switch(seller, False)
    usage.model_call(run, config.MODEL_CHOICES[0]["id"], 1, 1)
    metrics_store.finish_run(run, RUN_SUCCEEDED)
    assert not calls() and not events(kind="run")


# ---- how long ----------------------------------------------------------------------------------
def test_old_records_go_every_night(seller, monkeypatch):
    monkeypatch.setenv("USAGE_KEEP_DAYS", "30")
    today = business_today()
    with db.session_scope() as s:
        cid = s.query(UsageChoice.company_id).scalar()
        for ago in (30, 31, 400):
            day = today - timedelta(days=ago)
            s.add(UsageEvent(company_id=cid, kind="page", name="/chat", ok=True, day=day))
            s.add(UsageModelCall(company_id=cid, work="chat", model="m", day=day))
            s.add(SalesTotal(company_id=cid, source="ads", platform="amazon", currency="USD",
                             date_from=day, date_to=day))
    assert usage.prune() == 6
    assert [e.day for e in events(kind="page")] == [today - timedelta(days=30)]


def test_the_seller_can_delete_what_was_recorded(seller):
    other = sign_up("b@example.com")
    seller.post("/api/usage/page", json={"path": "/chat"})
    other.post("/api/usage/page", json={"path": "/today"})
    r = seller.delete("/api/usage")
    assert r.status_code == 200 and r.get_json()["recording"]       # the switch stays where it was
    assert names() == ["sign_up", "/today"]                         # those of the other account


def test_the_nightly_job_is_registered():
    class Jobs(dict):
        def add_system_job(self, name, func, cron):
            self[name] = func
    jobs = Jobs()
    app.register_system_jobs(jobs)
    assert jobs["usage-nightly"] is app._run_usage_nightly
