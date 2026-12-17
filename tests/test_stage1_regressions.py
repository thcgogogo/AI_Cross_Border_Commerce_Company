"""Stage 1 stabilization regressions found by the Company Lab simulator.

  - AR evaluation date: a future due date must not push the report's as-of date
    into the future. Edition/event dates (issue + payment) are the evidence.
  - Market intelligence: articles dated after "today" cannot be published
    sources; they must be dropped by the recency gate (and cannot ride in from
    an already-stored pool).
  - Blank spreadsheet cells: pandas 3 turns a blank string cell into NaN, which
    _clean turned into the token "nan". A blank 综服平台登记 was then parsed as
    a non-zero Decimal and silently auto-qualified the export.

Network-free. Run from the project root:
    .venv/bin/python -m pytest tests/test_stage1_regressions.py -v
"""
import datetime
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from agent_team import (ar_aging_engine, ar_templates, config, market_intel_engine,  # noqa: E402
                        market_intel_search, settlement_engine, settlement_templates,
                        vatexempt_engine)


# ---------------------------------------------------------------------------
# AR evaluation date
# ---------------------------------------------------------------------------
def test_future_due_date_does_not_push_the_evaluation_date():
    pack = ar_templates.load_pack("通用")
    result = ar_aging_engine.aging_from_records(
        {
            "invoices": [{
                "发票号": "INV1", "客户编号": "C1", "客户名称": "C1",
                "开票日期": "", "到期日": "2026-07-04", "账期天数": "",
                "金额": "100", "备注": "",
            }],
            "payments": [{
                "流水号": "P1", "客户编号": "C1", "收款日期": "2026-06-30",
                "收款金额": "40", "对应发票号": "",
            }],
            "customers": [],
        },
        pack,
        as_of=None,   # let the engine infer the evaluation date
    )
    assert result["summary"]["as_of"] == "2026-06-30"
    assert result["summary"]["逾期总额"] == 0.0        # not overdue as of the payment
    assert {r["invoice_no"]: r["open_balance"] for r in result["invoices"]} == {"INV1": 60.0}


# ---------------------------------------------------------------------------
# Market intelligence freshness
# ---------------------------------------------------------------------------
_TODAY = datetime.date(2026, 6, 22)
_WL = {"platforms": ["amazon"], "markets": ["US"], "category": "家居", "keywords": []}
_FRESH = [
    {"title": "关税更新", "url": "https://www.customs.gov.cn/a",
     "snippet": "申报。", "publish_date": "2026-06-22", "source_name": "customs.gov.cn"},
    {"title": "运费回落", "url": "https://www.customs.gov.cn/b",
     "snippet": "下降。", "publish_date": "2026-06-21", "source_name": "customs.gov.cn"},
]
_FUTURE = {"title": "明天的新闻", "url": "https://www.customs.gov.cn/future",
           "snippet": "发布日期晚于今天。", "publish_date": "2026-06-23",
           "source_name": "customs.gov.cn"}


def _mock_search(monkeypatch, items):
    monkeypatch.setenv("MI_SEARCH_BACKEND", "mock")
    monkeypatch.setattr(config, "current_date_str", lambda: _TODAY.isoformat())
    monkeypatch.setattr(market_intel_search, "_MOCK_RESULTS", lambda q: list(items))


def test_recency_gate_drops_future_dated_articles(monkeypatch):
    _mock_search(monkeypatch, _FRESH + [_FUTURE])
    pool = market_intel_engine.collect_daily_intel([_WL], today=_TODAY)
    kept = [it for items in pool["items_by_section"].values() for it in items]
    assert all(it["publish_date"] <= _TODAY.isoformat() for it in kept)
    assert _FUTURE["url"] not in {it["url"] for it in kept}
    assert pool["dropped_count"] > 0


def test_persisted_pool_cannot_smuggle_a_future_dated_item(monkeypatch):
    monkeypatch.setattr(config, "current_date_str", lambda: _TODAY.isoformat())
    pool = {"items_by_section": {"cost": [{
        "title": "未来条目", "url": _FUTURE["url"], "snippet": "",
        "publish_date": _FUTURE["publish_date"], "source_name": "customs.gov.cn",
        "section": "cost", "topic_cn": "运费", "q_platform": "amazon",
        "q_market": "US", "q_category": "家居",
    }]}}
    personalized = market_intel_engine.personalize_for_watchlist(
        pool, _WL, "测试店铺", today=_TODAY)
    assert personalized["kept_count"] == 0
    assert personalized["source_rows"] == []


# ---------------------------------------------------------------------------
# Blank spreadsheet cells
# ---------------------------------------------------------------------------
def test_blank_registration_cell_in_uploaded_csv_is_unregistered(tmp_path):
    path = tmp_path / "exports.csv"
    path.write_text(
        "出口单号,出口额,综服平台登记,出口日期\n"
        "E1,1500,,2026-06-10\n",
        encoding="utf-8",
    )
    result = vatexempt_engine.run_vatexempt(
        {vatexempt_engine.ROLE_EXPORTS: (str(path), "exports.csv")})
    assert result["summary"]["出口额合计"] == 1500.0
    assert result["summary"]["符合无票免税出口额"] == 0.0
    assert result["summary"]["不符合数"] == 1
    assert "未登记综服平台" in {e["cause"] for e in result["exceptions"]}


# ---------------------------------------------------------------------------
# Settlement -> 三流合一 order handoff
# ---------------------------------------------------------------------------
def test_settlement_handoff_keeps_every_order_over_5000():
    count = 5001
    records = {
        "bank": [{"交易日期": "2026-03-05", "收入金额": str(count)}],
        "platform": [
            {"商户订单号": str(i), "交易时间": "2026-03-01", "订单金额": "1",
             "结算金额": "1", "状态": "SUCCESS"}
            for i in range(count)
        ],
    }
    result = settlement_engine.reconcile_records(
        records, settlement_templates.load_pack("generic"))
    assert result["summary"]["应收"] == float(count)
    assert result["summary"]["未解释差异"] == 0.0
    assert len(result["orders"]) == count
    assert {row["ref"] for row in result["orders"]} == {str(i) for i in range(count)}
