"""
acq_amazon_engine.py — AI 获客, Amazon: 广告词清理 (design doc: "AI 获客: design of the first
six features"). Pure: no database, no file, no model.

Every search term is judged by what its orders earn after the ad cost. With `kept` earned
per order before ads and `limit` the most to spend on winning one (acq_costs.per_order):

    needed to break even       = cost per click / kept
    needed to keep the profit  = cost per click / limit

A verdict is given only when chance alone would show results like these less than 5% of the
time (exact binomial):

    停投      too few orders even to break even
    降价      too few orders to keep the profit
    加价      clearly more orders than keeping the profit needs
    单独投放  the same, but reached only through automatic or broad ads
    观察      anything else

The highest sensible bid is the expected conversion x `limit`. Expected conversion blends
the term's own results with the product's average, so a few lucky orders do not send the bid
up, and a bid moves at most 25% at once. A term to stop that does sell also gets the bid at
which it would be worth keeping. The reports give the average cost per click, not the bid,
so that is what suggestions start from.

效果追踪 (`follow`, `outcome`) compares the profit after ads per day before a change with the
days after it. Both sides are small counts of orders, so the difference must be larger than
chance usually makes it. It says what followed, never that the change caused it.
"""
import re
from collections import defaultdict
from datetime import timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from math import ceil, exp, lgamma, log, log1p, sqrt
from statistics import NormalDist

STOP, LOWER, RAISE, ISOLATE, WATCH = "stop", "lower", "raise", "isolate", "watch"
VERDICTS = {STOP: "停投", LOWER: "降价", RAISE: "加价", ISOLATE: "单独投放", WATCH: "观察"}
MATCHES = {"exact": "精准", "phrase": "词组", "broad": "广泛", "auto": "自动",
           "product": "商品投放"}
BETTER, WORSE, UNCLEAR, WAITING = "better", "worse", "unclear", "waiting"
RESULTS = {BETTER: "变好", WORSE: "变差", UNCLEAR: "看不出", WAITING: "等数据"}
# Why an ad group's terms get no verdict.
NO_PRODUCT, NO_COSTS, OTHER_CURRENCY, LOSS, NO_ROOM = (
    "no_product", "no_costs", "currency", "loss", "no_room")


# ---------------------------------------------------------------------------
# One term
# ---------------------------------------------------------------------------
def at_most(orders, clicks, chance):
    """How likely `orders` or fewer are, when each click buys with this chance."""
    if orders >= clicks or chance <= 0:
        return 1.0
    if chance >= 1 or orders < 0:
        return 0.0
    # Add up the tail that does not hold the average: its terms only shrink, so a report of
    # 100,000 visits takes no longer than one of 100.
    upper = orders >= clicks * chance
    k, tail = orders + upper, 0.0
    term = exp(lgamma(clicks + 1) - lgamma(k + 1) - lgamma(clicks - k + 1)
               + k * log(chance) + (clicks - k) * log1p(-chance))
    while 0 <= k <= clicks and term > 1e-17:
        tail += term
        term *= ((clicks - k) / (k + 1) * chance / (1 - chance) if upper
                 else k / (clicks - k + 1) * (1 - chance) / chance)
        k += 1 if upper else -1
    return max(0.0, 1 - tail) if upper else min(1.0, tail)


def judge_term(clicks, orders, spend, kept, limit, average, rules, *, whole=False,
               brand=False):
    """{verdict, bid, stake, why, …} of one term from exact Decimals. `average` is the
    product's own conversion, `whole` a currency without decimals. ISOLATE is decided by the
    caller, which knows how the term was reached."""
    cpc = spend / clicks
    needed, target, rate = cpc / kept, cpc / limit, Decimal(orders) / clicks
    weight = rules["average_clicks"]
    worth = (orders + average * weight) / (clicks + weight) * limit
    step, unit = Decimal(rules["max_step_pct"]) / 100, Decimal(1 if whole else "0.01")
    out = {"verdict": WATCH, "cpc": cpc, "profit": orders * kept - spend, "conversion": rate,
           "bid": None, "stake": None}
    sold = min(orders, clicks)              # one click can bring two orders

    def unlikely(probability):
        return probability < rules["chance"]

    losing = unlikely(at_most(sold, clicks, float(needed)))
    if losing and not brand:
        keep = worth.quantize(unit, ROUND_FLOOR) if orders >= rules["min_orders"] else 0
        return {**out, "verdict": STOP, "stake": -out["profit"], "bid": keep or None,
                "why": f"{_sold(clicks, orders)}。至少要 {_pct(needed)} 的点击下单才不亏。"}
    if unlikely(at_most(sold, clicks, float(target))):
        bid = max(worth.quantize(unit, ROUND_FLOOR),
                  (cpc * (1 - step)).quantize(unit, ROUND_CEILING))
        if bid < cpc:
            return {**out, "verdict": LOWER, "bid": bid, "stake": spend - orders * limit,
                    "why": f"{_sold(clicks, orders)}。要留住你想要的利润，需要 {_pct(target)}。"
                           + ("这是你的品牌词，所以只建议降价。" if losing else "")}
        return {**out, "why": "结果偏低，但这个商品平时转化更好，再看看。"}
    if orders >= rules["min_orders"] and unlikely(1 - at_most(sold - 1, clicks, float(target))):
        bid = min(worth, cpc * (1 + step)).quantize(unit, ROUND_FLOOR)
        if bid > cpc:
            return {**out, "verdict": RAISE, "bid": bid, "stake": orders * limit - spend,
                    "why": f"{_sold(clicks, orders)}，只需要 {_pct(target)} 就能留住你想要的利润。"}
        return {**out, "why": "结果不错，出价已经合适。"}
    if unlikely(at_most(0, clicks, float(needed))):
        return {**out, "why": f"{_sold(clicks, orders)}，离目标 {_pct(target)} 不远，先不动。"}
    enough = ceil(log(rules["chance"]) / log1p(-float(needed)))
    return {**out, "why": f"数据不足：才 {clicks} 次点击，大约要 {enough} 次才能判断。"}


def _pct(value):
    return f"{(value * 100).quantize(Decimal('0.1'), ROUND_HALF_UP)}%"


def _sold(clicks, orders):
    return (f"{clicks} 次点击带来 {orders} 单，转化率 {_pct(Decimal(orders) / clicks)}" if orders
            else f"{clicks} 次点击，没有订单")


# ---------------------------------------------------------------------------
# The whole account
# ---------------------------------------------------------------------------
def term_key(row):
    """Where a search term sits in the account: a negative keyword goes to one ad group."""
    return tuple(row[f] or "" for f in ("country", "currency", "campaign", "ad_group", "term"))


def is_brand(term, words):
    """Whether a search names the seller's own brand, as a word of its own."""
    return any(re.search(rf"(?<![a-z0-9]){re.escape(w)}(?![a-z0-9])", term)
               if w.isascii() else w in term for w in words)


def judge(ads, adverts, costs, pack, *, brand_words=(), done=None):
    """Judge every search term.

    ads      rows of the search term report: country, currency, campaign, ad_group, term,
             targeting, match_type, product_id, day, as_of, clicks, orders, spend
    adverts  rows of the advertised product report: country, campaign, ad_group,
             product_id, sku, clicks, date_to, as_of
    costs    cost sheet rows: id, product_id, sku, name, currency, and `order`, what
             acq_costs.per_order says about it
    done     {term_key: day}: the seller changed this term on that day, so only later
             clicks count

    Returns {terms, blocked, quiet, markets}."""
    rules, done = pack["rules"], done or {}
    code, words = re.compile(pack["code_pattern"]), [w.lower() for w in brand_words if w]
    markets = _markets(ads, rules)
    products = _advertised(ads, adverts, rules["quiet_days"])
    groups, totals, seen, exact = {}, defaultdict(lambda: [0, 0, Decimal(0)]), {}, {}
    terms, everywhere = {}, defaultdict(lambda: [0, 0, Decimal(0)])
    for row in ads:
        key, market = term_key(row), markets[row["country"], row["currency"]]
        group = key[:4]
        if group not in groups:
            groups[group] = _rule(group, products.get(group), costs)
        if row["clicks"]:
            seen[key] = max(seen.get(key, row["day"]), row["day"])
        if _aimed_at(row):
            exact.setdefault((row["country"], row["currency"], row["term"]), {})[group] = True
        if market["from"] is None or not market["from"] <= row["day"] <= market["to"] \
                or not _final(row, rules):
            continue
        figures = (row["clicks"] or 0, row["orders"] or 0, row["spend"] or 0)
        if groups[group]["product"]:
            _add(totals[group[:2] + (groups[group]["product"]["id"],)], figures)
        _add(everywhere[key[0], key[1], key[4]], figures)
        if row["term"] != "*" and row["day"] > done.get(key, row["day"] - timedelta(days=1)):
            entry = terms.setdefault(key, {"figures": [0, 0, Decimal(0)], "matches": {}})
            _add(entry["figures"], figures)
            entry["matches"].setdefault(row["match_type"] or "", 0)
            entry["matches"][row["match_type"] or ""] += row["clicks"] or 0

    out, blocked, quiet = [], {}, 0
    for key, entry in terms.items():
        clicks, orders, spend = entry["figures"]
        market = markets[key[:2]]
        if not clicks or not spend:
            continue
        if seen[key] < market["last"] - timedelta(days=rules["quiet_days"]):
            quiet += 1
            continue
        rule = groups[key[:4]]
        if rule["reason"]:
            hold = blocked.setdefault((rule["reason"], key[1], rule["products"]), {
                "reason": rule["reason"], "currency": key[1], "products": rule["products"],
                "names": rule["names"], "terms": 0, "spend": Decimal(0)})
            hold["terms"] += 1
            hold["spend"] += spend
            continue
        product = rule["product"]
        total = totals[key[:2] + (product["id"],)]
        _state, kept, limit = product["order"]
        brand = is_brand(key[4], words)
        found = judge_term(clicks, orders, spend, kept, limit,
                           Decimal(total[1]) / total[0], rules, brand=brand,
                           whole=key[1] in rules["whole_currencies"])
        matches = sorted(entry["matches"], key=lambda m: -entry["matches"][m])
        if found["verdict"] == RAISE:
            _place(found, key, matches, exact)
        out.append({**dict(zip(("country", "currency", "campaign", "ad_group", "term"), key)),
                    **found, "key": key, "clicks": clicks, "orders": orders, "spend": spend,
                    "code": bool(code.fullmatch(key[4])), "brand": brand,
                    "match": "、".join(MATCHES.get(m, m) for m in matches if m),
                    "how": _how(found, matches, bool(code.fullmatch(key[4]))),
                    "days": sum(market["from"] <= d <= market["to"] and (
                        key not in done or d > done[key]) for d in market["days"]),
                    "everywhere": everywhere[key[0], key[1], key[4]],
                    "product": product, "products": len(rule["products"]),
                    "average": {"clicks": total[0], "orders": total[1], "spend": total[2]}})
    out.sort(key=lambda t: (list(VERDICTS).index(t["verdict"]), -(t["stake"] or 0),
                            -t["spend"], t["key"]))
    return {"terms": out, "quiet": quiet, "markets": markets,
            "blocked": sorted(blocked.values(), key=lambda b: -b["spend"])}


def sold_on(ads, adverts, product_id, currency, rules):
    """{search term: orders} of one product's ads over the last `judge_days`. An ad group
    that sells other products too cannot say which one was bought, so it is left out."""
    ads, out = [r for r in ads if r["currency"] == currency], {}
    products = _advertised(ads, adverts, rules["quiet_days"])
    since = max((r["day"] for r in ads), default=None)
    for row in ads:
        if row["term"] == "*" or not row["orders"] \
                or row["day"] <= since - timedelta(days=rules["judge_days"]):
            continue
        if _sells(row, products) == {product_id}:
            out[row["term"]] = out.get(row["term"], 0) + row["orders"]
    return out


def _sells(row, products):
    """The products a row of the search term report can be about."""
    return ({row["product_id"]} if row["product_id"]
            else {asin for asin, _sku in products.get(term_key(row)[:4], ())})


def by_day(ads, adverts, product_ids, currency, rules):
    """{product: (days, shared)} of the ads that sell one product only: `days` as
    disc_test_engine.judge wants them, `shared` the clicks of ad groups that sell other
    products too. A day is complete once a file with it reaches a week past it (`read_to`)."""
    ads = [r for r in ads if r["currency"] == currency]
    products = _advertised(ads, adverts, rules["quiet_days"])
    found = {p: ({}, 0) for p in product_ids}
    for row in ads:
        sells = _sells(row, products)
        for p in sells & found.keys():
            days, shared = found[p]
            if len(sells) > 1:
                found[p] = days, shared + (row["clicks"] or 0)
                continue
            d = days.setdefault(row["day"], {"day": row["day"], "clicks": 0, "orders": 0,
                                             "spend": Decimal(0), "complete": False})
            for f in ("clicks", "orders", "spend"):
                d[f] += row[f] or 0
            d["complete"] |= row["read_to"] >= row["day"] + timedelta(days=rules["credit_days"])
    return {p: ([days[d] for d in sorted(days)], shared) for p, (days, shared) in found.items()}


def _aimed_at(row):
    """Whether the ad targets exactly this term: an exact keyword, or this very product."""
    target = (row["targeting"] or "").lower()
    return row["match_type"] == "exact" or (
        row["match_type"] == "product" and row["term"] in target and "expanded" not in target)


def _final(row, rules):
    """Whether Amazon has stopped crediting orders to this row's day."""
    return row["day"] <= row["as_of"] - timedelta(days=rules["credit_days"])


def _add(total, figures):
    for i, value in enumerate(figures):
        total[i] += value


def _markets(ads, rules):
    """{(country, currency): {first, last, from, to, days}}: the days that count. A day
    counts once its file reaches a week past it; `from` and `to` are None when none does yet.
    `days` are the ones a report really has."""
    out = {}
    for row in ads:
        m = out.setdefault((row["country"], row["currency"]),
                           {"first": row["day"], "last": row["day"], "from": None, "to": None,
                            "days": set()})
        m["first"], m["last"] = min(m["first"], row["day"]), max(m["last"], row["day"])
        if _final(row, rules):
            m["to"] = max(m["to"] or row["day"], row["day"])
            m["days"].add(row["day"])
    for m in out.values():
        if m["to"]:
            m["from"] = max(m["first"], m["to"] - timedelta(days=rules["judge_days"] - 1))
    return out


def _advertised(ads, adverts, recent_days):
    """{(country, currency, campaign, ad_group): {(ASIN, SKU)}} — what each ad group sells
    now: the last days of the newest report that has it, so a product the seller took out
    stops counting. Products that got clicks, or all of them when none did."""
    newest = {}
    for row in adverts:
        place = (row["campaign"], row["ad_group"], row["country"])
        newest[place] = max(newest.get(place, (row["as_of"], row["date_to"])),
                            (row["as_of"], row["date_to"]))
    found = defaultdict(lambda: defaultdict(dict))
    for row in adverts:
        as_of, last = newest[row["campaign"], row["ad_group"], row["country"]]
        if row["as_of"] == as_of and row["date_to"] > last - timedelta(days=recent_days):
            of = found[row["campaign"], row["ad_group"]][row["country"]]
            item = (row["product_id"], row["sku"])
            of[item] = of.get(item, 0) + (row["clicks"] or 0)
    out = {}
    for row in ads:
        group = term_key(row)[:4]
        if row["product_id"]:                      # the report names the product itself
            out.setdefault(group, set()).add((row["product_id"], ""))
        elif group not in out:
            by_country = found.get(group[2:], {})
            # One of the two reports may leave the country out.
            items = by_country.get(group[0]) or by_country.get("") or (
                next(iter(by_country.values())) if not group[0] and len(by_country) == 1 else {})
            if items:
                out[group] = {i for i, clicks in items.items() if clicks} or set(items)
    return out


def _rule(group, items, costs):
    """Which product decides for an ad group: the one that can spend least per order. An ad
    group with a product we cannot price, or that cannot pay for ads, gets a reason instead."""
    rule = {"reason": NO_PRODUCT, "product": None, "products": (), "names": ()}
    if not items:
        return rule
    rows, bad = [], defaultdict(dict)
    for asin, sku in sorted(items):
        same = [c for c in costs if c["product_id"] == asin]
        mine = [c for c in same if c["currency"] == group[1]]
        mine = ([c for c in mine if sku and c["sku"] == sku]
                or [c for c in mine if not c["sku"]] or mine)
        if not mine:
            bad[OTHER_CURRENCY if same else NO_COSTS][asin] = same[0]["name"] if same else ""
        for c in mine:
            state = c["order"][0]
            if state == "missing":
                bad[NO_COSTS][asin] = c["name"]
            elif state != "ok":
                bad[LOSS if state == "loss" else NO_ROOM][asin] = c["name"]
            else:
                rows.append(c)
    for reason in (NO_COSTS, OTHER_CURRENCY, LOSS, NO_ROOM):
        if bad[reason]:
            return {**rule, "reason": reason, "products": tuple(bad[reason]),
                    "names": tuple(bad[reason].values())}
    return {"reason": None, "product": min(rows, key=lambda c: (c["order"][2], c["id"])),
            "products": tuple(sorted({asin for asin, _sku in items})), "names": ()}


def _place(found, key, matches, exact):
    """A term that earns well deserves its own exact keyword, unless it has one."""
    if "exact" in matches or not set(matches) <= {"auto", "broad", "phrase", "product"}:
        return
    elsewhere = [g for g in exact.get((key[0], key[1], key[4]), {})]
    if key[:4] in elsewhere:
        return
    if elsewhere:
        found.update(verdict=WATCH, bid=None, stake=None,
                     why=f"结果不错，而且已经在「{elsewhere[0][2]}」里精准投放，在那里调整出价。")
    else:
        found["verdict"] = ISOLATE


def _how(found, matches, code):
    """What to change in Amazon's ad console. The page adds the bid, if there is one."""
    verdict, direct = found["verdict"], matches[:1] == ["exact"]
    if verdict == STOP:
        how = ("暂停这个关键词" if direct else
               "在这个广告组添加否定商品" if code else "在这个广告组添加「否定精准」关键词")
        return how + ("；想保留它，出价要降到" if found["bid"] else "")
    if verdict == LOWER:
        return "把这个关键词的出价降到" if direct else "把带来它的投放出价降到"
    if verdict == RAISE:
        return "把这个关键词的出价提到" if direct else "把带来它的投放出价提到"
    if verdict == ISOLATE:
        return "单独做商品投放，出价" if code else "新建一个精准关键词，出价"
    return ""


# ---------------------------------------------------------------------------
# 效果追踪
# ---------------------------------------------------------------------------
def follow(ads, markets, changes, rules):
    """What each change was followed by, on days that count: {id: {days, clicks, orders,
    spend}}. `changes` are {id, key, day, everywhere}; `everywhere` counts the search in the
    whole account, because a new keyword brings its orders to another place. A change is
    followed until the next one on the same term, and left out when that came too soon."""
    out, watching = {}, defaultdict(list)
    for c in changes:
        again = [n["day"] for n in changes if n["key"] == c["key"] and n["day"] > c["day"]]
        last = min([c["day"] + timedelta(days=rules["judge_days"]), *again])
        if again and (last - c["day"]).days < rules["follow_days"]:
            continue
        days = markets[c["key"][:2]]["days"] if c["key"][:2] in markets else ()
        out[c["id"]] = {"days": sum(c["day"] < d <= last for d in days),
                        "figures": [0, 0, Decimal(0)]}
        place = (c["key"][0], c["key"][1], c["key"][4]) if c["everywhere"] else c["key"]
        watching[place].append((c["day"], last, out[c["id"]]["figures"]))
    for row in ads if changes else ():
        key = term_key(row)
        for place in (key, (key[0], key[1], key[4])):
            for day, last, figures in watching.get(place, ()):
                if day < row["day"] <= last and _final(row, rules):
                    _add(figures, (row["clicks"] or 0, row["orders"] or 0, row["spend"] or 0))
    return {k: {"days": v["days"], **dict(zip(("clicks", "orders", "spend"), v["figures"]))}
            for k, v in out.items()}


def outcome(verdict, base, after, rules):
    """{state, before, after, clicks}: profit after ads per week on both sides, at what an
    order earned when the change was made. `base` is what was saved then."""
    if after["days"] < rules["follow_days"]:
        return {"state": WAITING, "before": None, "after": None, "clicks": after["clicks"]}
    kept, spend = Decimal(str(base["kept"])), Decimal(str(base["spend"]))
    before = (base["orders"] * kept - spend) / base["days"]
    now = (after["orders"] * kept - after["spend"]) / after["days"]
    # One more order on each side, so that "none so far" is not read as "never".
    noise = float(kept) * sqrt((after["orders"] + 1) / after["days"] ** 2
                               + (base["orders"] + 1) / base["days"] ** 2)
    gap = float(now - before) / noise / NormalDist().inv_cdf(1 - rules["chance"])
    state = BETTER if gap > 1 else WORSE if gap < -1 else UNCLEAR
    if verdict == STOP and before < 0 and Decimal(after["clicks"]) / after["days"] <= \
            Decimal(base["clicks"]) / base["days"] * rules["stopped_pct"] / 100:
        state = BETTER               # it lost money and has stopped: nothing left to chance
    return {"state": state, "before": before * 7, "after": now * 7, "clicks": after["clicks"]}
