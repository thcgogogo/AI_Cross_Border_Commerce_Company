"""
acq_traffic_engine.py — AI 获客, Amazon: 流失诊断, and what followed a fix (design doc: "AI
获客: design of the first six features", step 3). Pure: no database, no file, no model.

A product's latest four weeks are compared with its own four weeks before, and the first
check that applies is the one thing to fix:

    缺货          the cost sheet says there is no stock
    丢了购买按钮  the buy button was held less than 90% of the time
    没有下降      it sold about as much as before
    数据不足      it sold less, but so few that chance explains it
    访客减少 or 转化下降, whichever explains more of the lost units

The lost units are split at the average of the two periods, so both parts add up to them:

    from visits      = visits lost     x average conversion
    from conversion  = conversion lost x average visits

The search query report says where shoppers drop out. Each search has its own habits, so the
product is compared search by search with what its share of the step before would give:

    没点击  clicks well below its share of impressions
    没购买  purchases well below its share of clicks
    没曝光  visits fell though those who see it click as usual: too few see it

"Fell", "held less" and "well below" all need results that chance alone would give less than
5% of the time (exact binomial).
"""
from datetime import timedelta
from decimal import ROUND_HALF_DOWN, ROUND_HALF_UP, Decimal

from .acq_amazon_engine import BETTER, UNCLEAR, WAITING, WORSE, at_most

NO_STOCK, BUY_BUTTON, VISITS, CONVERSION = "no_stock", "buy_button", "visits", "conversion"
UNSEEN, UNCLICKED, UNBOUGHT = "unseen", "unclicked", "unbought"
NO_DATA, FINE = "no_data", "fine"
FIXES = {NO_STOCK: "缺货", BUY_BUTTON: "丢了购买按钮", VISITS: "访客减少",
         CONVERSION: "转化下降", UNSEEN: "没曝光", UNCLICKED: "没点击", UNBOUGHT: "没购买"}
STATES = {**FIXES, NO_DATA: "数据不足", FINE: "没有下降"}
HOW = {
    NO_STOCK: "先补货，到货前暂停它的广告。到货后把成本表里的库存改掉。",
    BUY_BUTTON: "先看库存和价格。拿回购买按钮之前，不要给它加广告。",
    VISITS: "看看这段时间有没有停过广告、改过标题。再去「广告词清理」找能加价的词。",
    CONVERSION: "对比这段时间的价格、优惠券、评价和主图，先改回变差的那一项。",
    UNSEEN: "在「广告词清理」里，给赚钱的词加价。",
    UNCLICKED: "先改标题，再看主图和价格。",
    UNBOUGHT: "先改五点描述，处理差评里的问题，再试优惠券。",
}
# What each fix is meant to move, and so what 效果追踪 looks at.
AIMS = {NO_STOCK: "units", BUY_BUTTON: "units", VISITS: "visits", UNSEEN: "visits",
        UNCLICKED: "visits", CONVERSION: "conversion", UNBOUGHT: "conversion"}
# A new listing (acq_listing) is no diagnosis, but it answers these and is followed like one.
LISTING = "listing"
LISTING_FIXES = (UNCLICKED, UNBOUGHT, CONVERSION)
AIMS[LISTING] = "conversion"
MAX_SEARCHES = 5


# ---------------------------------------------------------------------------
# Which reports to compare
# ---------------------------------------------------------------------------
def days_of(period):
    return (period[1] - period[0]).days + 1


def before(periods, target, rules):
    """The reports for the four weeks before `target` (first day, last day): one of four
    weeks, or shorter ones side by side. [] when there are none."""
    edge, found = target[0], []
    while sum(map(days_of, found)) < rules["period_days"]:
        near = [p for p in periods if p[1] < edge
                and (edge - p[1]).days - 1 <= rules["gap_days"]]
        if not near:
            break
        found.append(max(near, key=lambda p: (p[1], days_of(p))))
        edge = found[-1][0]
    return found


def latest(periods, rules):
    """(newest report, the reports to compare it with), or (None, [])."""
    if not periods:
        return None, []
    end = max(p[1] for p in periods)
    choices = [(p, before(periods, p, rules)) for p in periods if p[1] == end]
    return max(choices, key=lambda c: (bool(c[1]), days_of(c[0])))


def wanted(periods, today, rules):
    """The periods the seller should download next, newest first. They end on a Saturday, so
    the reports of any two weeks line up."""
    end = today - timedelta(days=rules["lag_days"])
    end -= timedelta(days=(end.weekday() - 5) % 7)
    whole = timedelta(days=rules["period_days"] - 1)
    newest, compared = latest(periods, rules)
    out = []
    if newest is None or newest[1] < end:
        newest = (end - whole, end)
        compared = before(periods, newest, rules)
        out.append(newest)
    if not compared:
        last = newest[0] - timedelta(days=1)
        out.append((last - whole, last))
    return out


# ---------------------------------------------------------------------------
# One product
# ---------------------------------------------------------------------------
def moved(now, over, was, was_over, rules):
    """How a count changed against its base (days, or visits): less | more | same, or unsure
    when the change is big but chance alone could give it."""
    if not over or not was_over:
        return "unsure"
    usual = Decimal(was) * over / was_over
    if abs(now - usual) < usual * rules["min_change_pct"] / 100 or now == usual:
        return "same"
    share = float(Decimal(over) / (over + was_over))
    if now < usual:
        return "less" if at_most(now, now + was, share) < rules["chance"] else "unsure"
    return "more" if 1 - at_most(now - 1, now + was, share) < rules["chance"] else "unsure"


def _rate(part, whole):
    return Decimal(part) / whole if whole else Decimal(0)


def _count(value):
    return f"{int(Decimal(value).quantize(Decimal(1), ROUND_HALF_UP)):,}"


def _pct(value):
    return f"{(value * 100).quantize(Decimal('0.1'), ROUND_HALF_UP)}%"


def _split(now, was, scale):
    """(units lost, from fewer visits, from lower conversion), whole numbers that add up."""
    visits, rate = was["sessions"] * scale, _rate(was["units"], was["sessions"])
    lost = was["units"] * scale - now["units"]
    new_rate = _rate(now["units"], now["sessions"])
    # Nobody came, so there is no conversion to compare.
    from_visits = ((visits - now["sessions"]) * (rate + new_rate) / 2 if now["sessions"]
                   else lost)
    whole = lost.quantize(Decimal(1), ROUND_HALF_UP)
    small = min(from_visits, lost - from_visits, key=abs).quantize(Decimal(1), ROUND_HALF_DOWN)
    if from_visits >= lost - from_visits:
        return int(whole), int(whole - small), int(small)
    return int(whole), int(small), int(whole - small)


def _split_text(lost, visits, conversion):
    parts = [(visits, "访客减少", "访客增加"), (conversion, "转化下降", "转化提高")]
    parts.sort(key=lambda p: -p[0])
    text = [f"{down}约占 {_count(n)} 件" if n > 0 else f"{up}补回约 {_count(-n)} 件"
            for n, down, up in parts if n]
    return f"少卖约 {_count(lost)} 件：{'，'.join(text)}。"


def diagnose(now, was, stock, rules, searches=()):
    """{diagnosis, why, how, lost, searches} of one product.

    now, was   {days, sessions, page_views, units, buy_button_pct, absent}: the latest
               period and the ones before it, or None when there is no earlier report.
               `absent` is True when the report does not list the product
    stock      from the cost sheet, None when the seller did not fill it in
    searches   rows of the search query report: term, and impressions, clicks, orders of the
               product and (all_…) of everyone"""
    out = {"diagnosis": None, "why": "", "how": "", "lost": None, "searches": []}

    def found(diagnosis, why, how=None, **more):
        return {**out, "diagnosis": diagnosis, "why": why, "how": how or HOW.get(diagnosis, ""),
                **more}

    scale = Decimal(now["days"]) / was["days"] if was else None
    if was:
        out["lost"] = max(was["units"] * scale - now["units"], Decimal(0))
    if stock == 0:
        # What it usually sells is what an empty shelf costs.
        usual = max(was["units"] * scale if was else 0, Decimal(now["units"]))
        return found(NO_STOCK, "成本表里的库存是 0。", lost=usual)
    held, views = now["buy_button_pct"], now["page_views"] or now["sessions"]
    if held is not None and held < rules["buy_button_pct"] and at_most(
            int((views * held / 100).to_integral_value(ROUND_HALF_UP)), views,
            rules["buy_button_pct"] / 100) < rules["chance"]:
        return found(BUY_BUTTON, f"只有 {_pct(held / 100)} 的浏览里，购买按钮是你的；"
                                 f"正常应该在 {rules['buy_button_pct']}% 以上。",
                     "先确认有没有缺货（成本表没有填库存），再看价格。拿回购买按钮之前，"
                     "不要给它加广告。" if stock is None else None)
    if not was:
        return found(NO_DATA, "还没有再之前四周的报告，没法对比。")

    usual = was["units"] * scale
    change = moved(now["units"], now["days"], was["units"], was["days"], rules)
    if now["units"] >= usual or change == "same":
        return found(FINE, "卖得和之前差不多，或者更多。")
    if change == "unsure" or not was["sessions"]:
        return found(NO_DATA, f"少卖约 {_count(usual - now['units'])} 件，但数量太少，"
                              "可能只是正常波动。")
    if now["absent"]:
        return found(VISITS, "最近的报告里没有这个商品，可能已经下架，或者被限制展示。",
                     "先在 Amazon 后台看它是不是还在售。")
    lost, visits, conversion = _split(now, was, scale)
    why, stage = _split_text(lost, visits, conversion), _stages(searches, rules)
    if visits >= conversion:
        if stage and stage[UNCLICKED]["below"]:
            s = stage[UNCLICKED]
            return found(UNCLICKED, f"{why}搜索里看到它的人很少点进来：按它的曝光占比，应有约 "
                         f"{_count(s['expected'])} 次点击，实际 {_count(s['own'])} 次。",
                         searches=s["searches"])
        if stage:
            return found(UNSEEN, f"{why}它只占搜索曝光的 {_pct(stage['impressions'])}，"
                         "而看到的人点击正常，所以是看到它的人太少。",
                         searches=stage[UNSEEN]["searches"])
        return found(VISITS, why)
    if stage and stage[UNBOUGHT]["below"]:
        s = stage[UNBOUGHT]
        return found(UNBOUGHT, f"{why}从搜索点进来的人很少买：按它的点击占比，应有约 "
                     f"{_count(s['expected'])} 单，实际 {_count(s['own'])} 单。",
                     searches=s["searches"])
    return found(CONVERSION, why + ("从搜索点进来的人，购买比例并不比其他商品低。" if stage else ""))


def _stages(rows, rules):
    """Where shoppers who search drop out, or None without a search query report."""
    rows = [r for r in rows if r["all_impressions"]]
    if not rows:
        return None

    def stage(own, of_all, came, came_all):
        """`own` against what the product's share of the step before would give."""
        gaps, total, expected = [], 0, Decimal(0)
        for r in rows:
            fair = _rate(r[came], r[came_all]) * r[of_all]
            total, expected = total + r[of_all], expected + fair
            gaps.append((fair - r[own], r))
        got = sum(r[own] for r in rows)
        below = (got < expected * (100 - rules["share_gap_pct"]) / 100
                 and at_most(got, total, float(expected / total)) < rules["chance"])
        gaps.sort(key=lambda g: (-g[0], g[1]["term"]))
        return {"own": got, "expected": expected, "below": below,
                "searches": [_shares(r) for gap, r in gaps[:MAX_SEARCHES] if gap > 0]}

    # Too few see it: show the searches it already sells on, by how many buy there.
    selling = sorted((r for r in rows if r["orders"]), key=lambda r: (-r["all_orders"], r["term"]))
    return {"impressions": _rate(sum(r["impressions"] for r in rows),
                                 sum(r["all_impressions"] for r in rows)),
            UNSEEN: {"searches": [_shares(r) for r in selling[:MAX_SEARCHES]]},
            UNCLICKED: stage("clicks", "all_clicks", "impressions", "all_impressions"),
            UNBOUGHT: stage("orders", "all_orders", "clicks", "all_clicks")}


def _shares(row):
    return {"term": row["term"], **{
        name: _rate(row[name], row["all_" + name]) if row["all_" + name] else None
        for name in ("impressions", "clicks", "orders")}}


# ---------------------------------------------------------------------------
# 效果追踪
# ---------------------------------------------------------------------------
def outcome(diagnosis, base, now, rules):
    """What a later report shows about the figure a fix was meant to move. Says what
    followed, never that the fix caused it."""
    aim = AIMS[diagnosis]
    if not base:                        # nothing was known before the change
        return {"state": UNCLEAR, "aim": aim, "before": None, "after": None}
    if now is None:
        return {"state": WAITING, "aim": aim, "before": None, "after": None}
    top, under = ("sessions", "days") if aim == "visits" else (
        ("units", "sessions") if aim == "conversion" else ("units", "days"))
    change = moved(now[top], now[under], base[top], base[under], rules)
    return {"state": {"more": BETTER, "less": WORSE}.get(change, UNCLEAR), "aim": aim,
            "before": _rate(base[top], base[under]), "after": _rate(now[top], now[under])}
