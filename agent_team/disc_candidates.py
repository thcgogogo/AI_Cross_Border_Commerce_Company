"""
disc_candidates.py — 发现新品: 候选清单, 利润和本金 and the answer for each idea.

A candidate is a product the seller might sell. Before any money goes into it, this module
says whether it can make money and the most that can be lost by trying it. It uses the maths
of 产品成本表 (acq_costs), judged at a careful price:

    price used   = the lower of the seller's price and the middle price of similar products
                   (Amazon's own figure once its niche file is there)
    clicks       = the most to spend per order / what one ad click may cost
    most to lose = units x (goods + freight) + one-off costs       (as if nothing sells)

    赚不到       nothing is left after costs and the profit to keep, or too few clicks
    还不知道     a figure this needs is not filled in; the page names it
    可以继续查   it can make money at this price

能不能卖 (disc_rules), 需求走势 (disc_trends), Amazon 市场检查 (disc_market) and 试卖 (disc_test) are
the other checks. `verdict` joins them: the first check an idea fails is its answer, a check that
lacks something says 还不知道, and there is no total score. 交接 copies a product that is on sale
into 产品成本表 (`hand_over`).

Only what the seller typed is stored. The answer is worked out again on every request, and no
model is called. Rules are in acquisition_packs/discover.yaml.
"""
import json
import re
from datetime import date, datetime
from decimal import ROUND_CEILING, Decimal
from statistics import median_low

from . import acq_costs, disc_market, disc_rules, disc_test, disc_trends, operator_items
from .acq_costs import PackError, ProductError, as_text
from .db import session_scope
from .models import DISC_CANDIDATE, DISC_SOURCE_OWN, DiscCandidate

LABELS = {
    "price": "你的售价", "product_cost": "商品成本", "freight_cost": "头程运费和关税",
    "delivery_cost": "仓储和配送费", "fee_pct": "平台费率", "keep_profit": "每单想留的利润",
    "refund_pct": "退款率", "click_cost": "每次点击的广告费", "first_batch": "首批数量",
    "one_off_cost": "一次性费用", "lead_weeks": "多少周后能开卖",
}
NUMBER_FIELDS = ("price", "product_cost", "freight_cost", "delivery_cost", "fee_pct",
                 "keep_profit", "refund_pct", "click_cost", "one_off_cost")
WHOLE_FIELDS = ("first_batch", "lead_weeks")
POSITIVE = ("price", "click_cost") + WHOLE_FIELDS
# Without these there is no limit per order, and without the last there are no clicks.
NEEDED = ("price", "product_cost", "freight_cost", "delivery_cost", "fee_pct", "keep_profit")
STAKE_NEEDED = ("product_cost", "freight_cost", "first_batch", "one_off_cost")

RESTOCK, TESTING = "restock", "testing"
TRY, PAPERS, GO, UNKNOWN, NO = "try", "papers", "go", "unknown", "no"
ANSWERS = {RESTOCK: "补货", TESTING: "试卖中", TRY: "可以试卖", PAPERS: "先办证",
           GO: "可以继续查", UNKNOWN: "还不知道", NO: "赚不到"}   # in the order shown
OWN, SIMILAR, MARKET = "own", "similar", "market"
BASIS = {OWN: "你的售价", SIMILAR: "同类中间价", MARKET: "市场中间价"}
_MAX_WHOLE = 1_000_000


def pack():
    name = "discover"
    out = acq_costs.need(acq_costs.load_yaml(name), name, (
        "platform", "country", "currency", "max_words", "word_chars", "similar_prices",
        "max_lead_weeks", "rules", "fees_url"))
    acq_costs.need(out["rules"], name, ("min_clicks",))
    return out


def validate_pack():
    """Called at boot, so a broken file stops the start instead of a seller's page."""
    rules, sheet = pack(), acq_costs.sheet_pack()
    if rules["platform"] not in acq_costs.PLATFORMS:
        raise PackError(f"discover.yaml: unknown platform '{rules['platform']}'")
    if rules["currency"] not in sheet["currencies"]:
        raise PackError(f"discover.yaml: unknown currency '{rules['currency']}'")
    if rules["similar_prices"] % 2 == 0:
        raise PackError("discover.yaml: similar_prices must be odd")


# ---------------------------------------------------------------------------
# Reading what the seller typed
# ---------------------------------------------------------------------------
def figure(field, value, problems):
    """One amount, percentage or whole number, or None when it is blank."""
    label, before = LABELS[field], len(problems)
    number = acq_costs._number(field, value, problems, label)
    if number is None or len(problems) > before:
        return None
    if field in WHOLE_FIELDS:
        exact = acq_costs.plain_number(as_text(value))
        if exact != exact.to_integral_value():
            problems.append(f"{label}要填整数")
            return None
        number = int(exact)
        if number > _MAX_WHOLE:
            problems.append(f"{label}太大了，请检查")
            return None
    if field in POSITIVE and number <= 0:
        problems.append(f"{label}要大于 0")
        return None
    return number


def _words(value, rules, problems):
    """Search words, one per line or separated by commas, without repeats."""
    words = [re.sub(r"\s+", " ", w).strip().lower()
             for w in re.split(r"[\n,，;；、]", as_text(value))]
    words = list(dict.fromkeys(w for w in words if w))
    if len(words) > rules["max_words"]:
        problems.append(f"搜索词最多 {rules['max_words']} 个")
    for word in words:
        if len(word) > rules["word_chars"]:
            problems.append(f"搜索词太长了：{word[:40]}")
        elif re.search(r"[\u3400-\u9fff]", word):
            problems.append(f"搜索词要写美国买家会搜的英文：{word}")
    return words


def _similar(value, rules, problems):
    """The prices of similar products: all of them, or none."""
    cells = [c for c in (value if isinstance(value, list) else [value]) if as_text(c)]
    before = len(problems)
    prices = [acq_costs._number("price", c, problems, "同类商品的价格") for c in cells]
    if len(problems) > before:
        return []
    if prices and (len(prices) != rules["similar_prices"] or not all(prices)):
        problems.append(f"同类商品的价格要填满 {rules['similar_prices']} 个，或者都不填")
        return []
    return prices


def clean(data, rules):
    """The seller's input as column values. Raises ProductError listing everything wrong."""
    problems = []
    name = as_text(data.get("name"))
    if not name:
        problems.append("请填写商品名称")
    elif len(name) > 255:
        problems.append("商品名称太长了，最多 255 个字符")
    branded = {"yes": True, "no": False}.get(as_text(data.get("branded")))
    if branded is None:
        problems.append("请选择用不用自己的品牌卖")
    out = {"name": name, "branded": branded,
           "words": _words(data.get("words"), rules, problems),
           "similar_prices": _similar(data.get("similar_prices"), rules, problems)}
    for field in NUMBER_FIELDS + WHOLE_FIELDS:
        out[field] = figure(field, data.get(field), problems)
    if out["lead_weeks"] and out["lead_weeks"] > rules["max_lead_weeks"]:
        problems.append(f"多少周后能开卖不能超过 {rules['max_lead_weeks']} 周")
    if problems:
        raise ProductError(problems)
    return out


# ---------------------------------------------------------------------------
# 利润和本金 (pure)
# ---------------------------------------------------------------------------
def _whole_up(value):
    return int(value.to_integral_value(ROUND_CEILING))


def _at(c, price, basis):
    """What one order leaves at this price, exact."""
    state, kept, spend = acq_costs.per_order({
        "price": price, "product_cost": c["product_cost"],
        "shipping_cost": c["freight_cost"] + c["delivery_cost"], "fee_pct": c["fee_pct"],
        "keep_profit": c["keep_profit"], "refund_pct": c["refund_pct"]})
    clicks = (spend / c["click_cost"]
              if state == acq_costs.STATE_OK and c["click_cost"] else None)
    return {"basis": basis, "price": price, "state": state, "kept": kept, "spend": spend,
            "clicks": clicks}


def _stake(c):
    """The most that can be lost: everything paid before the first sale."""
    missing = [LABELS[f] for f in STAKE_NEEDED if c[f] is None]
    if missing:
        return {"missing": missing}
    unit = c["product_cost"] + c["freight_cost"]
    goods = unit * c["first_batch"]
    return {"missing": [], "unit": float(unit), "goods": float(goods),
            "total": float(goods + c["one_off_cost"])}


def _recover(c, at):
    """How many orders pay back the one-off costs: with the whole limit spent on ads, and
    without any ads."""
    if at["state"] != acq_costs.STATE_OK or not c["one_off_cost"]:
        return None
    keep = c["keep_profit"]
    orders = _whole_up(c["one_off_cost"] / keep) if keep else None
    return {"orders": orders, "without_ads": _whole_up(c["one_off_cost"] / at["kept"]),
            "beyond_batch": bool(c["first_batch"] and (orders is None
                                                       or orders > c["first_batch"]))}


def check(c, min_clicks, money):
    """The answer for one candidate with its reason, and the figures behind it. `c` maps
    field -> Decimal, int, list or None; `money` writes an amount inside a sentence."""
    out = {"stake": _stake(c), "prices": [], "used": None, "recover": None,
           "needed_pct": None}
    missing = [LABELS[f] for f in NEEDED if c[f] is None]
    if missing:
        if c["click_cost"] is None:
            missing.append(LABELS["click_cost"])
        return {**out, **_answer(UNKNOWN, f"还没填：{'、'.join(missing)}。")}

    found = [_at(c, c["price"], OWN)]
    if c.get("market_price"):                            # it replaces the prices typed by hand
        found.append(_at(c, c["market_price"], MARKET))
    elif c["similar_prices"]:
        found.append(_at(c, median_low(c["similar_prices"]), SIMILAR))
    used = min(found, key=lambda x: x["price"])          # the seller's own price on a tie
    clicks, spend = used["clicks"], used["spend"]
    out.update(
        used=used["basis"], recover=_recover(c, used),
        needed_pct=acq_costs._up(100 / clicks, "0.1") if clicks else None,
        prices=[{"basis": x["basis"], "label": BASIS[x["basis"]], "price": float(x["price"]),
                 "other_costs": acq_costs._money(acq_costs.other_costs(
                     {**c, "shipping_cost": c["freight_cost"] + c["delivery_cost"]}, x["price"])),
                 "kept": acq_costs._money(x["kept"]),
                 "spend": (acq_costs._down(x["spend"], "0.01")
                           if x["state"] == acq_costs.STATE_OK else None),
                 "clicks": acq_costs._down(x["clicks"]) if x["clicks"] is not None else None}
                for x in found])

    start = f"按{BASIS[used['basis']]} {money(used['price'])} 算，"
    if used["state"] == acq_costs.STATE_LOSS:
        why = (f"不花广告费，每单也亏 {money(-used['kept'])}。" if used["kept"] < 0
               else "不花广告费，每单也不赚钱。")
        return {**out, **_answer(NO, start + why)}
    if used["state"] == acq_costs.STATE_NO_ROOM:
        return {**out, **_answer(NO, start + f"每单只剩 {money(used['kept'])}，"
                                             f"不够你想留的 {money(c['keep_profit'])}。")}
    most = f"{start}每单最多花 {money(Decimal(str(acq_costs._down(spend, '0.01'))))}"
    if clicks is None:
        return {**out, **_answer(UNKNOWN, f"{most}。还没填：{LABELS['click_cost']}。")}
    count = f"{acq_costs._down(clicks):,.1f}".removesuffix(".0")
    if clicks < min_clicks:
        return {**out, **_answer(NO, f"{most}，只够 {count} 次点击，少于 {min_clicks} 次。")}
    return {**out, **_answer(GO, f"{most}，够 {count} 次点击。")}


def _answer(key, reason):
    return {"answer": key, "label": ANSWERS[key], "reason": reason}


def verdict(profit, demand, allowed=None, market=None, test=None):
    """The answer for one idea: {answer, label, reasons}. The first check it fails decides;
    `reasons` holds what every check says when none fails. Papers cost money, so 先办证 is only
    said of an idea that can make money and is still searched for. Amazon 市场检查 needs a seller
    account, so an idea can go on without it. What a running test says is always shown: it can
    ask to stop the ads."""
    test = test if test and test["started"] else None
    sold = [test["reason"]] if test else []
    for found, label in ((profit, ANSWERS[NO]),
                         *([(allowed, allowed["title"])] if allowed else []),
                         (demand, demand["title"]),
                         *([(market, market["title"])] if market else [])):
        if found["answer"] == NO:
            return {"answer": NO, "label": label, "reasons": [found["reason"], *sold]}
    if test and test["answer"] == NO:
        return {"answer": NO, "label": test["title"], "reasons": sold}
    reasons = [*sold, profit["reason"], demand["reason"]]
    reasons += [found["reason"] for found in (allowed, market) if found and found["started"]]
    if test:
        if test["answer"] == GO and allowed and not allowed["started"]:
            reasons.append("补货之前，先回答「能不能卖」里的问题。")
        return {"answer": RESTOCK if test["answer"] == GO else TESTING, "label": test["title"],
                "reasons": reasons}
    if not profit["answer"] == demand["answer"] == GO:
        answer = UNKNOWN
    else:
        answer = {GO: TRY, PAPERS: PAPERS}.get(allowed["answer"] if allowed else None, GO)
    return {"answer": answer, "label": ANSWERS[answer], "reasons": reasons}


# ---------------------------------------------------------------------------
# The list
# ---------------------------------------------------------------------------
def _row(d):
    out = {f: getattr(d, f) for f in ("id", "name", "branded", "currency", "costs_at")
           + NUMBER_FIELDS + WHOLE_FIELDS}
    out["words"] = (d.words or "").split("\n") if d.words else []
    out["similar_prices"] = [Decimal(p) for p in json.loads(d.similar_prices or "[]")]
    out["rules"] = json.loads(d.rules_json or "{}")
    out["market"] = json.loads(d.market_json or "{}")
    out["test"], out["product_id"] = json.loads(d.test_json or "{}"), d.product_id
    return out


def _earns(row):
    """(names of missing figures, earned per order before ads, the most to spend on one) at
    the seller's own price: that is what buyers of a listed product pay."""
    missing = [LABELS[f] for f in (*NEEDED, "click_cost") if row[f] is None]
    if missing:
        return missing, None, None
    own = _at(row, row["price"], OWN)
    return missing, own["kept"], own["spend"]


def _sales(session, company_id, rows, currency):
    """The ads of every idea that is on test sale."""
    return disc_test.load(session, company_id, {
        r["product_id"]: date.fromisoformat(r["test"]["start"]) for r in rows if r["test"]},
        currency)


def _public(row, rules, sheet, trends, lines, sales):
    """One idea with every answer. `lines` are its Amazon files, `sales` from `_sales`."""
    market = disc_market.view(row["market"], lines, row["first_batch"])
    money = lambda value: acq_costs.money_text(value, row["currency"], sheet)
    age = max((datetime.utcnow() - row["costs_at"]).days, 0)
    out = {k: float(v) if isinstance(v, Decimal) else v for k, v in row.items()}
    out.update(similar_prices=[float(p) for p in row["similar_prices"]],
               costs_at=operator_items._business_date(row["costs_at"]).isoformat(),
               costs_age_days=age,
               costs_stale=age > sheet["stale_days"],
               check=check({**row, "market_price": market["price"]},
                           rules["rules"]["min_clicks"], money),
               demand=disc_trends.demand(trends, row["words"], row["lead_weeks"]),
               rules=disc_rules.view(row["rules"], row["branded"], row["words"]),
               market={**market, "price": market["price"] and float(market["price"])},
               test=disc_test.view(row["test"], row["product_id"], *_earns(row),
                                   row["click_cost"], sales, money))
    out["verdict"] = verdict(out["check"], out["demand"], out["rules"], out["market"],
                             out["test"])
    return out


def _now(session, d):
    """One idea as the page shows it, from inside the transaction that changed it."""
    row = _row(d)
    return _public(row, pack(), acq_costs.sheet_pack(),
                   disc_trends.load(session, d.company_id, row["words"]),
                   disc_market.load(session, d.company_id, d.id).get(d.id, {}),
                   _sales(session, d.company_id, [row], d.currency))


def _listed(session, company_id):
    """The 候选清单: every row but the words rejected in 找点子."""
    return session.query(DiscCandidate).filter_by(company_id=company_id, state=DISC_CANDIDATE)


def _find(session, company_id, candidate_id):
    return _listed(session, company_id).filter_by(id=candidate_id).one_or_none()


def payload(company_id):
    """The 候选清单 with every answer: what can go on first, then what is missing a figure."""
    rules, sheet = pack(), acq_costs.sheet_pack()
    with session_scope() as session:
        rows = [_row(d) for d in _listed(session, company_id).order_by(
            DiscCandidate.created_at.desc(), DiscCandidate.id.desc())]
        trends = disc_trends.load(session, company_id)
        track = disc_trends.track_record(session, company_id, trends)
        market = disc_market.load(session, company_id)
        sales = _sales(session, company_id, rows, rules["currency"])
    found = [_public(r, rules, sheet, trends, market.get(r["id"], {}), sales) for r in rows]
    order = list(ANSWERS)
    found.sort(key=lambda c: (order.index(c["verdict"]["answer"]),
                              order.index(c["check"]["answer"])))
    return {"currency": rules["currency"], "fees_url": rules["fees_url"],
            "min_clicks": rules["rules"]["min_clicks"], "max_words": rules["max_words"],
            "similar_count": rules["similar_prices"], "candidates": found,
            "forecasts": track}


def listed_words(session, company_id):
    """Every search word of the 候选清单."""
    return {w for (words,) in _listed(session, company_id).with_entities(DiscCandidate.words)
            for w in (words or "").split("\n") if w}


def save(company_id, data, candidate_id=None, source=DISC_SOURCE_OWN):
    """Add a candidate, or change one of this company's. Saving also confirms its costs are
    current. Returns it, or None when it is not this company's."""
    rules, now = pack(), datetime.utcnow()
    values = clean(data, rules)
    values["words"] = "\n".join(values["words"]) or None
    values["similar_prices"] = (json.dumps([str(p) for p in values["similar_prices"]])
                                if values["similar_prices"] else None)
    with session_scope() as session:
        if candidate_id is None:
            d = DiscCandidate(company_id=company_id, platform=rules["platform"],
                              country=rules["country"], currency=rules["currency"], source=source,
                              created_at=now)
            session.add(d)
        else:
            d = _find(session, company_id, candidate_id)
            if d is None:
                return None
        for field, value in values.items():
            setattr(d, field, value)
        d.costs_at = d.updated_at = now
        session.flush()
        row = _row(d)
        disc_trends.remember(session, company_id, row["words"], row["lead_weeks"])
        return _now(session, d)


def import_trends(company_id, candidate_id, files):
    """Save Google Trends files, given as [(name, bytes)], for one candidate. Returns the words
    they held, or None when the candidate is not this company's."""
    with session_scope() as session:
        d = _find(session, company_id, candidate_id)
        if d is None:
            return None
        row = _row(d)
    return disc_trends.import_files(company_id, row["words"], row["lead_weeks"], files)


def _change(company_id, candidate_id, column, change):
    """Store `change(session, d, what the column holds)` in a JSON column of one idea. Returns
    the idea as it is now, or None when it is not this company's."""
    with session_scope() as session:
        d = (_listed(session, company_id).filter_by(id=candidate_id)
             .with_for_update().one_or_none())
        if d is None:
            return None
        saved = change(session, d, json.loads(getattr(d, column) or "{}"))
        setattr(d, column, json.dumps(saved, ensure_ascii=False) if saved else None)
        d.updated_at = datetime.utcnow()
        session.flush()
        return _now(session, d)


def answer_rules(company_id, candidate_id, answers):
    """Keep the seller's answers {key: code} to the questions of 能不能卖."""
    return _change(company_id, candidate_id, "rules_json", lambda _session, d, saved:
                   disc_rules.answered(saved, d.branded, answers))


def search_recalls(company_id, candidate_id, word):
    """Look up past US recalls for one product word and keep what was found. A search that
    fails raises ProductError and leaves the last one in place."""
    with session_scope() as session:
        if _find(session, company_id, candidate_id) is None:
            return None
    found = disc_rules.search_recalls(word)          # outside the transaction: it can be slow
    return _change(company_id, candidate_id, "rules_json", lambda _session, _d, saved:
                   {**saved, "recalls": found})


def import_market(company_id, candidate_id, files):
    """Save the two files of an Amazon niche, given as [(name, bytes)]."""
    return _change(company_id, candidate_id, "market_json", lambda session, d, saved:
                   disc_market.keep(session, d, saved, disc_market.read_files(files, d.currency)))


def save_launches(company_id, candidate_id, data):
    """Keep the two launch numbers of Amazon's page."""
    return _change(company_id, candidate_id, "market_json", lambda _session, _d, saved:
                   disc_market.numbers(saved, data))


def clear_market(company_id, candidate_id):
    """Forget what Amazon counted for one idea: its files and the two numbers."""
    return _change(company_id, candidate_id, "market_json", lambda session, d, _saved:
                   disc_market.clear(session, d))


def start_test(company_id, candidate_id, data):
    """Set the ASIN and the day the ads of a test sale start, and with them when it is judged."""
    def change(session, d, saved):
        row = _row(d)
        d.product_id, plan = disc_test.started(saved, d.product_id, data, *_earns(row)[:2],
                                               row["click_cost"])
        other = _listed(session, company_id).filter(
            DiscCandidate.product_id == d.product_id, DiscCandidate.id != d.id).first()
        if other:
            raise ProductError(f"「{other.name}」已经用了这个 ASIN。")
        return plan
    return _change(company_id, candidate_id, "test_json", change)


def clear_test(company_id, candidate_id):
    """Take an idea off test sale. The ad reports and 产品成本表 stay as they are."""
    def change(_session, d, _saved):
        d.product_id = None
    return _change(company_id, candidate_id, "test_json", change)


def hand_over(company_id, candidate_id):
    """交接: copy the product and its costs into 产品成本表, with the day they were filled in.
    A product that is there already is the seller's to edit."""
    with session_scope() as session:
        d = _find(session, company_id, candidate_id)
        if d is None:
            return None
        if not d.product_id:
            raise ProductError("先填好 ASIN，再放进产品成本表。")
        if d.product_id in acq_costs.listed_ids(session, company_id, d.platform):
            raise ProductError("这个商品已经在产品成本表里了，请在那里编辑。", 409)
        row, platform = _row(d), d.platform
    shipping = [row["freight_cost"], row["delivery_cost"]]
    acq_costs.save_product(company_id, {
        **{f: row[f] for f in ("product_id", "name", "currency", "price", "product_cost",
                               "fee_pct", "keep_profit", "refund_pct")},
        "platform": platform, "shipping_cost": None if None in shipping else sum(shipping)},
        costs_at=row["costs_at"])
    with session_scope() as session:
        return _now(session, _find(session, company_id, candidate_id))


def delete(company_id, candidate_id):
    with session_scope() as session:
        d = _find(session, company_id, candidate_id)
        if d is None:
            return False
        disc_market.clear(session, d)
        session.delete(d)
    return True
