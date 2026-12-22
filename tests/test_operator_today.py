"""
test_operator_today.py — daily operator, step 3: the morning page (/today).

  - GET /api/today: the cash line, the top five ranked open items, what changed since
    the last visit (new, worse, reopened, resolved and which upload closed it), held
    closures and out-of-window items, everything else grouped by source, freshness;
  - the actions: each one classifies the item's newest worklist row with the old page's
    label (so learned rules keep working) and decides the item; a classify on an old
    worklist page decides the item too, so the two views never disagree;
  - snooze 3 or 7 days, undo a closure, confirm or reject a held batch, history;
  - sign-in, company scoping, and that no amount is ever totalled across sources.

Hermetic: hand-built engine results, no network, no model calls.

    .venv/bin/python -m pytest tests/test_operator_today.py -v
"""
import os
import sys
from datetime import date, datetime, timedelta

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (ar_aging_engine, ar_templates, db,  # noqa: E402
                        metrics_store as ms, operator_items, operator_today)
from agent_team.customers import CustomerStore  # noqa: E402
from agent_team.models import (RUN_KIND_AR, RUN_KIND_RECON, CrossBorderFlag,  # noqa: E402
                               OperatorItem, UploadCoverage)

D0 = date.today() - timedelta(days=3)
A, B = "a@corp.com", "b@corp.com"


@pytest.fixture
def fresh_db(tmp_path, monkeypatch):
    db.init_db(str(tmp_path / "brain.db"))
    store = CustomerStore()       # one account; the isolation test adds a second
    store.create_account(name="a", email=A, password="password1")
    monkeypatch.setattr(app, "CUSTOMERS", store)
    yield store


def _login(store, email):
    client = app.app.test_client()
    with client.session_transaction() as sess:
        sess["customer_id"] = store.find_by_email(email)["id"]
    return client


def _cid(email=A):
    return ms.get_or_create_company(email)


def _cb_result(refs, start, end, *, digest=None, rows=10, cause="缺流"):
    """A 三流合一-shaped result. refs = [(ref, amount, event date[, currency])]."""
    exceptions = []
    for r in refs:
        ref, amount, when = r[:3]
        exc = {"ref": ref, "cause": cause, "severity": "高", "amount": amount,
               "event_date": when.isoformat()}
        if len(r) > 3:
            exc["currency"] = r[3]
        exceptions.append(exc)
    return {"exceptions": exceptions, "coverage": {"kind": "range", "as_of": None, "files": [
        {"role": "orders", "file": "o.csv", "date_from": start.isoformat(),
         "date_to": end.isoformat(), "row_count": rows, "dated_rows": rows,
         "digest": digest}]}}


def _cb_run(cid, refs, start=None, end=None, *, digest=None, now=None, kind="threeflow"):
    """Save a cross-border run (worklist + coverage) and ingest it, like _persist does."""
    start, end = start or D0 - timedelta(days=29), end or D0
    run_id = ms.create_run(cid, kind, kind=RUN_KIND_RECON)
    result = _cb_result(refs, start, end, digest=digest or f"d{run_id}")
    ms.save_crossborder_report(cid, run_id, kind, result)
    operator_items.save_upload_coverage(cid, run_id, kind, result["coverage"])
    operator_items.ingest_run(cid, run_id, kind, result, now=now)
    return run_id


def _ar_run(cid, invoices, as_of):
    """A real 应收 engine run. invoices = [(invoice, customer, amount, due date)]."""
    rows = [{"发票号": i, "客户编号": c, "客户名称": c + "公司", "到期日": due.isoformat(),
             "金额": str(a)} for i, c, a, due in invoices]
    result = ar_aging_engine.aging_from_records(
        {"invoices": rows, "payments": [], "customers": []}, ar_templates.load_pack("通用"),
        as_of=as_of)
    run_id = ms.create_run(cid, "应收", kind=RUN_KIND_AR)
    ms.save_ar_report(cid, run_id, result, format_key="generic")
    operator_items.save_upload_coverage(cid, run_id, "ar", result["coverage"])
    operator_items.ingest_run(cid, run_id, "ar", result)
    return run_id


def _items(cid, source=None):
    return {it["ref"]: it for it in operator_items.list_items(cid, source_kind=source)}


def _today(client, since=None):
    r = client.get("/api/today" + (f"?since={since}" if since else ""))
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()


def _ids(items):
    return [it["id"] for it in items]


# ---------------------------------------------------------------------------
# Sign-in, empty page, scoping
# ---------------------------------------------------------------------------
def test_the_page_and_its_api_need_sign_in(fresh_db):
    anon = app.app.test_client()
    assert anon.get("/api/today").status_code == 401
    assert anon.post("/api/today/items/1/decide", json={"action": "checked"}).status_code == 401
    assert anon.post("/api/today/items/1/snooze", json={"days": 3}).status_code == 401
    assert anon.get("/api/today/history?item=1").status_code == 401
    assert anon.post("/api/today/held/1/confirm").status_code == 401
    page = anon.get("/today")
    assert page.status_code == 302 and "/login" in page.headers["Location"]
    assert _login(fresh_db, A).get("/today").status_code == 200


def test_an_account_without_uploads_has_an_empty_page(fresh_db):
    data = _today(_login(fresh_db, A))
    assert data["has_data"] is False and data["cash"] is None
    assert data["act_on"] == [] and data["since_last"] == [] and data["everything_else"] == []
    assert data["needs_look"] == {"held": [], "out_of_window": []}


def test_another_companys_items_are_never_shown_or_touched(fresh_db):
    _cb_run(_cid(A), [("X1", 900, D0 - timedelta(days=2))])
    item = _items(_cid(A))["X1"]
    fresh_db.create_account(name="b", email=B, password="password1")
    b = _login(fresh_db, B)
    assert _today(b)["act_on"] == []
    assert b.post(f"/api/today/items/{item['id']}/decide",
                  json={"action": "checked"}).status_code == 404
    assert b.post(f"/api/today/items/{item['id']}/snooze", json={"days": 3}).status_code == 404
    assert b.post(f"/api/today/items/{item['id']}/undo").status_code == 404
    assert b.get(f"/api/today/history?item={item['id']}").status_code == 404
    assert _items(_cid(A))["X1"]["state"] == "open"


# ---------------------------------------------------------------------------
# Ranking, grouping, freshness, the cash line
# ---------------------------------------------------------------------------
def test_the_top_five_are_ranked_and_the_rest_are_grouped_by_source(fresh_db):
    cid = _cid()
    _cb_run(cid, [(f"T{i}", 1000 * i, D0 - timedelta(days=i)) for i in range(1, 8)])
    _ar_run(cid, [("INV1", "C1", 800, D0 - timedelta(days=40))], as_of=D0)
    data = _today(_login(fresh_db, A))
    top = data["act_on"]
    assert len(top) == 5 and [it["rank"] for it in top] == [1, 2, 3, 4, 5]
    # Tier 1 (the overdue invoice's due date has passed) comes first, then money.
    assert top[0]["ref"] == "INV1" and top[0]["tier"] == 1 and top[0]["past_deadline"] is True
    assert top[1]["past_deadline"] is False
    assert [it["ref"] for it in top[1:]] == ["T7", "T6", "T5", "T4"]
    rest = {g["source_kind"]: g for g in data["everything_else"]}
    assert [it["ref"] for it in rest["threeflow"]["items"]] == ["T3", "T2", "T1"]
    assert rest["threeflow"]["source_label"] == "三流合一"
    t7 = top[1]
    assert t7["source_label"] == "三流合一" and t7["actions"] == [{"key": "checked", "label": "已核实"}]
    assert t7["link"]["href"] == f"/cross-border/threeflow/{t7['last_seen_run_id']}"
    assert [a["key"] for a in top[0]["actions"]] == ["paid", "dispute"]
    assert top[0]["link"]["href"].startswith("/cross-border/ar/")
    counts = {s["source_kind"]: s["open_count"] for s in data["sources"]}
    assert counts == {"ar": 1, "threeflow": 7}
    assert data["snooze_days"] == [3, 7]


def test_a_source_not_updated_for_over_eight_days_is_marked_stale(fresh_db):
    cid = _cid()
    _cb_run(cid, [("S1", 500, D0 - timedelta(days=1))])
    client = _login(fresh_db, A)
    assert _today(client)["act_on"][0]["stale"] is False
    with db.session_scope() as s:
        s.query(UploadCoverage).filter_by(company_id=cid).update(
            {"created_at": datetime.utcnow() - timedelta(days=10)})
    data = _today(client)
    assert data["act_on"][0]["stale"] is True
    assert data["sources"][0]["stale"] is True


def test_the_cash_line_comes_from_the_latest_cash_run_and_its_rate_orders_items(fresh_db):
    cid = _cid()
    _cb_run(cid, [("USD1", 1000, D0 - timedelta(days=2), "USD"),
                  ("CNY1", 7100, D0 - timedelta(days=3), "CNY")])
    client = _login(fresh_db, A)
    # The template default (7.2): USD 1,000 counts as ¥7,200 and comes first.
    assert [it["ref"] for it in _today(client)["act_on"]] == ["USD1", "CNY1"]
    run_id = ms.create_run(cid, "现金", kind=RUN_KIND_RECON)
    ms.save_cash_report(cid, run_id, {
        "summary": {"fx_rate": 7.0, "period_label": "w1"},
        "position": {"as_of": D0.isoformat(), "available_now": 120000.0},
        "crunch": {"date": (D0 + timedelta(days=20)).isoformat(), "shortfall": 8000.0,
                   "available": 2000.0},
        "data_completeness": {"as_of": D0.isoformat()}})
    data = _today(client)
    assert data["cash"]["available_now"] == 120000.0
    assert data["cash"]["crunch_date"] == (D0 + timedelta(days=20)).isoformat()
    assert data["cash"]["shortfall"] == 8000.0 and data["cash"]["as_of"] == D0.isoformat()
    assert data["cash"]["stale"] is False and data["cash"]["link"] == "/cross-border/cash"
    # The engine's rate (7.0): USD 1,000 is ¥7,000, below ¥7,100.
    assert [it["ref"] for it in data["act_on"]] == ["CNY1", "USD1"]
    # The page still shows each amount in its own currency.
    assert {it["ref"]: it["currency"] for it in data["act_on"]} == {"CNY1": "CNY", "USD1": "USD"}


def test_no_amount_is_ever_totalled_on_the_page(fresh_db):
    cid = _cid()
    _cb_run(cid, [("N1", 300, D0 - timedelta(days=2))])
    _cb_run(cid, [("N1", 300, D0 - timedelta(days=2))], kind="rebate")
    _ar_run(cid, [("INV9", "C9", 300, D0 - timedelta(days=5))], as_of=D0)
    data = _today(_login(fresh_db, A))
    keys = set()

    def walk(v):
        if isinstance(v, dict):
            keys.update(v)
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    walk(data)
    assert not [k for k in keys if "total" in k.lower() or "sum" in k.lower()], keys
    assert len(data["act_on"]) == 3


# ---------------------------------------------------------------------------
# Actions keep the worklist and the item in step
# ---------------------------------------------------------------------------
def test_an_action_classifies_the_worklist_row_and_decides_the_item(fresh_db):
    cid = _cid()
    _cb_run(cid, [("W1", 900, D0 - timedelta(days=2))])
    item = _items(cid)["W1"]
    client = _login(fresh_db, A)
    r = client.post(f"/api/today/items/{item['id']}/decide", json={"action": "checked"})
    assert r.status_code == 200, r.get_data(as_text=True)
    body = r.get_json()
    assert body["worklist_updated"] is True
    assert body["item"]["state"] == "decided" and body["item"]["decision"] == "已核实"
    row_id = int(item["latest_row_ref"].split(":")[1])
    with db.session_scope() as s:
        flag = s.query(CrossBorderFlag).filter_by(id=row_id).one()
        assert (flag.status, flag.user_label) == ("resolved", "已核实")
    data = _today(client)
    assert data["act_on"] == []
    decided = data["everything_else"][0]["items"][0]
    assert decided["id"] == item["id"] and decided["state"] == "decided"


def test_an_ar_action_writes_the_learned_rule_the_old_page_writes(fresh_db):
    cid = _cid()
    _ar_run(cid, [("INV1", "C1", 5000, D0 - timedelta(days=30))], as_of=D0)
    item = _items(cid, "ar")["INV1"]
    r = _login(fresh_db, A).post(f"/api/today/items/{item['id']}/decide",
                                 json={"action": "paid"})
    assert r.status_code == 200 and r.get_json()["worklist_updated"] is True
    assert {"invoice_ref": "INV1"} in [rule["match"] for rule in ms.learned_ar_rules(cid)]
    flag = [f for f in ms.list_ar_flags(cid) if f["invoice_ref"] == "INV1"][0]
    assert flag["cause"] == "已收款"
    assert operator_items.get_item(cid, item["id"])["decision"] == "已收款"


def test_a_classify_on_an_old_worklist_page_decides_the_item(fresh_db):
    cid = _cid()
    _ar_run(cid, [("INV1", "C1", 5000, D0 - timedelta(days=30))], as_of=D0)
    _cb_run(cid, [("W2", 700, D0 - timedelta(days=2))])
    client = _login(fresh_db, A)
    ar_item = _items(cid, "ar")["INV1"]
    ar_row = int(ar_item["latest_row_ref"].split(":")[1])
    assert client.post(f"/api/ar/flags/{ar_row}/classify",
                       json={"label": "争议"}).status_code == 200
    assert operator_items.get_item(cid, ar_item["id"])["state"] == "decided"
    assert operator_items.get_item(cid, ar_item["id"])["decision"] == "争议"
    cb_item = _items(cid, "threeflow")["W2"]
    cb_row = int(cb_item["latest_row_ref"].split(":")[1])
    assert client.post(f"/api/crossborder/flags/{cb_row}/classify",
                       json={"label": "已核实"}).status_code == 200
    assert operator_items.get_item(cid, cb_item["id"])["decision"] == "已核实"


def test_a_classify_on_an_older_runs_row_leaves_the_item_alone(fresh_db):
    cid = _cid()
    first = _cb_run(cid, [("W3", 700, D0 - timedelta(days=2))])
    old_row = [f["id"] for f in ms.list_crossborder_flags(cid, engine_kind="threeflow",
                                                          run_id=first)][0]
    _cb_run(cid, [("W3", 700, D0 - timedelta(days=2))], end=D0 + timedelta(days=1))
    item = _items(cid)["W3"]
    assert item["latest_row_ref"] != f"crossborder_flags:{old_row}"
    assert _login(fresh_db, A).post(f"/api/crossborder/flags/{old_row}/classify",
                                    json={"label": "已核实"}).status_code == 200
    assert operator_items.get_item(cid, item["id"])["state"] == "open"


def test_an_action_the_source_does_not_offer_is_refused(fresh_db):
    cid = _cid()
    _cb_run(cid, [("W4", 700, D0 - timedelta(days=2))])
    item = _items(cid)["W4"]
    client = _login(fresh_db, A)
    assert client.post(f"/api/today/items/{item['id']}/decide",
                       json={"action": "refund"}).status_code == 400
    assert client.post(f"/api/today/items/{item['id']}/decide", json={}).status_code == 400
    assert operator_items.get_item(cid, item["id"])["state"] == "open"


def test_a_closed_item_cannot_be_decided_and_its_row_is_untouched(fresh_db):
    cid = _cid()
    _cb_run(cid, [("W5", 700, D0 - timedelta(days=2)), ("W6", 1, D0 - timedelta(days=3))])
    _cb_run(cid, [("W6", 1, D0 - timedelta(days=3))], end=D0 + timedelta(days=1))
    item = _items(cid)["W5"]
    assert item["state"] == "closed_by_data"
    r = _login(fresh_db, A).post(f"/api/today/items/{item['id']}/decide",
                                 json={"action": "checked"})
    assert r.status_code == 404
    row_id = int(item["latest_row_ref"].split(":")[1])
    with db.session_scope() as s:
        assert s.query(CrossBorderFlag).filter_by(id=row_id).one().status == "open"


# ---------------------------------------------------------------------------
# Snooze, history, undo
# ---------------------------------------------------------------------------
def test_snooze_takes_three_or_seven_days_only(fresh_db):
    cid = _cid()
    _cb_run(cid, [("Z1", 900, D0 - timedelta(days=2))])
    item = _items(cid)["Z1"]
    client = _login(fresh_db, A)
    for bad in (5, "3", True, None, 30):
        assert client.post(f"/api/today/items/{item['id']}/snooze",
                           json={"days": bad}).status_code == 400, bad
    r = client.post(f"/api/today/items/{item['id']}/snooze", json={"days": 7})
    assert r.status_code == 200
    assert r.get_json()["item"]["snooze_until"] == \
        (operator_items.business_today() + timedelta(days=7)).isoformat()
    data = _today(client)
    assert data["act_on"] == [] and data["everything_else"][0]["items"][0]["state"] == "snoozed"


def test_a_snooze_that_has_run_out_wakes_when_the_page_loads(fresh_db):
    cid = _cid()
    _cb_run(cid, [("Z2", 900, D0 - timedelta(days=2))])
    item = _items(cid)["Z2"]
    client = _login(fresh_db, A)
    client.post(f"/api/today/items/{item['id']}/snooze", json={"days": 3})
    with db.session_scope() as s:
        s.query(OperatorItem).filter_by(id=item["id"]).update(
            {"snooze_until": date.today() - timedelta(days=1)})
    assert _ids(_today(client)["act_on"]) == [item["id"]]


def test_history_lists_the_items_events_oldest_first(fresh_db):
    cid = _cid()
    _cb_run(cid, [("H1", 900, D0 - timedelta(days=2))])
    _cb_run(cid, [("H1", 1200, D0 - timedelta(days=2))], end=D0 + timedelta(days=1))
    item = _items(cid)["H1"]
    client = _login(fresh_db, A)
    client.post(f"/api/today/items/{item['id']}/snooze", json={"days": 3})
    r = client.get(f"/api/today/history?item={item['id']}")
    assert r.status_code == 200
    assert [e["kind"] for e in r.get_json()["events"]] == ["new", "amount_changed", "snoozed"]
    assert r.get_json()["events"][-1]["actor"] == "user"
    assert client.get("/api/today/history").status_code == 404


def test_dates_follow_the_business_timezone_not_the_servers(fresh_db, monkeypatch):
    cid = _cid()
    _cb_run(cid, [("TZ1", 500, D0 - timedelta(days=1))])
    with db.session_scope() as s:   # 20:00 UTC on June 1 is 04:00 on June 2 in Shanghai
        s.query(UploadCoverage).filter_by(company_id=cid).update(
            {"created_at": datetime(2026, 6, 1, 20, 0)})
    june3 = date(2026, 6, 3)
    monkeypatch.setenv("APP_TIMEZONE", "Asia/Shanghai")
    fresh = operator_items.source_freshness(cid, today=june3)
    assert fresh["threeflow"]["latest_upload"] == "2026-06-02"
    monkeypatch.setenv("APP_TIMEZONE", "UTC")
    assert operator_items.source_freshness(cid, today=june3)["threeflow"]["latest_upload"] \
        == "2026-06-01"
    monkeypatch.setenv("APP_TIMEZONE", "Pacific/Kiritimati")     # UTC+14
    assert operator_items.business_today() >= date.today()
    monkeypatch.setenv("APP_TIMEZONE", "Not/AZone")
    assert operator_items.business_today() == date.today()


# ---------------------------------------------------------------------------
# Since last time
# ---------------------------------------------------------------------------
def test_since_last_time_lists_new_worse_and_resolved_with_the_closing_upload(fresh_db):
    cid = _cid()
    now = datetime.utcnow()
    t0, since, t2 = now - timedelta(hours=3), now - timedelta(hours=2), now - timedelta(hours=1)
    _cb_run(cid, [("K1", 100, D0 - timedelta(days=2)), ("K2", 200, D0 - timedelta(days=3)),
                  ("K3", 300, D0 - timedelta(days=4))], now=t0)
    second = _cb_run(cid, [("K1", 150, D0 - timedelta(days=2)), ("K3", 300, D0 - timedelta(days=4)),
                           ("K4", 400, D0 - timedelta(days=1))],
                     end=D0 + timedelta(days=1), now=t2)
    client = _login(fresh_db, A)
    # The seller's own click after `since` is not news.
    k3 = _items(cid)["K3"]
    client.post(f"/api/today/items/{k3['id']}/decide", json={"action": "checked"})
    data = _today(client, since=since.isoformat() + "Z")
    changes = {c["item"]["ref"]: c for c in data["since_last"]}
    assert set(changes) == {"K1", "K2", "K4"}
    assert changes["K1"]["change"] == "worse" and changes["K1"]["amount_before"] == 100.0
    assert changes["K4"]["change"] == "new"
    assert changes["K2"]["change"] == "resolved" and changes["K2"]["run_id"] == second
    assert str(second) in changes["K2"]["note"]
    # Resolved items can be reopened in one click.
    k2 = changes["K2"]["item"]
    r = client.post(f"/api/today/items/{k2['id']}/undo")
    assert r.status_code == 200 and r.get_json()["item"]["state"] == "open"
    assert client.post(f"/api/today/items/{k2['id']}/undo").status_code == 404
    # A visit after the second upload sees nothing new.
    assert _today(client, since=(t2 + timedelta(minutes=1)).isoformat() + "Z")["since_last"] == []


def test_since_is_clamped_to_a_sane_window():
    now = datetime(2026, 12, 22, 9, 0)
    assert operator_today.parse_since(None, now=now) == now - timedelta(days=7)
    assert operator_today.parse_since("nonsense", now=now) == now - timedelta(days=7)
    assert operator_today.parse_since("2020-01-01T00:00:00Z", now=now) == now - timedelta(days=31)
    assert operator_today.parse_since("2030-01-01T00:00:00Z", now=now) == now
    assert operator_today.parse_since("2026-12-22T09:00:00+08:00", now=now) == \
        datetime(2026, 12, 22, 1, 0)


# ---------------------------------------------------------------------------
# Needs a look: held closures and out-of-window items
# ---------------------------------------------------------------------------
def test_a_held_batch_needs_a_look_and_can_be_rejected_or_confirmed(fresh_db):
    cid = _cid()
    refs = [(f"M{i}", 100 * i, D0 - timedelta(days=i)) for i in range(1, 7)]
    _cb_run(cid, refs)
    held_run = _cb_run(cid, [], end=D0 + timedelta(days=1))
    client = _login(fresh_db, A)
    data = _today(client)
    [batch] = data["needs_look"]["held"]
    assert batch["run_id"] == held_run and len(batch["items"]) == 6
    assert batch["source_label"] == "三流合一" and batch["reason"]
    assert data["act_on"] == []
    r = client.post(f"/api/today/held/{held_run}/reject")
    assert r.status_code == 200 and r.get_json()["released"] == 6
    assert len(_today(client)["act_on"]) == 5
    again = _cb_run(cid, [], end=D0 + timedelta(days=2))
    r = client.post(f"/api/today/held/{again}/confirm")
    assert r.status_code == 200 and r.get_json()["closed"] == 6
    assert client.post(f"/api/today/held/{again}/confirm").status_code == 404
    assert client.post(f"/api/today/held/{again}/reject").status_code == 404
    assert {it["state"] for it in _items(cid).values()} == {"closed_by_data"}


def test_an_item_older_than_the_files_reach_needs_a_look(fresh_db):
    cid = _cid()
    _cb_run(cid, [("O1", 900, D0 - timedelta(days=28)), ("O2", 50, D0 - timedelta(days=1))],
            start=D0 - timedelta(days=29), end=D0)
    _cb_run(cid, [("O2", 50, D0 - timedelta(days=1))],
            start=D0 - timedelta(days=20), end=D0 + timedelta(days=9))
    data = _today(_login(fresh_db, A))
    oow = data["needs_look"]["out_of_window"]
    assert [it["ref"] for it in oow] == ["O1"] and oow[0]["state"] == "out_of_window"
    assert oow[0]["actions"] == [{"key": "checked", "label": "已核实"}]
    assert [it["ref"] for it in data["act_on"]] == ["O2"]
