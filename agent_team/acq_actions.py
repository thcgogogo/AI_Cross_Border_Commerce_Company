"""
acq_actions.py — AI 获客: 广告词清理, 流失诊断 and 达人利润榜 as pages, 本周行动, 效果追踪, and
what the seller did with each suggestion (design doc: "AI 获客: design of the first six
features", steps 2 to 5).

Suggestions are worked out from the stored reports and the cost sheet on every request, so a
changed cost or a new file updates them all at once. Only the seller's answer is stored, one
`acq_actions` row each:

  * 已做    the change was made on the platform today. The figures of that moment are kept as
            the starting point for 效果追踪, and only later days are judged from then on.
  * 不做    not suggested again, unless the verdict changes (a diagnosis: see acq_diagnosis).
  * 稍后    hidden for a week.

Nothing here changes an ad or a commission: the seller makes every change on the platform.
"""
import hashlib
import io
import json
from collections import Counter
from datetime import date, datetime, timedelta

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from . import acq_amazon_engine as engine
from . import acq_costs, acq_creators, acq_diagnosis, acq_imports, metrics_store, operator_items
from . import acq_tiktok_engine as tiktok
from . import acq_traffic_engine as traffic
from .acq_costs import ProductError
from .acq_imports import AMAZON, SOURCE_ADS, SOURCE_PRODUCTS, TIKTOK
from .db import session_scope
from .models import (ACQ_ACTION_DECLINED, ACQ_ACTION_DONE, ACQ_ACTION_LATER, ACQ_DRAFT_OPEN,
                     ACQ_DRAFT_USED, AcqAction, AcqDraft, AcqSearchTerm)

DECISIONS = {ACQ_ACTION_DONE: "已做", ACQ_ACTION_DECLINED: "不做", ACQ_ACTION_LATER: "稍后"}
MAX_WATCH = 100            # terms under 观察 on the page; the download has them all
MAX_OTHERS = 10            # products outside the cost sheet the page names
MAX_CREATORS = 100         # creators on the page, and MAX_FEW with too few orders to judge
MAX_FEW = 50
HOLD = {traffic.NO_STOCK: "缺货，先补货", traffic.BUY_BUTTON: "先拿回购买按钮"}
# What the traffic reports can follow: the fixes, and a new listing going live.
FOLLOWED = {**traffic.FIXES, traffic.LISTING: "新文案"}
MAX_KEYS = 1000
MAX_BRAND_WORDS = 20


def actions_pack():
    pack = acq_costs.need(acq_costs.load_yaml("actions"), "actions",
                          ("top", "snooze_days", "handled_days", "rough_usd"))
    acq_costs.need(pack["rough_usd"], "actions", acq_costs.sheet_pack()["currencies"])
    return pack


def validate_packs():
    """Called at boot, with acq_costs.validate_all_packs."""
    acq_imports.validate_packs()
    actions_pack()


# ---------------------------------------------------------------------------
# Working out the suggestions
# ---------------------------------------------------------------------------
def _reports(company_id, rules):
    """(search term rows, advertised product rows) recent enough to matter."""
    T = AcqSearchTerm
    shared = (T.market_json, T.campaign, T.ad_group, T.term, T.product_id, T.clicks,
              T.date_to)
    with session_scope() as session:
        mine = (T.company_id == company_id, T.platform == AMAZON)
        last = session.query(func.max(T.date_to)).filter(*mine, T.source == SOURCE_ADS).scalar()
        if last is None:
            return [], []
        since = last - timedelta(days=2 * rules["judge_days"])
        ads = [{"country": acq_imports.facts(m)[0], "as_of": acq_imports.facts(m)[1],
                "campaign": c, "ad_group": g, "term": t, "product_id": p, "clicks": n,
                "day": d, "currency": cur, "targeting": target, "match_type": match,
                "orders": orders, "spend": spend}
               for m, c, g, t, p, n, d, cur, target, match, orders, spend in session.query(
                   *shared, T.currency, T.targeting, T.match_type, T.orders, T.spend)
               .filter(*mine, T.source == SOURCE_ADS, T.date_to >= since)]
        adverts = [{"country": acq_imports.facts(m)[0], "campaign": c, "ad_group": g, "sku": t,
                    "product_id": p, "clicks": n, "date_to": d,
                    "as_of": acq_imports.facts(m)[1]}
                   for m, c, g, t, p, n, d in session.query(*shared)
                   .filter(*mine, T.source == SOURCE_PRODUCTS, T.date_to >= since)]
    return ads, adverts


def _answers(company_id, kinds, platform=AMAZON):
    """The seller's stored answers to suggestions of these kinds, newest first."""
    with session_scope() as session:
        return [{"id": a.id, "key": a.action_key, "state": a.state, "kind": a.kind,
                 "snooze_until": a.snooze_until, "currency": a.currency, "subject": a.subject,
                 "baseline": json.loads(a.baseline_json or "{}"),
                 **json.loads(a.suggestion_json)}
                for a in session.query(AcqAction)
                .filter(AcqAction.company_id == company_id, AcqAction.platform == platform,
                        AcqAction.kind.in_(kinds))
                .order_by(AcqAction.decided_at.desc(), AcqAction.id.desc())]


def _diagnose(company_id):
    return acq_diagnosis.judge(company_id, _answers(company_id, FOLLOWED))


def _creators(company_id):
    return acq_creators.judge(company_id, _answers(company_id, tiktok.FIXES, TIKTOK))


def _judge(company_id):
    """The engine's result with each term's action key and the seller's answer to it."""
    pack = acq_imports.ads_pack()
    ads, adverts = _reports(company_id, pack["rules"])
    answers = _answers(company_id, engine.VERDICTS)
    done = {}
    for a in answers:
        if a["state"] == ACQ_ACTION_DONE:
            place, day = tuple(a["place"]), date.fromisoformat(a["decided_on"])
            done[place] = max(done.get(place, day), day)
    result = engine.judge(ads, adverts, acq_costs.cost_rows(company_id, AMAZON), pack,
                          brand_words=brand_words(company_id), done=done)
    today, by_key = operator_items.business_today(), {a["key"]: a for a in answers}
    for m in result["markets"].values():
        m["age_days"] = max((today - m["last"]).days, 0)
        m["stale"] = m["age_days"] > pack["rules"]["stale_days"]
    for term in result["terms"]:
        since = done.get(term["key"])
        term["action_key"] = hashlib.sha256(json.dumps(
            [*term["key"], term["verdict"], since.isoformat() if since else ""]).encode()
        ).hexdigest()
        answer = by_key.get(term["action_key"])
        waiting = answer and answer["state"] == ACQ_ACTION_LATER
        term["answer"] = None if not answer or (
            waiting and answer["snooze_until"] <= today) else answer
    result.update(answers=answers, today=today, rules=pack["rules"],
                  has_products=bool(adverts) or any(r["product_id"] for r in ads))
    changes = [{"id": a["id"], "key": tuple(a["place"]),
                "day": date.fromisoformat(a["decided_on"]),
                "everywhere": a["baseline"].get("everywhere", False)}
               for a in answers if a["state"] == ACQ_ACTION_DONE]
    after = engine.follow(ads, result["markets"], changes, pack["rules"])
    result["results"] = {a["id"]: engine.outcome(a["kind"], _start(a["baseline"]), after[a["id"]],
                                                 pack["rules"])
                         for a in answers if a["id"] in after}
    return result


def _start(base):
    """A saved starting point. The first ones did not count their days."""
    span = (date.fromisoformat(base["to"]) - date.fromisoformat(base["from"])).days + 1
    return {"days": span, **base}


def _held(term, hold):
    """Why more advertising should wait for this term's product, or None."""
    return hold.get(term["product"]["product_id"]) if term["verdict"] in (
        engine.RAISE, engine.ISOLATE) else None


def _open(result):
    """Suggestions still waiting for the seller."""
    return [t for t in result["terms"] if t["verdict"] != engine.WATCH and not t["answer"]]


# ---------------------------------------------------------------------------
# For the pages
# ---------------------------------------------------------------------------
def _float(value):
    return None if value is None else round(float(value), 2)


def _term(term, markets, hold):
    product, market = term["product"], markets[term["key"][:2]]
    return {
        "type": "term", "hold": HOLD.get(_held(term, hold)),
        "key": term["action_key"], "term": term["term"], "verdict": term["verdict"],
        "label": engine.VERDICTS[term["verdict"]], "why": term["why"], "how": term["how"],
        "country": term["country"], "currency": term["currency"],
        "campaign": term["campaign"], "ad_group": term["ad_group"], "match": term["match"],
        "code": term["code"], "brand": term["brand"], "clicks": term["clicks"],
        "orders": term["orders"], "spend": _float(term["spend"]), "cpc": _float(term["cpc"]),
        "profit": _float(term["profit"]), "bid": _float(term["bid"]),
        "stake": _float(term["stake"]),
        "from": market["from"].isoformat(), "to": market["to"].isoformat(),
        "product": {"name": product["name"] or product["product_id"],
                    "product_id": product["product_id"], "sku": product["sku"],
                    "kept": _float(product["order"][1]), "limit": _float(product["order"][2]),
                    "costs_age_days": product["costs_age_days"],
                    "costs_stale": product["costs_stale"]},
        "products": term["products"],
        "answer": term["answer"] and {"id": term["answer"]["id"],
                                      "label": DECISIONS[term["answer"]["state"]]},
    }


def search_terms(company_id, whole=False):
    """Everything 广告词清理 shows. `whole` leaves out no term under 观察, for a question about
    one of them (chat_facts)."""
    result, handled_days = _judge(company_id), actions_pack()["handled_days"]
    hold = _diagnose(company_id)["hold"]
    terms = [t for t in result["terms"] if t["verdict"] != engine.WATCH]
    watch = sorted((t for t in result["terms"] if t["verdict"] == engine.WATCH),
                   key=lambda t: -t["spend"])
    recent = (result["today"] - timedelta(days=handled_days)).isoformat()
    return {
        "verdicts": [{"key": k, "label": v} for k, v in engine.VERDICTS.items()],
        "counts": Counter(t["verdict"] for t in result["terms"]),
        "terms": [_term(t, result["markets"], hold)
                  for t in terms + watch[:None if whole else MAX_WATCH]],
        "quiet": result["quiet"], "quiet_days": result["rules"]["quiet_days"],
        "credit_days": result["rules"]["credit_days"],
        "has_products": result["has_products"],
        "markets": [{"country": country, "currency": currency, "stale": m["stale"],
                     "age_days": m["age_days"], "last": m["last"].isoformat(),
                     "from": m["from"] and m["from"].isoformat(),
                     "to": m["to"] and m["to"].isoformat()}
                    for (country, currency), m in sorted(result["markets"].items())],
        "blocked": [{**b, "spend": _float(b["spend"])} for b in result["blocked"]],
        "handled": [{"id": a["id"], "label": DECISIONS[a["state"]],
                     "verdict": engine.VERDICTS[a["kind"]], "term": a["place"][4],
                     "campaign": a["place"][2], "ad_group": a["place"][3],
                     "currency": a["place"][1], "bid": a["bid"], "decided_on": a["decided_on"],
                     "snooze_until": a["snooze_until"] and a["snooze_until"].isoformat()}
                    for a in result["answers"] if a["decided_on"] >= recent],
        "brand_words": brand_words(company_id),
    }


def _product(item, flow):
    """One product's diagnosis for the pages."""
    now, was, usual = item["now"], item["was"], acq_diagnosis.scaled(item)
    return {
        "type": "product", "key": item["action_key"], "verdict": item["diagnosis"],
        "label": traffic.STATES[item["diagnosis"]], "fix": item["diagnosis"] in traffic.FIXES,
        "title": item["name"], "product_id": item["product_id"], "why": item["why"],
        "how": item["how"], "stake": _float(item["stake"]), "currency": item["currency"],
        "from": flow["now"][0].isoformat(), "to": flow["now"][1].isoformat(),
        "kept": _float(item["kept"]), "costs_age_days": item["costs_age_days"],
        "costs_stale": item["costs_stale"],
        "rewrite": item["diagnosis"] in traffic.LISTING_FIXES,
        "now": {"sessions": now["sessions"], "units": now["units"], "conversion": _rate(now),
                "buy_button": _float(now["buy_button_pct"])},
        "was": usual and {**usual, "conversion": _rate(was)},
        "searches": [{"term": r["term"], **{k: _percent(r[k]) for k in
                                            ("impressions", "clicks", "orders")}}
                     for r in item["searches"]],
        "answer": item["answer"] and {"id": item["answer"]["id"],
                                      "label": DECISIONS[item["answer"]["state"]]},
    }


def _percent(share):
    return None if share is None else round(float(share * 100), 1)


def _rate(figures):
    return round(figures["units"] / figures["sessions"] * 100, 1) if figures["sessions"] else None


def diagnosis(company_id):
    """Everything 流失诊断 shows."""
    flow = _diagnose(company_id)
    judged = [p for p in flow["products"] if p["diagnosis"]]

    def period(p):
        return {"from": p[0].isoformat(), "to": p[1].isoformat(), "days": traffic.days_of(p)}

    return {
        "now": flow["now"] and period(flow["now"]),
        "was": period((flow["was"][-1][0], flow["was"][0][1])) if flow["was"] else None,
        "wanted": [period(p) for p in flow["wanted"]],
        "age_days": flow["age_days"], "stale": flow["stale"],
        "products": [_product(p, flow) for p in judged],
        "unlisted": [{"title": p["name"], "product_id": p["product_id"]}
                     for p in flow["products"] if not p["diagnosis"]],
        "others": [{"product_id": code, "units": units, "sessions": sessions}
                   for code, units, sessions in flow["others"][:MAX_OTHERS]],
        "others_count": len(flow["others"]),
        "has_searches": any(r["kind"] == acq_imports.SOURCE_QUERIES for r in flow["reports"]),
        "reports": [{"kind": r["kind"], "label": acq_imports.PERIOD_LABELS[r["kind"]],
                     "product_id": r["product_id"], "rows": r["rows"],
                     **period((r["from"], r["to"]))} for r in flow["reports"]],
    }


def _creator(item, board):
    """One creator of 达人利润榜 for the pages."""
    units, start = item["units"], item["answered"]
    profit, fix = item.get("profit"), item["verdict"] in tiktok.FIXES
    if not units and not item["samples"]:
        profit = None                      # nothing settled and nothing sent: no result yet
    since = max(d for d in (board["from"], start) if d) if board["from"] else None
    return {
        "type": "creator", "key": item["action_key"], "verdict": item["verdict"], "fix": fix,
        "label": tiktok.VERDICTS.get(item["verdict"], "没有判断"), "creator": item["creator"],
        "why": item["why"], "how": item["how"], "stake": _float(item["stake"]),
        "hold": HOLD[traffic.NO_STOCK] if item["verdict"] == tiktok.MORE and item["sold_out"]
        else None,
        "rate": _float(item["rate"]), "currency": item["currency"],
        "from": since and since.isoformat(), "to": board["last"] and board["last"].isoformat(),
        "product": {"product_id": item["product_id"], "name": item["product"],
                    "count": item["products"]},
        "sales": _float(item["sales"]), "orders": item["orders"], "units": units,
        "refunded": item["refunded"], "commission": _float(item["commission"]),
        "commission_pct": _percent(item["commission"] / item["revenue"]) if item["revenue"]
        else None,
        "samples": item["samples"], "sample_cost": _float(item.get("sample_cost")),
        "profit": _float(profit), "each": _float(profit / units) if profit and units else None,
        "keep": _float(item["target"] / units) if units and profit is not None else None,
        "cost": _float((item["costs"] + item["refund_cost"]) / units)
        if units and profit is not None else None,
        "pending": item["pending"], "pending_sales": _float(item["pending_sales"]),
        "reason": item["reason"], "lacking": item["lacking"], "guessed": item["guessed"],
        "costs_age_days": item["costs_age_days"], "costs_stale": item["costs_stale"],
        "samples_age_days": item["samples_age_days"],
        "samples_stale": item["samples_age_days"] > board["rules"]["judge_days"],
        "answer": item["answer"] and {"id": item["answer"]["id"],
                                      "label": DECISIONS[item["answer"]["state"]]},
    }


def _ranked(board):
    """Creators by what the seller keeps, then those without a profit by their sales."""
    rough = actions_pack()["rough_usd"]
    return sorted(board["creators"], key=lambda c: (
        "profit" not in c, -float(c.get("profit", c["sales"])) * rough[c["currency"]],
        c["creator"], c["currency"]))


def creators(company_id, whole=False):
    """Everything 达人利润榜 shows. `whole` leaves out no creator (chat_facts)."""
    board, pack = _creators(company_id), actions_pack()
    ranked, few = [], []
    for c in _ranked(board):
        small = c["orders"] < board["rules"]["min_orders"] and c["verdict"] not in tiktok.FIXES
        (few if small else ranked).append(c)
    recent = (board["today"] - timedelta(days=pack["handled_days"])).isoformat()
    return {
        "creators": [_creator(c, board) for c in ranked[:None if whole else MAX_CREATORS]],
        "few": [_creator(c, board) for c in few[:None if whole else MAX_FEW]],
        "more": max(len(ranked) - MAX_CREATORS, 0), "few_count": len(few),
        "from": board["from"] and board["from"].isoformat(),
        "to": board["last"] and board["last"].isoformat(),
        "age_days": board["age_days"], "stale": board["stale"], "unknown": board["unknown"],
        "min_orders": board["rules"]["min_orders"], "judge_days": board["rules"]["judge_days"],
        "handled": [{"id": a["id"], "label": DECISIONS[a["state"]],
                     "verdict": tiktok.FIXES[a["kind"]], "creator": a["place"][0],
                     "rate": a["rate"] if a["kind"] == tiktok.CUT else None,
                     "decided_on": a["decided_on"],
                     "snooze_until": a["snooze_until"] and a["snooze_until"].isoformat()}
                    for a in board["answers"] if a["decided_on"] >= recent],
        "shares": {str(pk): {"sales": _float(s["sales"]), "from": s["from"].isoformat(),
                             "to": s["to"].isoformat(),
                             "commission_pct": s["commission_pct"] and round(
                                 float(s["commission_pct"]), 1)}
                   for pk, s in board["shares"].items()},
    }


def overview(company_id):
    """总览: 本周行动 and 效果追踪."""
    ads, flow, pack = _judge(company_id), _diagnose(company_id), actions_pack()
    board = _creators(company_id)
    return {"actions": _weekly(ads, flow, board, pack),
            "results": _results(ads, flow, board, pack)}


def _weekly(ads, flow, board, pack):
    """本周行动: the few open suggestions with the most money at stake, on every platform.
    Old data gives none, and nothing asks for more of a product that cannot sell."""
    fresh = [t for t in _open(ads) if not ads["markets"][t["key"][:2]]["stale"]
             and not _held(t, flow["hold"])]
    waiting = [(t, _term(t, ads["markets"], flow["hold"])) for t in fresh]
    if not flow["stale"]:
        waiting += [(p, _product(p, flow)) for p in flow["products"]
                    if p["diagnosis"] and p["stake"] and not p["answer"]]
    if not board["stale"]:
        shown = [(c, _creator(c, board)) for c in board["creators"]
                 if c["verdict"] in tiktok.FIXES and c["stake"] and not c["answer"]]
        waiting += [(c, page) for c, page in shown if not page["hold"]]
    waiting.sort(key=lambda w: (-float(w[0]["stake"]) * pack["rough_usd"][w[0]["currency"]],
                                w[0]["action_key"]))
    ages = ([m["stale"] for m in ads["markets"].values()]
            + ([flow["stale"]] if flow["now"] else []) + ([board["stale"]] if board["last"] else []))
    return {"items": [shown for _s, shown in waiting[:pack["top"]]],
            "more": max(len(waiting) - pack["top"], 0),
            "has_data": bool(ages), "stale": bool(ages) and all(ages)}


def _results(ads, flow, board, pack):
    """效果追踪: what followed each change the seller marked 已做, newest first."""
    since, out = (ads["today"] - timedelta(days=pack["handled_days"])).isoformat(), []
    names = {p["product_id"]: p["name"] for p in flow["products"]}
    results = {**ads["results"], **flow["results"], **board["results"]}
    for a in ads["answers"] + flow["answers"] + board["answers"]:
        found = results.get(a["id"])
        if not found or a["decided_on"] < since:
            continue
        term, creator = a["kind"] in engine.VERDICTS, a["kind"] in tiktok.FIXES
        aim = found.get("aim", "profit")
        show = _percent if aim in ("conversion", "commission", "refunds") else _float
        out.append({
            "id": a["id"], "decided_on": a["decided_on"], "currency": a["currency"],
            "follow_days": ads["rules"]["follow_days"],
            "label": engine.VERDICTS[a["kind"]] if term else tiktok.FIXES[a["kind"]] if creator
            else FOLLOWED[a["kind"]],
            "title": a["place"][4] if term else f"@{a['subject']}" if creator
            else names.get(a["place"][0], a["subject"]),
            "where": f"{a['place'][2]} › {a['place'][3]}" if term else "TikTok Shop 达人"
            if creator else a["place"][0],
            "state": found["state"], "state_label": engine.RESULTS[found["state"]], "aim": aim,
            "before": show(found["before"]), "after": show(found["after"]),
            "note": _follow_note(a["kind"], found, board["rules"]) if creator else "",
            # A term that was stopped and still gets clicks was probably not blocked.
            "still_clicks": found["clicks"] if a["kind"] == engine.STOP
            and found["state"] in (engine.UNCLEAR, engine.WORSE) else 0})
    return sorted(out, key=lambda r: (r["decided_on"], r["id"]), reverse=True)


def _follow_note(kind, found, rules):
    """Why there is nothing to compare yet after a change to a creator, "" when there is."""
    if found["state"] != tiktok.WAITING:
        return "" if found["before"] is not None else "这些订单都退款了，没有佣金可以对比。"
    if kind == tiktok.MORE:
        return f"之后的订单还不满 {rules['follow_days']} 天，请继续每周上传联盟订单。"
    later = f"新佣金 {rules['rate_wait_days']} 天后才生效。" if kind == tiktok.CUT else ""
    return f"{later}之后已结算的订单还不满 {rules['min_orders']} 个，请继续每周上传联盟订单。"


def export_xlsx(company_id):
    """Every judged term as a table to work through in Amazon."""
    result = _judge(company_id)
    head = ("判断", "搜索词", "怎么改", "建议出价", "币种", "国家", "广告活动", "广告组", "匹配",
            "商品", "ASIN", "点击", "花费", "订单", "平均点击价格", "广告后利润", "原因", "处理")
    rows = [(engine.VERDICTS[t["verdict"]], t["term"], t["how"], _float(t["bid"]), t["currency"],
             t["country"], t["campaign"], t["ad_group"], t["match"], t["product"]["name"],
             t["product"]["product_id"], t["clicks"], _float(t["spend"]), t["orders"],
             _float(t["cpc"]), _float(t["profit"]), t["why"],
             DECISIONS[t["answer"]["state"]] if t["answer"] else "")
            for t in result["terms"]]
    return _workbook("广告词清理", head, rows, dict(zip("ABCGHQ", (10, 32, 30, 26, 22, 60))))


def export_creators_xlsx(company_id):
    """Every creator of 达人利润榜, also the ones the page has no room for."""
    board = _creators(company_id)
    head = ("判断", "达人", "怎么做", "币种", "商品", "商品 ID", "已结算订单", "件数", "退款件数",
            "销售额", "佣金", "佣金比例（%）", "样品", "样品成本", "利润（未含广告费）",
            "平均每件利润", "待结算订单", "原因", "处理")
    rows = [(c["label"], c["creator"], c["how"], c["currency"], c["product"]["name"],
             c["product"]["product_id"], c["orders"], c["units"], c["refunded"], c["sales"],
             c["commission"], c["commission_pct"], c["samples"], c["sample_cost"], c["profit"],
             c["each"], c["pending"],
             c["why"] or f"{'币种不同' if c['reason'] == tiktok.OTHER_CURRENCY else '还没填好成本'}："
                         f"{'、'.join(c['lacking'])}",
             c["answer"]["label"] if c["answer"] else "")
            for c in (_creator(item, board) for item in _ranked(board))]
    return _workbook("达人利润榜", head, rows, dict(zip("ABCEFR", (10, 24, 44, 24, 22, 60))))


def _workbook(title, head, rows, widths):
    """One table as an .xlsx file."""
    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Font
    book = Workbook()
    page = book.active
    page.title = title
    for line, values in enumerate((head, *rows), start=1):
        for at, value in enumerate(values, start=1):
            if isinstance(value, str):
                value = ILLEGAL_CHARACTERS_RE.sub("", value)
            cell = page.cell(row=line, column=at, value=value)
            if isinstance(value, str):
                cell.data_type = "s"          # others write terms and names: never a formula
            if line == 1:
                cell.font = Font(bold=True)
    for column, width in widths.items():
        page.column_dimensions[column].width = width
    page.freeze_panes = "C2"
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


# ---------------------------------------------------------------------------
# The seller's answers
# ---------------------------------------------------------------------------
def decide(company_id, keys, decision):
    """Store the seller's answer to suggestions, by the keys the page showed. Returns how
    many were stored; raises ProductError when none is current any more."""
    if decision not in DECISIONS:
        raise ProductError("请选择：已做、不做或稍后。")
    if not isinstance(keys, list) or not keys or len(keys) > MAX_KEYS:
        raise ProductError("请选择要处理的建议。")
    wanted, now = {k for k in keys if isinstance(k, str)}, datetime.utcnow()
    ads, flow, board = _judge(company_id), _diagnose(company_id), _creators(company_id)
    found = [_term_record(t, ads["markets"]) for t in ads["terms"]
             if t["action_key"] in wanted and t["verdict"] != engine.WATCH]
    found += [_product_record(p, flow) for p in flow["products"]
              if p["diagnosis"] in traffic.FIXES and p["action_key"] in wanted]
    found += [_creator_record(c, board) for c in board["creators"]
              if c["verdict"] in tiktok.FIXES and c["action_key"] in wanted]
    if not found:
        raise ProductError("这条建议已经变了，请刷新页面再看。", 409)
    later = ads["today"] + timedelta(days=actions_pack()["snooze_days"])
    try:
        with session_scope() as session:
            saved = {a.action_key: a for a in session.query(AcqAction).filter_by(
                company_id=company_id)}
            for r in found:
                action = saved.get(r["key"])
                if action is None:
                    action = AcqAction(company_id=company_id, created_at=now, kind=r["kind"],
                                       platform=r.get("platform", AMAZON), action_key=r["key"])
                    session.add(action)
                action.product_id, action.currency = r["product_id"], r["currency"]
                action.subject, action.state = r["subject"][:512], decision
                action.stake = r["stake"] and r["stake"].quantize(acq_costs.CENT)
                action.snooze_until = later if decision == ACQ_ACTION_LATER else None
                action.suggestion_json = json.dumps(
                    {**r["suggestion"], "decided_on": ads["today"].isoformat()},
                    ensure_ascii=False)
                action.baseline_json = json.dumps(r["baseline"])
                action.decided_at = action.updated_at = now
    except IntegrityError as e:              # the same click arrived twice
        raise ProductError("这条建议刚刚已经处理过了，请刷新页面。", 409) from e
    return len(found)


def _term_record(term, markets):
    """What is stored with an answer about a search term. A term that gets its own keyword
    is followed in the whole account, so its starting point is the whole account too."""
    market, average, product = markets[term["key"][:2]], term["average"], term["product"]
    base = {f: term[f] for f in ("clicks", "orders", "spend", "days")}
    if term["verdict"] == engine.ISOLATE:
        clicks, orders, spend = term["everywhere"]
        base = {"clicks": clicks, "orders": orders, "spend": spend, "everywhere": True,
                "days": sum(market["from"] <= d <= market["to"] for d in market["days"])}
    return {
        "key": term["action_key"], "kind": term["verdict"], "stake": term["stake"],
        "product_id": product["product_id"], "subject": term["term"],
        "currency": term["currency"],
        "suggestion": {"place": list(term["key"]), "bid": _float(term["bid"])},
        "baseline": {**base, "spend": _float(base["spend"]),
                     "from": market["from"].isoformat(), "to": market["to"].isoformat(),
                     "cpc": _float(term["cpc"]), "profit": _float(term["profit"]),
                     "kept": _float(product["order"][1]), "limit": _float(product["order"][2]),
                     "product": {**average, "spend": _float(average["spend"])}}}


def _product_record(item, flow):
    """What is stored with an answer about a diagnosis."""
    return {
        "key": item["action_key"], "kind": item["diagnosis"], "stake": item["stake"],
        "product_id": item["product_id"], "subject": item["name"], "currency": item["currency"],
        "suggestion": {"place": [item["product_id"]]},
        "baseline": {**item["now"], "buy_button_pct": _float(item["now"]["buy_button_pct"]),
                     "from": flow["now"][0].isoformat(), "to": flow["now"][1].isoformat()}}


def _creator_record(item, board):
    """What is stored with an answer about a creator. The samples counted so far belong to
    the orders so far; later verdicts count only new ones."""
    first = max(d for d in (board["from"], item["answered"]) if d) if board["from"] else None
    return {
        "platform": TIKTOK, "key": item["action_key"], "kind": item["verdict"],
        "stake": item["stake"], "product_id": item["product_id"] or None,
        "subject": item["creator"], "currency": item["currency"],
        "suggestion": {"place": [item["creator"], item["currency"]], "rate": _float(item["rate"])},
        "baseline": {
            **{f: item[f] for f in ("orders", "units", "refunded", "placed")},
            **{f: _float(item[f]) for f in ("sales", "revenue", "commission", "profit")},
            "samples": item["samples_total"],
            "days": (board["last"] - first).days + 1 if first else 0}}


def listing_action(company_id, product, draft_id):
    """The row that says a new listing went live today, for 效果追踪. It starts from the newest
    traffic report; without one, from a report uploaded later (acq_diagnosis)."""
    flow, now = _diagnose(company_id), datetime.utcnow()
    item = next((p for p in flow["products"] if p["product_id"] == product["product_id"]
                 and p["diagnosis"] and not p["now"]["absent"]), None)
    return AcqAction(
        company_id=company_id, platform=AMAZON, kind=traffic.LISTING, state=ACQ_ACTION_DONE,
        action_key=hashlib.sha256(json.dumps([traffic.LISTING, draft_id]).encode()).hexdigest(),
        product_id=product["product_id"], subject=product["name"][:512],
        currency=product["currency"], decided_at=now, created_at=now, updated_at=now,
        suggestion_json=json.dumps({"place": [product["product_id"]], "draft": draft_id,
                                    "decided_on": flow["today"].isoformat()}),
        baseline_json=json.dumps(_product_record(item, flow)["baseline"] if item else {}))


def undo(company_id, action_id):
    """Forget an answer, so the term is judged as if it had never been given. A listing that
    was not live after all is a draft again."""
    with session_scope() as session:
        action = session.query(AcqAction).filter_by(
            company_id=company_id, id=action_id).one_or_none()
        if action is None:
            return False
        if action.kind == traffic.LISTING:
            session.query(AcqDraft).filter_by(
                company_id=company_id, state=ACQ_DRAFT_USED,
                id=json.loads(action.suggestion_json)["draft"]).update(
                {"state": ACQ_DRAFT_OPEN, "used_at": None})
        session.delete(action)
    return True


# ---------------------------------------------------------------------------
# The seller's brand words (kept in the company profile)
# ---------------------------------------------------------------------------
def brand_words(company_id):
    settings = metrics_store.get_profile(company_id).get("acquisition") or {}
    return list(settings.get("brand_words") or [])


def save_brand_words(company_id, text):
    """Words separated by commas or lines. Their searches are never suggested for 停投."""
    if not isinstance(text, str):
        raise ProductError("请填写品牌词。")
    words = []
    for word in text.replace("，", ",").replace("、", ",").replace("\n", ",").split(","):
        word = " ".join(word.split()).lower()
        if word and word not in words:
            words.append(word)
    if len(words) > MAX_BRAND_WORDS or any(len(w) > 60 for w in words):
        raise ProductError(f"最多 {MAX_BRAND_WORDS} 个品牌词，每个不超过 60 个字符。")
    settings = metrics_store.get_profile(company_id).get("acquisition") or {}
    metrics_store.merge_profile(company_id, {"acquisition": {**settings, "brand_words": words}})
    return words
