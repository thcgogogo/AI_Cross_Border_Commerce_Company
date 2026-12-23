"""
acq_creators.py — AI 获客: 达人利润榜 from the stored affiliate orders, the cost sheet, the
samples the seller entered and the seller's answers (design doc: "AI 获客: design of the first
six features", step 5). The rules are in acq_tiktok_engine; acq_actions puts the results on
the pages.

Worked out again on every request, like the ad verdicts. A verdict looks at the orders of the
last 90 days. A creator who also sells a product without costs shows sales but no profit,
because part of it would be missing.

An answer restarts the count: after 已做 only later orders and later samples are judged, and
after 降佣金 only those placed once the new rate is in force. 不做 holds until the verdict
changes.

The same orders say how much of a product's sales creators bring (`shares`), which 佣金 +
广告上限 needs.
"""
import hashlib
import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import ROUND_CEILING, Decimal

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from . import acq_costs, acq_imports, operator_items
from . import acq_tiktok_engine as engine
from .acq_costs import ProductError
from .acq_imports import TIKTOK
from .db import session_scope
from .acq_outreach_engine import ENDED, SAMPLED
from .models import ACQ_ACTION_DONE, ACQ_ACTION_LATER, AcqCreator, AcqCreatorOrder

FIELDS = ("order_id", "sku", "product_id", "creator", "currency", "ordered_on", "price",
          "quantity", "refunded_quantity", "commission_pct", "commission_amount",
          "settlement_status")
MAX_SAMPLES = 1000


# ---------------------------------------------------------------------------
# What is stored
# ---------------------------------------------------------------------------
def _lines(company_id, days):
    """(the last order day, the lines of the `days` up to it, oldest first)."""
    T = AcqCreatorOrder
    mine = (T.company_id == company_id, T.platform == TIKTOK)
    with session_scope() as session:
        last = session.query(func.max(T.ordered_on)).filter(*mine).scalar()
        if last is None:
            return None, []
        return last, [dict(zip(FIELDS, row)) for row in session.query(
            *(getattr(T, f) for f in FIELDS)).filter(
            *mine, T.ordered_on > last - timedelta(days=days)).order_by(T.ordered_on, T.id)]


def _samples(company_id):
    """{creator: {samples, product_id, currency, entered}} of creators who got samples."""
    with session_scope() as session:
        return {c.handle: {"samples": c.samples, "product_id": c.product_id or "",
                           "currency": c.currency, "entered": c.updated_at}
                for c in session.query(AcqCreator).filter(
                    AcqCreator.company_id == company_id, AcqCreator.platform == TIKTOK,
                    AcqCreator.samples > 0)}


def save_samples(company_id, data):
    """Remember how many samples a creator got of one product: {creator, product (the cost
    sheet row), samples}. 0 forgets them. With `delivered_on`, the day the last one arrived,
    邀请与样品跟进 waits for the video."""
    handle = acq_costs.as_text(data.get("creator")).lstrip("@").lower()
    count = acq_costs.plain_number(acq_costs.as_text(data.get("samples")))
    product = next((r for r in acq_costs.cost_rows(company_id, TIKTOK)
                    if str(r["id"]) == str(data.get("product"))), None)
    problems = []
    if not handle or len(handle) > 128 or any(c.isspace() for c in handle):
        problems.append("请填写达人用户名，中间不能有空格。")
    if count is None or count != count.to_integral_value() or not 0 <= count <= MAX_SAMPLES:
        problems.append(f"样品数要填 0 到 {MAX_SAMPLES} 的整数。")
    if product is None:
        problems.append("请选择寄出的商品。")
    delivered = None
    if "delivered_on" in data:
        delivered = _delivered(data["delivered_on"], problems)
        if count == 0:
            problems.append("寄过样品才有送达日期，样品数至少填 1。")
    if problems:
        raise ProductError(problems)
    now = datetime.utcnow()
    try:
        with session_scope() as session:
            creator = session.query(AcqCreator).filter_by(
                company_id=company_id, platform=TIKTOK, handle=handle).one_or_none()
            if creator is None:
                creator = AcqCreator(company_id=company_id, platform=TIKTOK, handle=handle,
                                     created_at=now)
                session.add(creator)
            creator.samples, creator.product_id = int(count), product["product_id"]
            creator.currency, creator.updated_at = product["currency"], now
            if delivered:
                creator.state, creator.reminders = SAMPLED, 0
                creator.sample_delivered_on = delivered
            elif not count and creator.state == SAMPLED:
                creator.state, creator.sample_delivered_on = ENDED, None
    except IntegrityError as e:              # the same form arrived twice
        raise ProductError("这个达人刚刚已经保存过了，请刷新页面。", 409) from e


def _delivered(text, problems):
    today = operator_items.business_today()
    try:
        day = date.fromisoformat(acq_costs.as_text(text))
    except ValueError:
        problems.append("请填写样品送达的日期。")
        return None
    if not today - timedelta(days=365) <= day <= today:
        problems.append("送达日期要在过去一年内，不能晚于今天。")
    return day


# ---------------------------------------------------------------------------
# What an item costs
# ---------------------------------------------------------------------------
class _Costs:
    """The cost sheet row that prices a line."""

    def __init__(self, company_id):
        self.rows, self.found = defaultdict(list), {}
        for row in acq_costs.cost_rows(company_id, TIKTOK):
            self.rows[row["product_id"]].append(row)

    def of(self, product_id, sku, currency):
        """{row, reason, sure}. A product with several SKUs goes by the line's own, or by the
        one that earns least when the sheet does not say which it is (`sure` is False)."""
        key = (product_id, sku, currency)
        if key not in self.found:
            same = self.rows.get(product_id, [])
            mine = [r for r in same if r["currency"] == currency]
            mine = ([r for r in mine if sku and r["sku"] == sku]
                    or [r for r in mine if not r["sku"]] or mine)
            reason = (None if mine else engine.OTHER_CURRENCY if same else engine.NO_COSTS)
            if any(r["order"][0] == acq_costs.STATE_MISSING for r in mine):
                reason = engine.NO_COSTS
            row = min(mine, key=lambda r: (r["order"][2], r["id"])) if not reason else None
            self.found[key] = {"row": row, "reason": reason, "sure": len(mine) == 1}
        return self.found[key]

    def name(self, product_id):
        return next((r["name"] for r in self.rows.get(product_id, ()) if r["name"]), "")

    def sold_out(self, product_id):
        """The sheet says no SKU of it is left."""
        rows = self.rows.get(product_id, ())
        return bool(rows) and all(r["stock"] == 0 for r in rows)


# ---------------------------------------------------------------------------
# Judging
# ---------------------------------------------------------------------------
def _starts(answers, rules):
    """{(creator, currency): {day, from, samples}} of the latest 已做 on each creator: only
    orders placed after `from` are judged."""
    out = {}
    for a in answers:
        place, day = tuple(a["place"]), date.fromisoformat(a["decided_on"])
        if a["state"] == ACQ_ACTION_DONE and (place not in out or day > out[place]["day"]):
            out[place] = {"day": day, "from": _in_force(a["kind"], day, rules),
                          "samples": a["baseline"]["samples"]}
    return out


def _in_force(kind, day, rules):
    return day + timedelta(days=rules["rate_wait_days"] if kind == engine.CUT else 0)


def judge(company_id, answers):
    """Every creator's profit and verdict, and what 效果追踪 and 佣金 + 广告上限 need.
    `answers` are the seller's stored answers to earlier verdicts, newest first."""
    pack, sheet = acq_imports.orders_pack(), acq_costs.sheet_pack()
    rules, today = pack["rules"], operator_items.business_today()
    last, lines = _lines(company_id, rules["judge_days"])
    costs, given, starts = _Costs(company_id), _samples(company_id), _starts(answers, rules)
    out = {"rules": rules, "today": today, "answers": answers, "last": last, "creators": [],
           "from": lines[0]["ordered_on"] if lines else None, "unknown": [], "results": {},
           "shares": {}, "stale": False, "age_days": None}
    unknown, groups = set(), defaultdict(list)
    known = set().union(*pack["statuses"].values())
    for line in lines:
        word = (line["settlement_status"] or "").lower()
        line["standing"] = engine.standing(word, line["refunded_quantity"], pack["statuses"])
        if word not in known:
            unknown.add(line["settlement_status"] or "（空）")
        if line["standing"] == engine.CANCELLED:
            continue
        priced = costs.of(line["product_id"], line["sku"], line["currency"])
        line["priced"], row = priced, priced["row"]
        line["other"] = row and acq_costs.other_costs(row, line["price"])
        line["keep"] = row and row["keep_profit"]
        groups[line["creator"], line["currency"]].append(line)
    for handle, sample in given.items():
        # Samples belong to the shop whose currency the product is priced in.
        groups.setdefault((handle, sample["currency"]), [])
    for place, mine in groups.items():
        out["creators"].append(_creator(place, mine, given.get(place[0]), starts.get(place),
                                        costs, rules, sheet, answers, today, last))
    out["creators"].sort(key=lambda c: c["creator"])
    out["unknown"] = sorted(unknown)
    if last:
        out["age_days"] = max((today - last).days, 0)
        out["stale"] = out["age_days"] > rules["stale_days"]
        out["shares"] = _shares(lines, last, rules["share_days"])
    out["results"] = _follow(answers, groups, last, rules)
    return out


def _creator(place, lines, sample, start, costs, rules, sheet, answers, today, last):
    handle, currency = place
    sample = sample if sample and sample["currency"] == currency else None
    if start:
        lines = [r for r in lines if r["ordered_on"] > start["from"]]
    settled = [r for r in lines if r["standing"] == engine.SETTLED]
    sold = defaultdict(int)
    for r in lines:
        sold[r["product_id"]] += r["quantity"]
    if sample and not sold:
        sold[sample["product_id"]] = 0
    count = max(sample["samples"] - (start["samples"] if start else 0), 0) if sample else 0
    price = costs.of(sample["product_id"], "", currency) if sample else None
    used = [r["priced"] for r in settled] + ([price] if count else [])
    each = price["row"] and acq_costs.other_costs(price["row"], price["row"]["price"]) \
        if count else None
    totals = engine.add_up(settled, count, each)
    rows = {p["row"]["id"]: p["row"] for p in used if p["row"]}.values()
    waiting = {r["order_id"] for r in lines if r["standing"] == engine.PENDING}
    main = max(sold, key=lambda code: (sold[code], code), default="")
    reasons = {p["reason"] for p in used if p["reason"]}
    lacking = sorted({r["product_id"] for r in settled if r["priced"]["reason"]}
                     | ({sample["product_id"]} if count and price["reason"] else set()))
    item = {
        "creator": handle, "currency": currency, **totals, "pending": len(waiting),
        "pending_sales": sum((r["price"] * r["quantity"] for r in lines
                              if r["standing"] == engine.PENDING), Decimal(0)),
        "placed": len({r["order_id"] for r in lines}),
        "product_id": main, "product": costs.name(main), "products": len(sold),
        "reason": (engine.NO_COSTS if engine.NO_COSTS in reasons else next(iter(reasons), None)),
        "lacking": [costs.name(code) or code for code in lacking],
        "guessed": any(p["row"] and not p["sure"] for p in used),
        "costs_age_days": max((r["costs_age_days"] for r in rows), default=0),
        "costs_stale": any(r["costs_stale"] for r in rows),
        "samples_total": sample["samples"] if sample else 0,
        "samples_age_days": max((datetime.utcnow() - sample["entered"]).days, 0) if sample else 0,
        "sold_out": costs.sold_out(main), "answered": start and start["day"],
        "verdict": None, "why": "", "how": "", "rate": None, "stake": None,
        "action_key": None, "answer": None}
    if "profit" not in totals:
        return item
    # Samples "without an order" only mean something when a file would show that order.
    silent = not lines and last and (not start or last > start["from"])
    item.update(engine.judge(
        totals, rules, lambda value: acq_costs.money_text(value, currency, sheet),
        any_orders=not silent, answered=start["day"].isoformat()[5:] if start else ""))
    since = start["day"].isoformat() if start else ""
    item["action_key"] = hashlib.sha256(json.dumps(
        [TIKTOK, handle, currency, item["verdict"], since]).encode()).hexdigest()
    answer = next((a for a in answers if a["key"] == item["action_key"]), None)
    if not (answer and answer["state"] == ACQ_ACTION_LATER and answer["snooze_until"] <= today):
        item["answer"] = answer
    return item


def _follow(answers, groups, last, rules):
    """{answer id: what followed}: each change until the next one on the same creator. One
    that was replaced before it could show anything is left out."""
    out, done = {}, [(a, tuple(a["place"]), date.fromisoformat(a["decided_on"])) for a in answers
                     if a["state"] == ACQ_ACTION_DONE and a["kind"] in engine.AIMS]
    changes = [(tuple(a["place"]), date.fromisoformat(a["decided_on"])) for a in answers
               if a["state"] == ACQ_ACTION_DONE]
    for a, place, day in done:
        after = _in_force(a["kind"], day, rules)
        again = min((d for p, d in changes if p == place and d > day), default=None)
        until = min(d for d in (again, last or day) if d)
        lines = [r for r in groups.get(place, ()) if after < r["ordered_on"] <= until]
        found = engine.outcome(a["kind"], a["baseline"], {
            "days": max((until - after).days, 0), "placed": len({r["order_id"] for r in lines}),
            **engine.add_up([r for r in lines if r["standing"] == engine.SETTLED])}, rules)
        if not (again and found["state"] == engine.WAITING):
            out[a["id"]] = found
    return out


# ---------------------------------------------------------------------------
# The creator share for 佣金 + 广告上限
# ---------------------------------------------------------------------------
def _shares(lines, last, days):
    """{cost sheet row id: {sales, commission_pct, from, to}} of the last `days` days, for
    lines whose row is certain. An order still waiting counts: the ads count it too."""
    start, totals = last - timedelta(days=days - 1), {}
    for r in lines:
        if r["ordered_on"] < start or r["standing"] == engine.CANCELLED \
                or not r["priced"]["row"] or not r["priced"]["sure"]:
            continue
        sums = totals.setdefault(r["priced"]["row"]["id"], [Decimal(0)] * 3)
        kept = r["price"] * (r["quantity"] - r["refunded_quantity"])
        for i, value in enumerate((r["price"] * r["quantity"], kept, engine.commission_of(r))):
            sums[i] += value
    return {pk: {"sales": sales, "from": start, "to": last,
                 "commission_pct": commission / kept * 100 if kept else None}
            for pk, (sales, kept, commission) in totals.items() if sales}


def fill_share(company_id, product_pk, data):
    """What 佣金 + 广告上限 saves. With `total_sales`, the product's whole sales over the days
    of its creator share, the share is worked out instead of typed in. It is rounded up: a
    higher share asks more of the ads."""
    text = acq_costs.as_text(data.get("total_sales"))
    if not text:
        return data
    found = judge(company_id, [])["shares"].get(product_pk)
    total = acq_costs.plain_number(text)
    if found is None:
        raise ProductError("还没有这个商品的达人订单，请直接填达人订单占比。")
    if total is None or total <= 0:
        raise ProductError(f"总销售额不是数字：{text[:40]}")
    if total < found["sales"]:
        raise ProductError("总销售额比达人带来的还少，请检查是不是同一段时间、同一个商品。")
    share = (found["sales"] / total * 100).quantize(Decimal("0.1"), ROUND_CEILING)
    return {**data, "creator_share_pct": str(share)}
