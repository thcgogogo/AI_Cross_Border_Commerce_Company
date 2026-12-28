"""
test_owner_usage.py — 使用记录 (docs/usage-records.md): /owner, the one page the owner reads.

  - Only the owner gets the figures and the downloads: the first account, or the one of
    OWNER_EMAIL, and nobody when that address is no account.
  - Accounts that are not recorded are named as such and never shown as zero use.
  - Visits, minutes, uploads, costs by who pays, unknown prices, failures and refusals, and the
    sales as each file knows them, over a period and for one account.
  - A name a seller chose cannot become a formula in the downloaded table.

Network-free. Run from the project root:

    .venv/bin/python -m pytest tests/test_owner_usage.py -v
"""
import csv
import io
import os
import sys
from datetime import datetime, timedelta

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import config, db, metrics_store, usage, usage_report  # noqa: E402
from agent_team.models import SalesTotal, UsageEvent, UsageModelCall  # noqa: E402
from agent_team.operator_items import business_today  # noqa: E402
from tests.test_usage_records import seller, sign_up, site, switch  # noqa: E402, F401

TODAY = business_today()
MODEL = config.MODEL_CHOICES[0]


def _company(email):
    return metrics_store.get_or_create_company(email)


def _look(client, **of):
    r = client.get("/api/owner/usage", query_string=of)
    assert r.status_code == 200, r.get_json()
    return r.get_json()


def _of(data, email):
    return next(a for a in data["accounts"] if a["email"] == email)


def _event(cid, name="/chat", kind="page", at=None, ago=0, **of):
    with db.session_scope() as s:
        s.add(UsageEvent(company_id=cid, name=name, kind=kind, ok=of.pop("ok", True),
                         day=TODAY - timedelta(days=ago),
                         created_at=at or datetime.utcnow() - timedelta(days=ago), **of))


# ---- who may see it ------------------------------------------------------------------------------
def test_only_the_first_account_sees_it(seller):
    other = sign_up("b@example.com")
    for path in ("/api/owner/usage", "/api/owner/usage/csv?table=accounts"):
        assert seller.get(path).status_code == 200
        r = other.get(path)
        assert r.status_code == 403 and r.get_json()["code"] == "owner_only"
        assert "a@example.com" not in r.get_data(as_text=True)
        assert app.app.test_client().get(path).status_code == 401
    assert seller.get("/api/usage").get_json()["is_owner"]
    assert not other.get("/api/usage").get_json()["is_owner"]


def test_owner_email_names_another_account_or_nobody(seller, monkeypatch):
    other = sign_up("b@example.com")
    monkeypatch.setenv("OWNER_EMAIL", " B@Example.com ")
    assert other.get("/api/owner/usage").status_code == 200
    assert seller.get("/api/owner/usage").status_code == 403
    monkeypatch.setenv("OWNER_EMAIL", "typing-error@example.com")
    assert {c.get("/api/owner/usage").status_code for c in (seller, other)} == {403}


# ---- the accounts --------------------------------------------------------------------------------
def test_an_account_that_is_not_recorded_shows_no_figures(seller):
    sign_up("b@example.com", None)
    off = sign_up("c@example.com")
    off.delete("/api/usage")
    switch(off, False)
    data = _look(seller)
    assert [(a["email"][0], a["state"]) for a in data["accounts"]] == [
        ("a", "recorded"), ("b", "not asked"), ("c", "off")]
    assert _of(data, "b@example.com")["use"] is None and _of(data, "c@example.com")["use"] is None
    assert data["totals"]["accounts"] == 3 and data["totals"]["recorded"] == 1


def test_visits_and_minutes():
    at = datetime(2026, 6, 1, 9)
    gap, last = timedelta(minutes=30), timedelta(minutes=1)
    assert usage_report.visits([], gap, last) == (0, 0)
    assert usage_report.visits([at], gap, last) == (1, 1)
    times = [at + timedelta(minutes=m) for m in (0, 10, 40, 71, 75)]
    assert usage_report.visits(times, gap, last) == (2, 40 + 1 + 4 + 1)


def test_the_use_of_one_account(seller):
    cid, noon = _company("a@example.com"), datetime.utcnow().replace(hour=12) - timedelta(days=2)
    seller.delete("/api/usage")
    for minute in (0, 20, 90):
        _event(cid, at=noon + timedelta(minutes=minute), ago=2)
    _event(cid, "sign_in", "action", at=noon, ago=2)
    _event(cid, "chat_files", "action", at=noon + timedelta(minutes=95), ago=2, files=3,
           file_kinds="ads,costs", status=200)
    _event(cid, "chat_files", "action", at=noon + timedelta(minutes=96), ago=2, files=1, ok=False,
           status=400)
    _event(cid, "report", "run", ago=1, ok=False, reason="failed")      # a schedule, not a person
    use = _of(_look(seller), "a@example.com")["use"]
    assert (use["visits"], use["minutes"], use["active_days"]) == (2, 20 + 1 + 6 + 1, 1)
    assert (use["actions"], use["files"], use["failed"], use["refused"]) == (3, 4, 1, 1)
    assert use["last_sign_in"].startswith(noon.isoformat()[:16]) and use["last_seen"].endswith("Z")
    assert _look(seller)["file_kinds"] == [{"name": "Cost sheet", "count": 1},
                                           {"name": "Search term report", "count": 1}]


def test_one_account_by_itself(seller):
    sign_up("b@example.com")
    mine, yours = _company("a@example.com"), _company("b@example.com")
    _event(yours, "/today")
    data = _look(seller, account=yours)
    assert [a["email"] for a in data["accounts"]] == ["b@example.com"] == [data["account"]["email"]]
    assert [s["name"] for s in data["steps"]] == ["Today", "Signed up"]
    assert data["totals"]["active"] == 1 and not _look(seller)["steps"]
    assert _look(seller, account=mine)["steps"][0]["name"] == "Signed up"
    assert seller.get("/api/owner/usage?account=999").status_code == 404


def test_a_period(seller):
    cid = _company("a@example.com")
    seller.delete("/api/usage")
    _event(cid, ago=6)
    _event(cid, ago=7)
    _event(cid, ago=29)
    _event(cid, ago=30)
    of = lambda days: _look(seller, days=days)
    assert [p["count"] for p in of(7)["pages"]] == [1] and of(30)["pages"][0]["count"] == 3
    assert of(90)["pages"][0]["count"] == 4 and of(12345)["days"] == 30
    spans = of(7)["spans"]
    assert [s["from"] for s in spans] == [s["to"] for s in spans] == [
        (TODAY - timedelta(days=n)).isoformat() for n in range(6, -1, -1)]
    assert [s["active"] for s in spans] == [1, 0, 0, 0, 0, 0, 0]


def test_a_year_is_shown_in_weeks_and_an_account_counts_once_in_each(seller):
    seller.delete("/api/usage")
    for ago in (0, 1, 6, 7, 363, 364):
        _event(_company("a@example.com"), "chat_report", "action", ago=ago)
    spans = _look(seller, days=364)["spans"]
    assert len(spans) == 52 and spans[-1]["to"] == TODAY.isoformat()
    assert [(s["active"], s["actions"]) for s in (spans[-1], spans[-2], spans[0], spans[1])] == [
        (1, 3), (1, 1), (1, 1), (0, 0)]


# ---- features, models, errors ----------------------------------------------------------------------
def test_features_nobody_used_are_listed_too(seller):
    data = _look(seller)
    assert len(data["features"]) == len(usage.actions())
    counts = {f["key"]: f["count"] for f in data["features"]}
    assert counts["sign_up"] == 1 and counts["videos_make"] == 0


def test_model_costs_by_who_pays_and_unknown_prices(seller):
    cid = _company("a@example.com")
    with db.session_scope() as s:
        for own, cost, model in ((True, "0.25", MODEL["id"]), (True, "0.5", MODEL["id"]),
                                 (False, "0.0042", MODEL["id"]), (False, None, "tomorrow")):
            s.add(UsageModelCall(company_id=cid, work="chat", provider=MODEL["provider"], model=model,
                                 own_key=own, input_tokens=10, output_tokens=5, cost_cny=cost,
                                 day=TODAY))
    data = _look(seller)
    totals = data["totals"]
    assert (totals["calls"], totals["cost_own"], totals["cost_site"], totals["unpriced"]) == (
        4, "0.75", "0.0042", 1)
    assert data["accounts"][0]["use"]["cost_own"] == "0.75"
    assert [(m["model"], m["own_key"], m["calls"], m["cost"], m["unpriced"])
            for m in data["models"]] == [(MODEL["label"], True, 2, "0.75", 0),
                                         (MODEL["label"], False, 1, "0.0042", 0),
                                         ("tomorrow", False, 1, "0.00", 1)]
    assert data["work"] == [{"name": "Answer in the chat", "calls": 4, "cost": "0.75", "unpriced": 1}]


def test_failures_are_told_from_refusals(seller):
    cid = _company("a@example.com")
    for _ in range(2):
        _event(cid, "chat_report", "action", ok=False, status=500, reason="KeyError")
    _event(cid, "ads_file", "action", ok=False, status=400)
    _event(cid, "chat_home", "error", ok=False, status=500, reason="OSError")
    data = _look(seller)
    assert (data["totals"]["failed"], data["totals"]["refused"]) == (3, 1)
    found = {(p["name"], p["reason"], p["count"]) for p in data["problems"]}
    assert found == {("Opened a ready-made report", "KeyError", 2), ("Uploaded ad reports", "", 1),
                     ("chat_home", "OSError", 1)}
    assert len(data["newest_errors"]) == 3
    assert {e["email"] for e in data["newest_errors"]} == {"a@example.com"}


# ---- sales -----------------------------------------------------------------------------------------
def _sales(cid, **of):
    with db.session_scope() as s:
        s.add(SalesTotal(company_id=cid, **{
            "source": "ads", "platform": "amazon", "currency": "USD", "month": TODAY.replace(day=1),
            "date_from": TODAY, "date_to": TODAY, **of}))


def test_sales_say_what_they_are_and_what_is_unknown(seller):
    cid = _company("a@example.com")
    _sales(cid, sales=100, orders=4)
    _sales(cid, source="traffic", month=None, sales=None, units=7)
    first, second = _look(seller)["sales"]
    assert (first["source"], first["sales"], first["orders"], first["refunds"]) == (
        "Ad sales", "100.00", 4, None)
    assert "missing" in first["about"] and first["month"] == TODAY.isoformat()[:7]
    assert (second["source"], second["month"], second["sales"], second["units"]) == (
        "Traffic report", None, None, 7)
    assert "sales" not in _look(seller)["totals"]           # no sum over sources or currencies


# ---- downloads ---------------------------------------------------------------------------------------
def _csv(client, table, **of):
    r = client.get("/api/owner/usage/csv", query_string={"table": table, **of})
    assert r.status_code == 200 and r.mimetype == "text/csv"
    return list(csv.reader(io.StringIO(r.get_data().decode("utf-8-sig"))))


def test_every_table_can_be_downloaded(seller):
    _sales(_company("a@example.com"), sales=100, orders=4)
    for table in usage_report.TABLES:
        rows = _csv(seller, table)
        assert len({len(r) for r in rows}) == 1, table
    assert _csv(seller, "accounts")[1][:2] == ["a@example.com", "a"]
    sold = dict(zip(*_csv(seller, "sales")))
    assert (sold["Sales"], sold["Refunds"]) == ("100.00", "")
    assert seller.get("/api/owner/usage/csv?table=nope").status_code == 404
    assert seller.get("/api/owner/usage/csv").status_code == 404


def test_a_name_cannot_be_a_formula(site):
    client = app.app.test_client()
    client.post("/api/signup", json={"name": '=HYPERLINK("http://x")', "email": "a@example.com",
                                     "password": "password1", "company": "@cmd"})
    row = _csv(client, "accounts")[1]
    assert row[1] == '\'=HYPERLINK("http://x")' and row[2] == "'@cmd"
    assert [usage_report._cell(v) for v in ("-5.20", -5, "-cmd", "+49", None, 0, "ok")] == [
        "-5.20", "-5", "'-cmd", "'+49", "", "0", "ok"]
