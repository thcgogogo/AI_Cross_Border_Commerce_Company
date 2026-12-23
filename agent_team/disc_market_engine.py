"""
disc_market_engine.py — Amazon 市场检查: does a new seller get anywhere with this kind of
product (pure: no database, no network, no model).

    太挤        fewer launches succeed than the floor allows (exact binomial, 5%)
    新品有机会  more succeed than that
    看不出来    the difference can be chance, or the two numbers are missing

Around that answer, from Amazon's own counts for one niche:

    orders      = searches x the share of searches that end in an order
    price       = the middle price, where a product counts as often as it is clicked
    first batch = orders x the click share of a typical new product
"""
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal
from statistics import median

from .acq_amazon_engine import at_most

GO, UNKNOWN, NO = "go", "unknown", "no"
NOT_YET, UNCLEAR = "还没查", "看不出来"
TITLES = {GO: "新品有机会", UNKNOWN: UNCLEAR, NO: "太挤"}


def chances(launched, succeeded, rules):
    """(answer, reason) from the two numbers Amazon shows on screen; None when not filled in."""
    if launched is None:
        return UNKNOWN, "还没填新品数和成功的新品数，看不出新卖家有没有机会。"
    if not launched:
        return UNKNOWN, "最近没有新品上架，看不出新卖家有没有机会。"
    floor, said = rules["floor_pct"], (f"最近上架的 {launched:,} 个新品里" + (
        f"有 {succeeded:,} 个成功" if succeeded else "没有一个成功"))
    if at_most(succeeded, launched, floor / 100) <= rules["chance"]:
        return NO, f"{said}，明显低于 {floor}%，新卖家很难做起来。"
    if 1 - at_most(succeeded - 1, launched, floor / 100) <= rules["chance"]:
        return GO, f"{said}，明显高于 {floor}%，新卖家有机会。"
    return UNKNOWN, f"{said}。和 {floor}% 的差别可能只是碰巧，看不出新卖家有没有机会。"


def middle_price(products):
    """The price half of the clicks are below, or None. A product without a price is left out."""
    priced = sorted((p["price"], p["clicks"]) for p in products if p["price"] and p["clicks"])
    half, seen = sum(c for _p, c in priced) / 2, 0
    for price, clicks in priced:
        seen += clicks
        if seen >= half:
            return price
    return None


def _new(products, as_of, rules):
    since = as_of - timedelta(days=rules["new_days"])
    return [p for p in products if p["launched_on"] and p["launched_on"] > since]


def crowd(products, as_of, rules):
    """Who gets the clicks: the first few products, and those launched in the last year."""
    shares = sorted((p["click_share_pct"] for p in products), reverse=True)
    new = _new(products, as_of, rules)
    return {"count": len(products), "listed_pct": float(sum(shares)),
            "top": min(rules["top"], len(shares)), "top_pct": float(sum(shares[:rules["top"]])),
            "new": len(new), "new_pct": float(sum(p["click_share_pct"] for p in new)),
            "undated": sum(not p["launched_on"] for p in products)}


def orders(terms, rules):
    """The orders of `batch_days`, or None. Only the terms of the file count, so it is a low
    estimate for the niche."""
    counted = [t for t in terms if t["searches"] and t["conversion_pct"] is not None]
    if not counted:
        return None
    searches = sum(t["searches"] for t in counted)
    year = sum(t["searches"] * t["conversion_pct"] for t in counted) / 100
    return {"count": year * rules["batch_days"] / rules["file_days"], "days": rules["batch_days"],
            "searches": searches, "conversion_pct": float(round(100 * year / searches, 2)),
            "terms": len(counted), "left_out": len(terms) - len(counted)}


def batch(products, as_of, sold, first_batch, rules):
    """What a typical new product of the list sells in `batch_days`, and how long the seller's
    first batch would last at that speed; None when the files cannot say."""
    new = _new(products, as_of, rules)
    if sold is None or len(new) < rules["min_new"]:
        return None
    share = median(p["click_share_pct"] for p in new)
    sells = sold["count"] * share / 100
    out = {"share_pct": float(share), "sells": int(sells.to_integral_value(ROUND_HALF_UP)),
           "days": rules["batch_days"], "new": len(new), "suggested": None, "lasts_days": None}
    if sells >= 10:
        step = 100 if sells >= 1000 else 10
        out["suggested"] = int((sells / step).to_integral_value(ROUND_HALF_UP)) * step
    if first_batch and sells:
        out["lasts_days"] = int(Decimal(first_batch) * rules["batch_days"] / sells)
    return out


def judge(products, terms, as_of, launched, succeeded, first_batch, rules):
    """{answer, title, reason, started, price, crowd, orders, batch}. `products` and `terms` are
    the lines of the two files, or empty; `as_of` is the day of the products file."""
    answer, reason = chances(launched, succeeded, rules)
    sold = orders(terms, rules)
    size = batch(products, as_of, sold, first_batch, rules) if products else None
    if (answer != NO and size and size["suggested"]
            and (size["lasts_days"] or 0) > rules["long_batch_days"]):
        months = size["lasts_days"] // 30
        reason += (f"首批 {first_batch:,} 件大约要卖 {'两年以上' if months >= 24 else f'{months} 个月'}，"
                   f"建议先进 {size['suggested']:,} 件左右。")
    started = bool(products or terms or launched is not None)
    return {"answer": answer, "title": TITLES[answer] if started else NOT_YET, "reason": reason,
            "started": started, "price": middle_price(products),
            "crowd": crowd(products, as_of, rules) if products else None,
            "orders": {**sold, "count": int(sold["count"].to_integral_value(ROUND_HALF_UP))}
            if sold else None, "batch": size}
