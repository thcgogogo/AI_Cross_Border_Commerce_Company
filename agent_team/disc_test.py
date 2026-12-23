"""
disc_test.py — 发现新品: 试卖和交接. Keeps the plan of a test sale and reads its result from the
ad reports of 广告词清理.

The seller lists the product, enters its ASIN and the day its ads start. That fixes the two
click counts at which the test is judged (`disc_candidates.test_json`: start, first, second);
costs may still be corrected, the click counts stay. The result is worked out again on every
request by disc_test_engine from the rows of `acq_search_terms`, so there is nothing else to
store. Only ad groups that sell this product alone count.

Nothing here creates a listing, orders stock or changes an ad. Rules are in
acquisition_packs/discover_test.yaml.
"""
import re
from datetime import date

from . import acq_amazon_engine, acq_costs, acq_imports, operator_items
from . import disc_test_engine as engine
from .acq_costs import PackError, ProductError, as_text
from .acq_imports import AMAZON, SOURCE_ADS, SOURCE_PRODUCTS
from .models import AcqSearchTerm


def pack():
    name = "discover_test"
    out = acq_costs.need(acq_costs.load_yaml(name), name, ("rules",))
    acq_costs.need(out["rules"], name, ("chance", "power", "good_times", "good_step_pct",
                                        "max_days"))
    return out


def validate_pack():
    """Called at boot, so a broken file stops the start instead of a seller's page."""
    r = pack()["rules"]
    if not (0 < r["chance"] < 1 and 0 < r["power"] < 1 and r["good_times"] > 1):
        raise PackError("discover_test.yaml: chance and power must be between 0 and 1, "
                        "good_times above 1")


def _held_back(missing, kept, click_cost):
    """Why no test can be planned with these costs, or None."""
    if missing:
        return f"还没填：{'、'.join(missing)}。填好才能算出试卖到什么时候停。"
    if kept <= 0:
        return "按你的售价，不花广告费每单也不赚钱。先改成本或售价。"
    if click_cost >= kept:
        return "点一次广告的钱比一单赚的还多。先改成本、售价或每次点击的广告费。"
    return None


def started(saved, product_id, data, missing, kept, click_cost):
    """(ASIN, what test_json keeps) from {product_id, start}. The click counts are only worked
    out again for another product or start date: they are set before the money is spent."""
    rules, today = pack()["rules"], operator_items.business_today()
    held_back = _held_back(missing, kept, click_cost)
    if held_back:
        raise ProductError(held_back)
    problems, amazon = [], acq_costs.platform_packs()[AMAZON]
    asin, start = re.sub(r"\s", "", as_text(data.get("product_id"))).upper(), None
    if not re.fullmatch(amazon["id_pattern"], asin):
        problems.append(f"ASIN 的格式不对：{asin[:20]}。{amazon['id_hint']}" if asin
                        else "请填写 ASIN")
    try:
        start = date.fromisoformat(as_text(data.get("start")))
    except ValueError:
        problems.append("请选择广告从哪天开始")
    if start and abs((start - today).days) > rules["max_days"]:
        problems.append(f"开始日期离今天太远了：{start.isoformat()}")
    if problems:
        raise ProductError(problems)
    if saved and (asin, start.isoformat()) == (product_id, saved["start"]):
        return asin, saved
    first, second = engine.points(click_cost / kept, rules["chance"], rules["power"],
                                  rules["good_times"], rules["good_step_pct"])
    return asin, {"start": start.isoformat(), "first": first, "second": second}


def load(session, company_id, tests, currency):
    """What the pages need to know about running tests, given as {ASIN: start}: their ads by
    day, the last day any ad report has, and the ASINs that are in 产品成本表."""
    if not tests:
        return {"ads": {}, "last": None, "listed": set()}
    T, facts = AcqSearchTerm, acq_imports.facts
    rows = {SOURCE_ADS: [], SOURCE_PRODUCTS: []}
    for r in session.query(
            T.source, T.market_json, T.campaign, T.ad_group, T.term, T.product_id, T.clicks,
            T.orders, T.spend, T.currency, T.date_to).filter(
            T.company_id == company_id, T.platform == AMAZON, T.source.in_(rows),
            T.date_to >= min(tests.values())):
        country, as_of, read_to = facts(r.market_json)
        rows[r.source].append({
            "country": country, "as_of": as_of, "read_to": read_to, "campaign": r.campaign,
            "ad_group": r.ad_group, "term": r.term, "sku": r.term, "product_id": r.product_id,
            "clicks": r.clicks, "orders": r.orders, "spend": r.spend, "currency": r.currency,
            "day": r.date_to, "date_to": r.date_to})
    return {"ads": acq_amazon_engine.by_day(rows[SOURCE_ADS], rows[SOURCE_PRODUCTS], set(tests),
                                            currency, acq_imports.ads_pack()["rules"]),
            "last": max((r["day"] for r in rows[SOURCE_ADS]), default=None),
            "listed": acq_costs.listed_ids(session, company_id, AMAZON)}


def view(saved, product_id, missing, kept, limit, click_cost, sales, money):
    """试卖 of one idea for the page: the plan, and the result once it has started."""
    rules, today = pack()["rules"], operator_items.business_today()
    held_back = _held_back(missing, kept, click_cost)
    out = {"started": bool(saved), "answer": engine.UNKNOWN, "title": engine.NOT_YET,
           "over": False, "reason": held_back or "", "held_back": held_back,
           "product_id": product_id, "start": saved.get("start"), "today": today.isoformat(),
           "plan": None if held_back else engine.plan(
               kept, click_cost, rules, saved and (saved["first"], saved["second"]))}
    if not saved:
        return out
    days, shared = sales["ads"].get(product_id, ([], 0))
    start = date.fromisoformat(saved["start"])
    out.update(title=engine.RUNNING, shared=shared, in_sheet=product_id in sales["listed"])
    if held_back:
        return {**out, "reason": "成本没有填全，现在判断不了试卖的结果。" if missing else held_back}
    credit_days = acq_imports.ads_pack()["rules"]["credit_days"]
    found = engine.judge([d for d in days if d["day"] >= start], saved["first"],
                         saved["second"], kept, limit, click_cost, credit_days, today, rules,
                         money)
    if not found["clicks"] and not shared and sales["last"] and sales["last"] >= start:
        found["reason"] = ("广告报告里没有这个 ASIN 的点击。请检查 ASIN，「搜索词报告」和「推广的商品"
                           f"报告」要一起上传。到 {saved['first']} 次点击时第一次判断。")
    return {**out, **found, "spend": float(found["spend"]),
            "to": found["to"] and found["to"].isoformat()}
