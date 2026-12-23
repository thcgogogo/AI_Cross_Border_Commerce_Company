"""
disc_ideas_engine.py — 找点子: the rules (pure: no database, no model).

A list holds rising searches. A model proposes what each word is; `check_kinds` keeps only
what is true of the list. Then 需求走势 (disc_trends_engine) labels the products, and `group`
says which ones are worth a look:

    值得查      上升, and not past its season when the stock arrives
    突然爆发    shown apart: it may only be a fad
    先不看      everything else that has been judged
    还没查走势  no Google Trends file yet

值得查 is a reason to look, never to buy: of 50 words, one to three may be rising by luck.
"""
import re

from .disc_trends_engine import BURST, RISING

PRODUCT, BRAND, OTHER = "product", "brand", "other"
KINDS = {PRODUCT: "商品", BRAND: "品牌或 IP", OTHER: "不是商品"}
WORTH, FAD, REST, WAITING = "worth", "burst", "rest", "waiting"
GROUPS = {WORTH: "值得查", FAD: "突然爆发", REST: "先不看", WAITING: "还没查走势"}


def growth(text, breakout, breakout_pct):
    """Growth in whole percent of "+4,900%", "1.450 %" or "Breakout"; None when it is none."""
    text = " ".join(text.split())
    if text.lower() in {b.lower() for b in breakout}:
        return breakout_pct
    found = re.fullmatch(r"([+＋\-−]?)\s?(\d{1,3}(?:[.,]\d{3})+|\d+)\s?[%％]", text)
    if not found:
        return None
    return int(re.sub(r"\D", "", found[2])) * (-1 if found[1] in "-−" and found[1] else 1)


def _has(name, word):
    """Whether `name` stands in `word` as whole words."""
    return bool(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", word))


def check_kinds(proposed, words):
    """What a model said, held to the list: ({word: kind}, how many words it made up).
    `proposed` is [{word, kind, name}]. A brand it names in one word counts in all of them, so
    "stanley tumbler" is not a product when "stanley cup" is a brand."""
    listed, kinds, names, made_up = set(words), {}, set(), 0
    for row in proposed:
        word, name = row["word"].lower(), row["name"].lower()
        if word not in listed:
            made_up += 1
        elif row["kind"] in KINDS and word not in kinds:
            kinds[word] = row["kind"]
            if row["kind"] == BRAND and name and _has(name, word):
                names.add(name)
    for word, kind in kinds.items():
        if kind == PRODUCT and any(_has(name, word) for name in names):
            kinds[word] = BRAND
    return kinds, made_up


def by_strength(words):
    """The words that grew most first; those without a figure last, in the list's own order."""
    return sorted(words, key=lambda w: -1 if w["growth"] is None else w["growth"], reverse=True)


def group(trend):
    if trend is None:
        return WAITING
    if trend["label"] == BURST:
        return FAD
    return WORTH if trend["label"] == RISING and trend["answer"] != "no" else REST


def order(trend):
    """Sorts 值得查: the low end of the forecast first, so a safe grower stands above a wild
    one. A word without a forecast comes after those that have one."""
    f = trend["forecast"]
    return (f is None, -(f["low_pct"] if f else trend["year_pct"] or 0))
