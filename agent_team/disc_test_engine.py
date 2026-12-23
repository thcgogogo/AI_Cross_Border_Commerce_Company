"""
disc_test_engine.py — 试卖: do enough clicks end in an order to break even (pure: no
database, no network, no model).

    needed  = cost per click / what an order earns before ads

The test is judged at two click counts only, set before any money is spent. Looking every day
would make luck look like proof.

    first   no order by now would happen to a product that breaks even less than 5% of the
            time: 停
    second  enough clicks to prove a good product four times out of five (exact binomial, 5%):
            clearly better than breaking even is 补货, clearly worse is 停, else 继续

The click counts stay as they were set; the result uses what the clicks really cost. Amazon
adds orders to a day for a week, so a point is judged once its days are complete.
"""
from datetime import timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from functools import lru_cache
from math import ceil, log, log1p

from .acq_amazon_engine import at_most

GO, UNKNOWN, NO = "go", "unknown", "no"
NOT_YET, RUNNING, CARRY_ON, RESTOCK, STOP = "还没开始", "试卖中", "继续", "补货", "停"
_STEADY = 3          # the second point must hold for this many click counts in a row


def limits(clicks, needed, chance):
    """(the most orders that are clearly too few, the fewest that are clearly enough) after so
    many clicks; None where no number of orders would show it."""
    worse, better = None, 0
    while at_most(better, clicks, needed) <= chance:
        worse, better = better, better + 1
    while better <= clicks and 1 - at_most(better - 1, clicks, needed) > chance:
        better += 1
    return worse, better if better <= clicks else None


@lru_cache(maxsize=1024)
def points(needed, chance, power, good_times, good_step_pct):
    """The two click counts for a product that needs this share of clicks (a Decimal under 1)
    to order."""
    first = ceil(log(chance) / log1p(-float(needed)))
    step = Decimal(str(good_step_pct))
    good = min(float((needed * 100 * good_times / step).to_integral_value(ROUND_CEILING)
                     * step / 100), 1.0)
    clicks, held, enough = first, 0, 0
    while held < _STEADY:
        clicks += 1
        while 1 - at_most(enough - 1, clicks, float(needed)) > chance:   # only ever grows
            enough += 1
        held = held + 1 if 1 - at_most(enough - 1, clicks, good) >= power else 0
    return first, clicks - _STEADY + 1


def _pct(value):
    return float((Decimal(value) * 100).quantize(Decimal("0.1"), ROUND_HALF_UP))


def plan(kept, click_cost, rules, fixed=None):
    """What to do at which point, for the page. `fixed` are the click counts of a test that has
    started."""
    needed = click_cost / kept
    first, second = fixed or points(needed, rules["chance"], rules["power"],
                                    rules["good_times"], rules["good_step_pct"])
    worse, better = limits(second, float(needed), rules["chance"])
    return {"needed_pct": _pct(needed), "first": first, "first_cost": float(first * click_cost),
            "second": second, "second_cost": float(second * click_cost),
            "worse": worse, "better": better}


def _until(days, clicks):
    """The figures up to the first day on which the clicks reach this count, or None. `ready`
    is when the orders of all those days are complete; None when they are."""
    total = {"clicks": 0, "orders": 0, "spend": Decimal(0), "day": None, "complete": True}
    for d in days:
        for f in ("clicks", "orders", "spend"):
            total[f] += d[f]
        total["day"], total["complete"] = d["day"], total["complete"] and d["complete"]
        if clicks and total["clicks"] >= clicks:
            return total
    return None if clicks else total


def judge(days, first, second, kept, limit, click_cost, credit_days, today, rules, money):
    """{answer, title, reason, clicks, orders, spend, to, over} of a running test.

    days    [{day, clicks, orders, spend, complete}] in order, from the day it started;
            `complete` when Amazon no longer adds orders to that day
    kept    what an order earns before ads, `limit` the most to spend on winning one
    money   writes an amount inside a sentence"""
    so_far = _until(days, 0)
    out = {"answer": UNKNOWN, "title": RUNNING, "over": False, "to": so_far["day"],
           **{f: so_far[f] for f in ("clicks", "orders", "spend")}}

    def share(x):
        """Orders the clicks needed, at what they really cost."""
        return (x["spend"] / x["clicks"] or click_cost) / kept

    def wait(x, said):
        ready = x["day"] + timedelta(days=credit_days + 1)
        when = "现在请" if ready <= today else f"请在 {ready.isoformat()} 或以后"
        return {**out, "reason": f"{said}先暂停这个商品的广告。Amazon 会在 {credit_days} 天内把晚到的"
                                 f"订单补进来，{when}重新下载报告再上传。"}

    def stop(x, said):
        return {**out, "answer": NO, "title": STOP, "over": True,
                "reason": f"{said}，花了 {money(x['spend'])} 广告费。保本的商品碰巧卖成这样的"
                          f"可能不到 {rules['chance'] * 100:g}%。停下来，不要再进货。"}

    if not so_far["clicks"]:
        return {**out, "reason": f"还没有广告数据。到 {first} 次点击时第一次判断。"}
    x = _until(days, first)
    if x is None:
        return {**out, "reason": f"{_sold(so_far)}，到 {first} 次点击时第一次判断。"}
    if not x["orders"]:
        said = f"到 {x['day'].isoformat()}，{x['clicks']:,} 次点击，一单都没有"
        if not x["complete"]:
            return wait(x, said + "。")
        if at_most(0, x["clicks"], float(share(x))) <= rules["chance"]:
            return stop(x, said)
    x = _until(days, second)
    if x is None:
        return {**out, "reason": f"{_sold(so_far)}，到 {second} 次点击时再判断。"}
    if not x["complete"]:
        return wait(x, f"到 {x['day'].isoformat()}，{_sold(x)}，点击已经够判断了。")
    needed = share(x)
    worse, better = limits(x["clicks"], float(needed), rules["chance"])
    said = f"到 {x['day'].isoformat()}，{_sold(x)}（{_pct(Decimal(x['orders']) / x['clicks']):g}%）"
    if worse is not None and x["orders"] <= worse:
        return stop(x, f"{said}，明显低于保本要的 {_pct(needed):g}%")
    if better is None or x["orders"] < better:
        return {**out, "title": CARRY_ON, "over": True,
                "reason": f"{said}，保本要 {_pct(needed):g}%，还看不出能不能赚钱。可以继续小量卖，"
                          f"也可以先降成本或改售价，再重新试一次。"}
    each = x["spend"] / x["orders"]
    return {**out, "answer": GO, "title": RESTOCK, "over": True,
            "reason": f"{said}，明显高于保本要的 {_pct(needed):g}%，可以补货。" + (
                f"不过每单花了 {money(each)} 广告费，超过了上限 {money(max(limit, Decimal(0)))}，"
                f"先把出价降下来，才留得住你想要的利润。" if each > limit else "")}


def _sold(x):
    return f"{x['clicks']:,} 次点击带来 {x['orders']:,} 单" if x["orders"] else (
        f"{x['clicks']:,} 次点击，还没有订单")
