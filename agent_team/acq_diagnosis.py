"""
acq_diagnosis.py — AI 获客: 流失诊断 from the stored reports, the cost sheet and the seller's
answers (design doc: "AI 获客: design of the first six features", step 3). The rules are in
acq_traffic_engine; acq_actions puts the results on the pages.

Worked out again on every request, like the ad verdicts. Products are the Amazon ones of the
cost sheet: it holds the stock and what an order earns, so the units lost can be shown as
money. A product whose costs are not complete still gets a diagnosis, without the money.

An answer counts until the reports can say something new:

  * 已做  until a report starts after that day: only then does every day of it follow the fix
  * 不做  until both periods compared start after that day: only then is it a new fall

A new listing marked 已上线 (acq_listing) is stored as such an answer too: it counts as 已做 for
every diagnosis a better listing can fix.
"""
import hashlib
import json
from collections import defaultdict
from datetime import date
from decimal import Decimal

from . import acq_costs, acq_imports, operator_items
from . import acq_traffic_engine as engine
from .acq_imports import AMAZON, SOURCE_QUERIES, TRAFFIC
from .db import session_scope
from .models import ACQ_ACTION_DONE, ACQ_ACTION_LATER, AcqSearchTerm, AcqTraffic

FIGURES = ("sessions", "page_views", "units", "buy_button_pct")


def _traffic(company_id, periods):
    """{period: {ASIN: figures}} for these reports."""
    T, out = AcqTraffic, {p: {} for p in periods}
    if periods:
        with session_scope() as session:
            for r in session.query(T).filter(
                    T.company_id == company_id, T.platform == AMAZON,
                    T.date_from.in_({p[0] for p in periods})):
                if (r.date_from, r.date_to) in out:
                    out[r.date_from, r.date_to][r.product_id] = {
                        **{f: getattr(r, f) for f in FIGURES}, "sales": r.sales}
    return out


def search_rows(company_id, reports, now):
    """{ASIN: search query rows} of the reports that overlap the latest period; of two that
    overlap each other, the newer one."""
    T, chosen, out = AcqSearchTerm, set(), defaultdict(list)
    for r in sorted((r for r in reports if r["kind"] == SOURCE_QUERIES),
                    key=lambda r: (r["to"], r["from"]), reverse=True):
        if r["to"] >= now[0] and r["from"] <= now[1] and not any(
                code == r["product_id"] and start <= r["to"] and end >= r["from"]
                for code, start, end in chosen):
            chosen.add((r["product_id"], r["from"], r["to"]))
    if not chosen:
        return out
    with session_scope() as session:
        for row in session.query(T.product_id, T.date_from, T.date_to, T.term, T.impressions,
                                 T.clicks, T.orders, T.market_json).filter(
                T.company_id == company_id, T.platform == AMAZON, T.source == SOURCE_QUERIES,
                T.product_id.in_({c[0] for c in chosen})):
            if (row[0], row[1], row[2]) in chosen:
                out[row[0]].append({"term": row[3], "impressions": row[4], "clicks": row[5],
                                    "orders": row[6], **json.loads(row[7])})
    return {code: _by_term(rows) for code, rows in out.items()}


def _by_term(rows):
    """Weekly reports side by side, as one row per search."""
    out = {}
    for row in rows:
        have = out.setdefault(row["term"], {k: 0 for k in row if k != "term"} | {
            "term": row["term"]})
        for k, value in row.items():
            if k != "term":
                have[k] += value
    return list(out.values())


def _figures(tables, periods, code):
    """One product over some periods. A report lists every product with a visit, so one it
    leaves out had none."""
    found = [tables[p][code] for p in periods if code in tables[p]]
    total = {f: sum(r[f] or 0 for r in found) for f in ("sessions", "page_views", "units")}
    return {**total, "days": sum(map(engine.days_of, periods)), "absent": not found,
            "buy_button_pct": found[0]["buy_button_pct"] if len(periods) == 1 and found else None}


def cost_products(company_id):
    """{ASIN: {name, stock, order, currency, …}} of the cost sheet's Amazon products. Visits
    are counted per ASIN, so its SKUs count together: all their stock, the least they earn."""
    rows = defaultdict(list)
    for row in acq_costs.cost_rows(company_id, AMAZON):
        rows[row["product_id"]].append(row)
    out = {}
    for code, skus in rows.items():
        priced = [r for r in skus if r["order"][1] is not None]
        priced = [r for r in priced if r["currency"] == priced[0]["currency"]]
        lead = min(priced, key=lambda r: r["order"][1]) if priced else skus[0]
        stocks = [r["stock"] for r in skus]
        out[code] = {
            "product_id": code, "name": lead["name"] or code, "currency": lead["currency"],
            "kept": lead["order"][1], "costs_age_days": lead["costs_age_days"],
            "costs_stale": lead["costs_stale"],
            # One SKU in stock is enough; one unknown leaves the total unknown.
            "stock": (None if None in stocks and not any(stocks)
                      else sum(s or 0 for s in stocks))}
    return out


def _answer(code, diagnosis, now, was, answers, today):
    """(action key, the seller's answer when it still counts)."""
    since = ""
    for a in answers:
        if a["place"] == [code] and a["kind"] == diagnosis and a["state"] != ACQ_ACTION_LATER:
            start = now[0] if a["state"] == ACQ_ACTION_DONE or not was else was[-1][0]
            if start > date.fromisoformat(a["decided_on"]):
                since = max(since, a["decided_on"])
    key = hashlib.sha256(json.dumps([TRAFFIC, code, diagnosis, since]).encode()).hexdigest()
    answer = next((a for a in answers if a["key"] == key), None)
    if answer is None and diagnosis in engine.LISTING_FIXES:
        answer = next((a for a in answers if a["kind"] == engine.LISTING and a["place"] == [code]
                       and now[0] <= date.fromisoformat(a["decided_on"])), None)
    if answer and answer["state"] == ACQ_ACTION_LATER and answer["snooze_until"] <= today:
        answer = None
    return key, answer


def _follow(answers, periods):
    """{answer id: the newest report that starts after a fix and ends before the same fix was
    made again}, None while there is no report yet. A fix made again too soon is left out."""
    done = [(a, date.fromisoformat(a["decided_on"])) for a in answers
            if a["state"] == ACQ_ACTION_DONE]
    out = {}
    for a, day in done:
        again = min((d for b, d in done if d > day and (b["place"], b["kind"]) == (
            a["place"], a["kind"])), default=date.max)
        found = [p for p in periods if p[0] > day and p[1] <= again]
        if found or again == date.max:
            out[a["id"]] = max(found, key=lambda p: (p[1], engine.days_of(p)), default=None)
    return out


def _starts(answers, periods):
    """{answer id: the newest report that ended before a change with no figures of its own}:
    a listing can go live before the first traffic report is uploaded."""
    out = {}
    for a in answers:
        if a["state"] == ACQ_ACTION_DONE and not a["baseline"]:
            day = date.fromisoformat(a["decided_on"])
            out[a["id"]] = max((p for p in periods if p[1] < day),
                               key=lambda p: (p[1], engine.days_of(p)), default=None)
    return out


def judge(company_id, answers):
    """Every product's diagnosis, and what 效果追踪 needs to follow the fixes already made.
    `answers` are the seller's stored answers to earlier diagnoses, newest first."""
    rules, today = acq_imports.traffic_pack()["rules"], operator_items.business_today()
    reports = acq_imports.period_reports(company_id)
    periods = [(r["from"], r["to"]) for r in reports if r["kind"] == TRAFFIC]
    now, was = engine.latest(periods, rules)
    products = cost_products(company_id)
    out = {"rules": rules, "today": today, "answers": answers, "reports": reports,
           "now": now, "was": was, "wanted": engine.wanted(periods, today, rules),
           "products": [], "others": [],
           "age_days": None, "stale": False, "results": {},
           "hold": {code: engine.NO_STOCK for code, p in products.items() if p["stock"] == 0}}
    if now is None:
        out["results"] = {a["id"]: engine.outcome(a["kind"], a["baseline"], None, rules)
                          for a in answers if a["state"] == ACQ_ACTION_DONE}
        return out
    later, starts = _follow(answers, periods), _starts(answers, periods)
    tables = _traffic(company_id, {now, *was, *filter(None, later.values()),
                                   *filter(None, starts.values())})
    searches = search_rows(company_id, reports, now)
    out["age_days"] = (today - now[1]).days
    out["stale"] = out["age_days"] > rules["stale_days"]
    for code, product in products.items():
        item = {**product, "now": _figures(tables, [now], code),
                "was": _figures(tables, was, code) if was else None}
        if item["now"]["absent"] and (not was or item["was"]["absent"]):
            out["products"].append({**item, "diagnosis": None})
            continue
        item.update(engine.diagnose(item["now"], item["was"], product["stock"], rules,
                                    searches.get(code, ())))
        earns = product["kept"] if product["kept"] and product["kept"] > 0 else None
        item["stake"] = (item["lost"] * earns if earns and item["lost"]
                         and item["diagnosis"] in engine.FIXES else None)
        item["action_key"], item["answer"] = _answer(code, item["diagnosis"], now, was, answers,
                                                     today)
        if item["diagnosis"] == engine.BUY_BUTTON and not out["stale"] and not (
                item["answer"] and item["answer"]["state"] == ACQ_ACTION_DONE):
            out["hold"][code] = engine.BUY_BUTTON
        out["products"].append(item)
    out["products"].sort(key=lambda p: (-float(p.get("stake") or 0), -float(p.get("lost") or 0),
                                        p["product_id"]))
    out["others"] = sorted(((code, r["units"], r["sessions"]) for code, r in tables[now].items()
                            if code not in products), key=lambda r: (-r[1], -r[2], r[0]))
    for a in answers:
        if a["id"] in later:
            code, after, start = a["place"][0], later[a["id"]], starts.get(a["id"])
            base = a["baseline"] or (_figures(tables, [start], code) if start else {})
            out["results"][a["id"]] = engine.outcome(
                a["kind"], {} if base.get("absent") else base,
                _figures(tables, [after], code) if after else None, rules)
    return out


def scaled(item):
    """The earlier figures as if that period had been as long as the latest one."""
    now, was = item["now"], item["was"]
    if not was:
        return None
    scale = Decimal(now["days"]) / was["days"]
    return {f: float((was[f] * scale).quantize(Decimal(1))) for f in ("sessions", "units")}
