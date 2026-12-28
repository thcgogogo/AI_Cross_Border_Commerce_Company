"""
test_sellers_pay_timed.py — timed work where each seller's own key pays (config.sellers_pay).

Nobody is signed in when the weekly report, the cash report, the market news or a cross-border
check runs, so each of them has to say itself whose work it does.

  - It uses the key of the seller it is for, and never one of the server's, also when the owner's
    and two sellers' work is done one after the other in the same thread.
  - When there is no key or Alibaba refuses it, the job stays switched on and the seller is told
    once; a key that works again, or a new one, ends that, and the next time is a new notice.
  - The pages show the notice for as long as it stands.

Network-free, no real model or mail. Run from the project root:

    .venv/bin/python -m pytest tests/test_sellers_pay_timed.py -v
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import (config, db, delivery, metrics_store as ms, model_keys,  # noqa: E402
                        operator_digest, providers)
from agent_team.models import CashPositionSettings, MIWatchlist, Run  # noqa: E402
from tests import test_workflow_finish_order as runs  # noqa: E402
from tests.test_sellers_pay import (CN, INTL, KEY, KEY_2, OTHER, OVERDUE, OWNER,  # noqa: E402
                                    SELLER, _files, company, ok, server_key, site,  # noqa: F401
                                    wire)  # noqa: F401

SERVER = {server_key(p) for p in config.PROVIDERS}


@pytest.fixture
def mail(monkeypatch):
    """[(to, subject, text)] of what was sent."""
    sent = []
    monkeypatch.setattr(delivery, "send_email", lambda to, subject, text, *a, **k: (
        sent.append((to, subject, text)) or (True, None)))
    return sent


def notices(mail, to=SELLER):
    return [m for m in mail if m[1] == "请检查你的 AI 密钥" and m[0] == to]


def give_key(email=SELLER, key=KEY, region="cn"):
    model_keys._store(email, "qwen", region, key, True)


# ---------------------------------------------------------------------------
# Every kind of timed work that asks a model: fire(site, monkeypatch, email) runs it once
# ---------------------------------------------------------------------------
_fires = iter(range(1, 1000))


def _weekly(site, monkeypatch, email):  # noqa: F811
    cid = company(email)
    job = next((j for j in ms.list_scheduled_jobs(cid) if not j.get("engine_kind")), None)
    if not job:
        client = {OWNER: site.owner, SELLER: site.seller, OTHER: site.other}[email]
        ok(client.post("/api/onboarding/demo-data"))
        ms.create_scheduled_job(cid, "每周经营周报", "0 8 * * 1", "生成上周经营周报",
                                delivery_channels=["email"])
        job = next(j for j in ms.list_scheduled_jobs(cid) if not j.get("engine_kind"))
    app._execute_scheduled_job(dict(ms.get_scheduled_job(job["id"]), occurrence=str(next(_fires))))


def _cash(site, monkeypatch, email):  # noqa: F811
    ms.save_cash_settings(company(email), {
        "prefs": {"cadence": "daily"}, "active": True, "assumptions": {"buffer_cny": 50000},
        "manual_inputs": {"opening_balances": {"CNY": 30000, "USD": 0}}})
    app._run_cash_position_cadence()


def _news(site, monkeypatch, email):  # noqa: F811
    monkeypatch.setenv("MI_ENABLED", "1")
    monkeypatch.setenv("MI_SEARCH_BACKEND", "mock")
    monkeypatch.setattr(config, "current_date_str", lambda: runs.TODAY.isoformat())
    monkeypatch.setattr(app.market_intel_engine, "today_cn", lambda: runs.TODAY, raising=False)
    monkeypatch.setattr(runs.market_intel_search, "_MOCK_RESULTS", lambda q: [
        {"title": "运费回落", "url": "https://www.customs.gov.cn/b", "snippet": "下降。",
         "publish_date": "2026-06-21", "source_name": "customs.gov.cn"}])
    ms.save_mi_watchlist(company(email), {"platforms": ["amazon"], "markets": ["US"],
                                          "category": "家居"})
    collect = runs.market_intel_engine.collect_daily_intel
    monkeypatch.setattr(app.market_intel_engine, "collect_daily_intel",
                        lambda lists: collect(lists, today=runs.TODAY))
    app._run_market_intel_daily()


TIMED = {"weekly": _weekly, "cash": _cash, "news": _news}


@pytest.fixture(params=TIMED)
def fire(request, site, mail, monkeypatch):  # noqa: F811
    def once(email=SELLER):
        with monkeypatch.context() as patch:
            TIMED[request.param](site, patch, email)
    once.kind = request.param
    return once


# ---------------------------------------------------------------------------
# Whose key
# ---------------------------------------------------------------------------
def test_it_is_paid_by_the_seller_it_is_for(fire, site, mail):  # noqa: F811
    give_key()
    fire()
    assert site.wire.calls and {(k, b) for k, b, *_ in site.wire.calls} == {(KEY, CN)}
    assert [m[0] for m in mail] == [SELLER] and not notices(mail)        # the report itself


def test_one_after_another_each_pays_for_its_own(fire, site):  # noqa: F811
    give_key()
    give_key(OTHER, KEY_2, "intl")
    whose = {}
    for email in (OWNER, SELLER, OTHER, SELLER):
        site.wire.calls.clear()
        # Without the settings of the ones before, so that only one is at work.
        with db.session_scope() as s:
            for table in (CashPositionSettings, MIWatchlist):
                s.query(table).delete()
        fire(email)
        whose.setdefault(email, set()).update((k, b) for k, b, *_ in site.wire.calls)
    assert whose[SELLER] == {(KEY, CN)} and whose[OTHER] == {(KEY_2, INTL)}
    assert whose[OWNER] and {k for k, _b in whose[OWNER]} <= SERVER
    assert providers.current_payer() is None and providers.own_providers() == set()


def test_all_in_one_fire_stay_apart(site, mail, monkeypatch):  # noqa: F811
    """The daily news goes through every account in one loop."""
    give_key()
    for email in (OWNER, OTHER):
        ms.save_mi_watchlist(company(email), {"platforms": ["amazon"], "markets": ["US"],
                                              "category": f"的{email}"})
    _news(site, monkeypatch, SELLER)
    assert {k for k, *_ in site.wire.calls} - SERVER == {KEY}
    assert len({k for k, *_ in site.wire.calls} & SERVER) >= 1          # the owner's
    reports = [m for m in mail if m[1] != "请检查你的 AI 密钥"]
    assert sorted(m[0] for m in reports) == sorted([OWNER, SELLER, OTHER])
    assert notices(mail, OTHER) and not notices(mail) and not notices(mail, OWNER)


def test_a_timed_cross_border_check_asks_no_model(site, mail, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("FUSION_WORKFLOWS", "all")
    cid, folder = company(SELLER), os.path.join(app.UPLOAD_DIR, "cbsched", str(company(SELLER)), "x")
    os.makedirs(folder)
    pinned = []
    for role, (header, row) in {
            "orders": (["订单号", "卖方", "买方", "金额", "币种", "数量", "日期"],
                       ["O1", "甲公司", "海外客户", "1000", "USD", "10", "2026-06-10"]),
            "receipts": (["订单号", "收款主体", "收款金额", "币种", "收款日期"],
                         ["O1", "甲公司", "1000", "USD", "2026-06-20"]),
            "customs": (["报关单号", "订单号", "经营单位", "成交金额", "数量", "报关日期"],
                        ["BG1", "O1", "甲公司", "1000", "10", "2026-06-12"]),
            "invoices": (["发票号", "订单号", "销售方", "价税合计", "数量", "开票日期"],
                         ["FP1", "O1", "甲公司", "1000", "10", "2026-06-11"])}.items():
        path = os.path.join(folder, f"{role}.csv")
        with open(path, "wb") as f:
            f.write(runs._csv(header, row)[0].getvalue())
        pinned.append({"role": role, "path": path})
    job = ms.create_scheduled_job(cid, "三流合一", "0 8 * * 1", source_mode="fixed_files",
                                  fixed_file_paths=pinned, delivery_channels=["email"],
                                  engine_kind="threeflow")
    assert app._execute_scheduled_job(ms.get_scheduled_job(job))["status"] == "succeeded"
    assert site.wire.calls == [] and not notices(mail)


def test_the_morning_mail_and_the_folder_ask_no_model(site, mail):  # noqa: F811
    for kind in (operator_digest.JOB_KIND, app.file_pickup.JOB_KIND):
        job = ms.create_scheduled_job(company(SELLER), "x", "0 8 * * *", engine_kind=kind,
                                      delivery_channels=["email"])
        app._execute_scheduled_job(dict(ms.get_scheduled_job(job), occurrence="1"))
    assert site.wire.calls == [] and not notices(mail)


# ---------------------------------------------------------------------------
# Told once
# ---------------------------------------------------------------------------
def _reports(mail):
    return [m for m in mail if m[1] != "请检查你的 AI 密钥"]


def test_without_a_key_the_seller_is_told_once(fire, site, mail):  # noqa: F811
    for _ in range(3):
        fire()
    assert site.wire.calls == []
    (one,) = notices(mail)
    assert "「设置」" in one[2] and "/settings" in one[2] and "没有关掉" in one[2]
    # The figures still come (once a day); the weekly report needs a model.
    assert len(_reports(mail)) == (0 if fire.kind == "weekly" else 1)
    if fire.kind == "weekly":
        (job,) = [j for j in ms.list_scheduled_jobs(company(SELLER)) if not j.get("engine_kind")]
        assert job["active"] and job["last_status"] == "skipped_no_key"
        with db.session_scope() as s:
            assert not s.query(Run).filter_by(company_id=company(SELLER)).count()


def test_a_refused_key_is_told_once_and_a_working_one_ends_it(fire, site, mail):  # noqa: F811
    give_key()
    site.wire.error = OVERDUE
    fire()
    fire()
    (one,) = notices(mail)
    assert "阿里云" in one[2] and KEY not in one[2]
    assert model_keys.standing_notice(company(SELLER))
    site.wire.error = None
    fire()
    assert model_keys.standing_notice(company(SELLER)) is None
    site.wire.error = OVERDUE
    fire()
    assert len(notices(mail)) == 2
    assert {k for k, *_ in site.wire.calls} == {KEY}


def test_a_new_key_ends_the_notice_too(site, mail, monkeypatch):  # noqa: F811
    _cash(site, monkeypatch, SELLER)
    assert model_keys.standing_notice(company(SELLER))
    monkeypatch.setattr(model_keys, "_accepted", lambda *a: True)
    ok(site.seller.post("/api/model-keys/qwen", json={"region": "cn", "api_key": KEY}))
    assert model_keys.standing_notice(company(SELLER)) is None


def test_the_pages_show_it_for_as_long_as_it_stands(site, mail, monkeypatch):  # noqa: F811
    assert ok(site.seller.get("/api/chat"))["notice"] is None
    _cash(site, monkeypatch, SELLER)
    for url in ("/api/chat", "/api/model-keys"):
        shown = ok(site.seller.get(url))["notice"]
        assert set(shown) == {"what", "why", "on"} and "现金位置" in shown["what"]
        assert ok(site.other.get(url))["notice"] is None and ok(site.owner.get(url))["notice"] is None
    monkeypatch.setenv("SELLERS_PAY_FOR_AI", "0")
    assert ok(site.seller.get("/api/chat"))["notice"] is None


@pytest.mark.parametrize("left", [b"", b"no json", b"[]", b'{"id": 5}'],
                         ids=["empty", "broken", "list", "half"])
def test_a_broken_notice_never_stops_a_page(site, mail, left):  # noqa: F811
    model_keys.start_notice(company(SELLER), "x", "y")
    with open(model_keys._path(SELLER, model_keys.NOTICE), "wb") as f:
        f.write(left)
    ok(site.seller.get("/api/chat"))
    ok(site.seller.get("/api/model-keys"))


def test_a_word_that_is_not_about_the_key_is_no_notice(site, mail, monkeypatch):  # noqa: F811
    """Too many calls at once passes by itself; the seller has nothing to do."""
    give_key()
    site.wire.error = OVERDUE.__class__("Error code: 429 - Throttling: too many requests")
    _cash(site, monkeypatch, SELLER)
    assert site.wire.calls and not notices(mail)
    assert model_keys.standing_notice(company(SELLER)) is None


def test_the_notice_goes_with_the_account(site, mail, monkeypatch):  # noqa: F811
    _cash(site, monkeypatch, SELLER)
    assert os.path.exists(model_keys._path(SELLER, model_keys.NOTICE))
    ok(site.seller.post("/api/account/delete", json={"password": "password1"}))
    assert not os.path.exists(model_keys._path(SELLER, model_keys.NOTICE))
