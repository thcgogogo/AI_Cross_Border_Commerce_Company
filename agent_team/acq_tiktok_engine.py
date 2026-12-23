"""
acq_tiktok_engine.py — AI 获客, TikTok Shop: 达人利润榜 (design doc: "AI 获客: design of the
first six features", step 5). Pure: no database, no file, no model.

A creator is judged by what the seller keeps, because the creator with the most sales can
earn the least. Over the creator's settled orders:

    profit = items kept     x (price - other costs)  -  commission
           - items refunded x other costs
           - samples        x other costs

A refunded item or a sample costs everything the sheet lists, because the goods often cannot
be resold. The profit is compared with the profit to keep on every item sold, refunded ones
included:

    加大合作  it reaches it
    降佣金    it does not, and a lower commission would: the page shows the rate
    查退款    no commission is low enough, but without the refunds it would reach it
    暂停      anything else, such as samples that never brought an order
    观察      it falls short, but refunds as many as these can be chance (exact binomial, 5%)
    数据不足  fewer than 10 settled orders

What TikTok's ads cost per creator is not in any file, so every profit leaves it out and the
page says so.

效果追踪 (`outcome`) looks at the one figure each change was meant to move: orders per week,
the commission rate or the refund rate. It says what followed, never what caused it.
"""
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal

from .acq_amazon_engine import BETTER, UNCLEAR, WAITING, WORSE, at_most
from .acq_traffic_engine import moved

MORE, CUT, REFUNDS, PAUSE, WATCH, FEW = (
    "creator_more", "creator_cut", "creator_refunds", "creator_pause", "creator_watch",
    "creator_few")
FIXES = {MORE: "加大合作", CUT: "降佣金", REFUNDS: "查退款", PAUSE: "暂停"}
VERDICTS = {**FIXES, WATCH: "观察", FEW: "数据不足"}
# What each change is meant to move. Nothing is left to follow after 暂停.
AIMS = {MORE: "orders", CUT: "commission", REFUNDS: "refunds"}
NO_COSTS, OTHER_CURRENCY = "no_costs", "currency"       # why a creator gets no verdict

SETTLED, PENDING, CANCELLED = "settled", "pending", "cancelled"
_HUNDRED = Decimal(100)
_ZERO = Decimal(0)


# ---------------------------------------------------------------------------
# Adding up a creator's orders
# ---------------------------------------------------------------------------
def standing(word, refunded, statuses):
    """Where a stored line stands, from TikTok's own status word. An order that failed was
    refunded, which counts, or cancelled before delivery, which cost nothing."""
    if word in statuses["settled"]:
        return SETTLED
    if word in statuses["failed"]:
        return SETTLED if refunded else CANCELLED
    return PENDING


def commission_of(line):
    """What a line cost in commission: what was paid, or the rate on the items kept."""
    if line["commission_amount"] is not None:
        return line["commission_amount"]
    kept = line["quantity"] - line["refunded_quantity"]
    return line["price"] * kept * (line["commission_pct"] or 0) / _HUNDRED


def add_up(lines, samples=0, sample_cost=None):
    """The exact figures of settled lines. Each line has its order_id, quantity,
    refunded_quantity, price, commission_pct, commission_amount, and `other` and `keep`: the
    other costs and the profit to keep of one item, None when the cost sheet has none."""
    orders, units, refunded = set(), 0, 0
    sales = revenue = commission = costs = lost = target = _ZERO
    priced = True
    for r in lines:
        kept = r["quantity"] - r["refunded_quantity"]
        orders.add(r["order_id"])
        units += r["quantity"]
        refunded += r["refunded_quantity"]
        sales += r["price"] * r["quantity"]
        revenue += r["price"] * kept
        commission += commission_of(r)
        if r["other"] is None:
            priced = False
        elif priced:
            costs += r["other"] * kept
            lost += r["other"] * r["refunded_quantity"]
            target += r["keep"] * r["quantity"]
    out = {"orders": len(orders), "units": units, "refunded": refunded, "sales": sales,
           "revenue": revenue, "commission": commission, "samples": samples}
    if priced and (sample_cost is not None or not samples):
        given = samples * (sample_cost or _ZERO)
        out.update(costs=costs, refund_cost=lost, sample_cost=given, target=target,
                   profit=revenue - costs - commission - lost - given)
    return out


# ---------------------------------------------------------------------------
# One creator
# ---------------------------------------------------------------------------
def pct(share):
    return f"{(share * _HUNDRED).quantize(Decimal('0.1'), ROUND_HALF_UP)}%"


def judge(t, rules, money, *, any_orders=True, answered=""):
    """{verdict, why, how, rate, stake} from what `add_up` returned. `money` writes an amount
    in the creator's currency. `rate` is the most commission (%) that still leaves the profit
    to keep. `any_orders` says whether the creator brought any order at all, settled or not,
    and `answered` the day the seller last acted on this creator, "" when never."""
    out = {"verdict": FEW, "why": "", "how": "", "rate": None, "stake": None}
    if t["orders"] < rules["min_orders"]:
        if not any_orders and t["samples"] >= rules["lost_samples"]:
            return {**out, "verdict": PAUSE, "stake": t["sample_cost"],
                    "why": f"寄了 {t['samples']} 个样品，成本 {money(t['sample_cost'])}，"
                           "还没有带来订单。",
                    "how": "先别再寄样品。"}
        since = f"{answered} 处理之后，" if answered else ""
        return {**out, "why": f"{since}已结算的订单有 {t['orders']} 个，"
                              f"满 {rules['min_orders']} 个才能判断。"}
    units, short = t["units"], t["target"] - t["profit"]
    each = (f"平均每件{'赚' if t['profit'] >= 0 else '亏'} {money(abs(t['profit']) / units)}")
    aim = f"你想留的 {money(t['target'] / units)}"
    top = ((t["commission"] - short) / t["revenue"] * _HUNDRED).quantize(
        Decimal("0.1"), ROUND_FLOOR) if t["revenue"] else None
    if short <= 0:
        return {**out, "verdict": MORE, "rate": top, "stake": -short,
                "why": f"{each}，达到了{aim}。",
                "how": "优先给这个达人寄新品、发定向邀请。"}
    if _may_be_chance(t, rules):
        return {**out, "verdict": WATCH,
                "why": f"{each}，比{aim} 少。但 {units} 件里退了 {t['refunded']} 件，"
                       "这个数量可能只是碰巧，再看看。"}
    if top is not None and top >= rules["min_commission_pct"]:
        return {**out, "verdict": CUT, "rate": top, "stake": short,
                "why": f"{each}，比{aim} 少。",
                "how": f"把佣金从 {pct(t['commission'] / t['revenue'])} 降到 {top}% 或更低。"
                       f"公开合作的新佣金 {rules['rate_wait_days']} 天后才生效。"}
    free = t["profit"] + t["commission"]                     # with no commission at all
    back = t["sales"] - t["revenue"]                         # what the refunds took back
    even = f"就算佣金是 0，平均每件也只{'赚' if free >= 0 else '会亏'} {money(abs(free) / units)}。"
    if free + back >= t["target"] and back > t["sample_cost"]:
        return {**out, "verdict": REFUNDS, "stake": short,
                "why": f"{units} 件里退了 {t['refunded']} 件（{pct(Decimal(t['refunded']) / units)}），"
                       f"{even}",
                "how": "先看退款原因：视频里说的尺寸、材质和效果，和实物是不是一样。"}
    kept = units - t["refunded"]
    room = (t["revenue"] - t["costs"]) / kept if kept else _ZERO
    if kept and room * units < t["target"]:
        return {**out, "verdict": PAUSE, "stake": short,
                "why": f"不算佣金、退款和样品，每件也只{'赚' if room >= 0 else '会亏'} "
                       f"{money(abs(room))}，不够{aim}。",
                "how": "先提高售价或降低成本，再找达人带这个商品。"}
    given = f"寄了 {t['samples']} 个样品，成本 {money(t['sample_cost'])}。" if t["samples"] else ""
    return {**out, "verdict": PAUSE, "stake": short, "why": f"{given}{even}",
            "how": "先别再寄样品，暂停和这个达人合作。" if given else "先暂停和这个达人合作。"}


def _may_be_chance(t, rules):
    """Whether a creator who falls short may only have been unlucky: at the refund rate that
    would just reach the target, are this many refunds still usual?"""
    units, refunded = t["units"], t["refunded"]
    kept = units - refunded
    if not refunded or not kept:
        return False
    earned = (t["revenue"] - t["costs"] - t["commission"]) / kept
    lost = t["refund_cost"] / refunded
    room = earned * units - t["sample_cost"] - t["target"]
    if room <= 0 or earned + lost <= 0:
        return False                      # short even without a single refund
    fair = float(room / (units * (earned + lost)))
    return 1 - at_most(refunded - 1, units, fair) >= rules["chance"]


# ---------------------------------------------------------------------------
# 效果追踪
# ---------------------------------------------------------------------------
def outcome(verdict, base, after, rules):
    """{state, aim, before, after}. `base` was saved with the answer; `after` counts what
    came later: days and placed (orders placed, settled or not), and the settled orders,
    units, refunded, commission and revenue."""
    aim = AIMS[verdict]
    out = {"state": WAITING, "aim": aim, "before": None, "after": None}
    if aim == "orders":
        if after["days"] < rules["follow_days"]:
            return out
        change = moved(after["placed"], after["days"], base["placed"], base["days"], rules)
        return {**out, "state": {"more": BETTER, "less": WORSE}.get(change, UNCLEAR),
                "before": Decimal(base["placed"]) / base["days"] * 7,
                "after": Decimal(after["placed"]) / after["days"] * 7}
    if after["orders"] < rules["min_orders"]:
        return out
    if aim == "refunds":
        change = moved(after["refunded"], after["units"], base["refunded"], base["units"], rules)
        return {**out, "state": {"less": BETTER, "more": WORSE}.get(change, UNCLEAR),
                "before": Decimal(base["refunded"]) / base["units"],
                "after": Decimal(after["refunded"]) / after["units"]}
    rates = [Decimal(str(t["commission"])) / Decimal(str(t["revenue"])) if t["revenue"] else None
             for t in (base, after)]
    if None in rates:                     # everything was refunded: no rate to compare
        return {**out, "state": UNCLEAR}
    before, now = rates
    state = UNCLEAR if abs(before - now) < Decimal("0.001") else BETTER if now < before else WORSE
    return {**out, "state": state, "before": before, "after": now}
