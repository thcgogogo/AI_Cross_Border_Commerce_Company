"""
acq_actions.py — AI 获客: 广告词清理 as a page, 本周行动, and what the seller did with each
suggestion (design doc: "AI 获客: design of the first six features", step 2).

Suggestions are worked out from the stored reports and the cost sheet on every request, so a
changed cost or a new file updates them all at once. Only the seller's answer is stored, one
`acq_actions` row each:

  * 已做    the change was made in Amazon today. The figures of that moment are kept as the
            starting point, and the term is judged afresh on later clicks only.
  * 不做    not suggested again, unless the verdict on that term changes.
  * 稍后    hidden for a week.

Nothing here changes an ad: the seller makes every change in Amazon.
"""
import hashlib
import io
import json
from collections import Counter
from datetime import date, datetime, timedelta

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from . import acq_amazon_engine as engine
from . import acq_costs, acq_imports, metrics_store, operator_items
from .acq_costs import ProductError
from .acq_imports import AMAZON, SOURCE_ADS, SOURCE_PRODUCTS
from .db import session_scope
from .models import (ACQ_ACTION_DECLINED, ACQ_ACTION_DONE, ACQ_ACTION_LATER, AcqAction,
                     AcqSearchTerm)

DECISIONS = {ACQ_ACTION_DONE: "已做", ACQ_ACTION_DECLINED: "不做", ACQ_ACTION_LATER: "稍后"}
MAX_WATCH = 100            # terms under 观察 on the page; the download has them all
MAX_KEYS = 1000
MAX_BRAND_WORDS = 20


def actions_pack():
    pack = acq_costs.need(acq_costs.load_yaml("actions"), "actions",
                          ("top", "snooze_days", "handled_days", "rough_usd"))
    acq_costs.need(pack["rough_usd"], "actions", acq_costs.sheet_pack()["currencies"])
    return pack


def validate_packs():
    """Called at boot, with acq_costs.validate_all_packs."""
    acq_imports.validate_pack()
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


def _answers(company_id):
    """The seller's stored answers, newest first."""
    with session_scope() as session:
        return [{"id": a.id, "key": a.action_key, "state": a.state, "kind": a.kind,
                 "snooze_until": a.snooze_until, **json.loads(a.suggestion_json)}
                for a in session.query(AcqAction)
                .filter(AcqAction.company_id == company_id, AcqAction.platform == AMAZON,
                        AcqAction.kind.in_(engine.VERDICTS))
                .order_by(AcqAction.decided_at.desc(), AcqAction.id.desc())]


def _judge(company_id):
    """The engine's result with each term's action key and the seller's answer to it."""
    pack = acq_imports.ads_pack()
    ads, adverts = _reports(company_id, pack["rules"])
    answers = _answers(company_id)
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
    return result


def _open(result):
    """Suggestions still waiting for the seller."""
    return [t for t in result["terms"] if t["verdict"] != engine.WATCH and not t["answer"]]


# ---------------------------------------------------------------------------
# For the pages
# ---------------------------------------------------------------------------
def _float(value):
    return None if value is None else round(float(value), 2)


def _term(term, markets):
    product, market = term["product"], markets[term["key"][:2]]
    return {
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


def search_terms(company_id):
    """Everything 广告词清理 shows."""
    result, handled_days = _judge(company_id), actions_pack()["handled_days"]
    terms = [t for t in result["terms"] if t["verdict"] != engine.WATCH]
    watch = sorted((t for t in result["terms"] if t["verdict"] == engine.WATCH),
                   key=lambda t: -t["spend"])
    recent = (result["today"] - timedelta(days=handled_days)).isoformat()
    return {
        "verdicts": [{"key": k, "label": v} for k, v in engine.VERDICTS.items()],
        "counts": Counter(t["verdict"] for t in result["terms"]),
        "terms": [_term(t, result["markets"]) for t in terms + watch[:MAX_WATCH]],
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


def weekly(company_id):
    """本周行动: the few open suggestions with the most money at stake. Old data gives none."""
    result, pack = _judge(company_id), actions_pack()
    waiting = [t for t in _open(result) if not result["markets"][t["key"][:2]]["stale"]]
    waiting.sort(key=lambda t: (-float(t["stake"]) * pack["rough_usd"][t["currency"]], t["key"]))
    return {"items": [_term(t, result["markets"]) for t in waiting[:pack["top"]]],
            "more": max(len(waiting) - pack["top"], 0),
            "has_data": bool(result["markets"]),
            "stale": bool(result["markets"]) and all(m["stale"] for m in
                                                     result["markets"].values())}


def export_xlsx(company_id):
    """Every judged term as a table to work through in Amazon."""
    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Font
    result = _judge(company_id)
    book = Workbook()
    page = book.active
    page.title = "广告词清理"
    head = ("判断", "搜索词", "怎么改", "建议出价", "币种", "国家", "广告活动", "广告组", "匹配",
            "商品", "ASIN", "点击", "花费", "订单", "平均点击价格", "广告后利润", "原因", "处理")
    rows = [(engine.VERDICTS[t["verdict"]], t["term"], t["how"], _float(t["bid"]), t["currency"],
             t["country"], t["campaign"], t["ad_group"], t["match"], t["product"]["name"],
             t["product"]["product_id"], t["clicks"], _float(t["spend"]), t["orders"],
             _float(t["cpc"]), _float(t["profit"]), t["why"],
             DECISIONS[t["answer"]["state"]] if t["answer"] else "")
            for t in result["terms"]]
    for line, values in enumerate((head, *rows), start=1):
        for at, value in enumerate(values, start=1):
            if isinstance(value, str):
                value = ILLEGAL_CHARACTERS_RE.sub("", value)
            cell = page.cell(row=line, column=at, value=value)
            if isinstance(value, str):
                cell.data_type = "s"          # shoppers write the terms: never a formula
            if line == 1:
                cell.font = Font(bold=True)
    for column, width in zip("ABCGHQ", (10, 32, 30, 26, 22, 60)):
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
        raise ProductError("请选择要处理的搜索词。")
    result, now = _judge(company_id), datetime.utcnow()
    wanted = {k for k in keys if isinstance(k, str)}
    found = [t for t in result["terms"]
             if t["action_key"] in wanted and t["verdict"] != engine.WATCH]
    if not found:
        raise ProductError("这条建议已经变了，请刷新页面再看。", 409)
    later = result["today"] + timedelta(days=actions_pack()["snooze_days"])
    try:
        with session_scope() as session:
            saved = {a.action_key: a for a in session.query(AcqAction).filter_by(
                company_id=company_id, platform=AMAZON)}
            for term in found:
                action = saved.get(term["action_key"])
                if action is None:
                    action = AcqAction(company_id=company_id, platform=AMAZON, created_at=now,
                                       action_key=term["action_key"], kind=term["verdict"])
                    session.add(action)
                market, average = result["markets"][term["key"][:2]], term["average"]
                action.product_id = term["product"]["product_id"]
                action.subject, action.currency = term["term"], term["currency"]
                action.stake, action.state = term["stake"].quantize(acq_costs.CENT), decision
                action.snooze_until = later if decision == ACQ_ACTION_LATER else None
                action.suggestion_json = json.dumps(
                    {"place": list(term["key"]), "bid": _float(term["bid"]),
                     "decided_on": result["today"].isoformat()}, ensure_ascii=False)
                action.baseline_json = json.dumps(
                    {"from": market["from"].isoformat(), "to": market["to"].isoformat(),
                     **{f: _float(term[f]) for f in ("spend", "cpc", "profit")},
                     "clicks": term["clicks"], "orders": term["orders"],
                     "kept": _float(term["product"]["order"][1]),
                     "limit": _float(term["product"]["order"][2]),
                     "product": {**average, "spend": _float(average["spend"])}})
                action.decided_at = action.updated_at = now
    except IntegrityError as e:              # the same click arrived twice
        raise ProductError("这条建议刚刚已经处理过了，请刷新页面。", 409) from e
    return len(found)


def undo(company_id, action_id):
    """Forget an answer, so the term is judged as if it had never been given."""
    with session_scope() as session:
        action = session.query(AcqAction).filter_by(
            company_id=company_id, id=action_id, platform=AMAZON).one_or_none()
        if action is None:
            return False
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
