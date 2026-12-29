"""
chat_facts.py — 聊天 (/chat): what the app itself knows about one topic, as a short report.

`look(company_id, topic, about)` asks the engines the pages use (今日, 本周行动, 广告词清理,
流失诊断, 达人利润榜, 产品成本表, 商品素材, 邀请与样品跟进, 发现新品, 跨境财务) and puts their answer into
one shape. No model takes part, nothing is worked out a second time and nothing is stored. The
ready-made questions show this report as it is; for a typed question the model sees the same
things and may only point at them.

One topic:

    headline   the app's own conclusion in one sentence
    items      things worth showing, the most important first. Each has a name, the verdict of
               its page, why, how, and figures {label, value, trend} written out as text
    count      how many things are waiting for the seller
    total      how many things there are to show; `items` holds the first of them
    notes      what is missing or old: with a note, the answer is not complete
    basis      which files and days it rests on
    work       what a button under the report opens inside the chat, or None: {kind, label,
               platform, product_id}. An item can have one of its own. Opening it starts nothing
    state      {thing: (its name, its verdict)} of everything that waits, to compare two reports;
               never shown and never stored
"""
import logging
import re
from decimal import Decimal

from . import (acq_actions, acq_costs, acq_listing, acq_outreach, acq_pictures, acq_videos, config,
               crossborder_orchestrator, disc_candidates, file_pickup, first_steps, metrics_store,
               operator_items, operator_today, site_owner)
from . import acq_amazon_engine as ads_engine
from . import acq_tiktok_engine as tiktok
from . import acq_traffic_engine as traffic
from .models import (ACQ_DRAFT_OPEN, ACQ_DRAFT_SAVED, ACQ_DRAFT_USED, ACQ_DRAFT_WRITING,
                     RUN_FAILED)

log = logging.getLogger(__name__)
PACK = "chat"
DOWN, UP = "down", "up"
LISTING, PICTURES, VIDEOS = "listing", "pictures", "videos"         # kinds of work
OUTREACH, IDEAS = "outreach", "ideas"
MAX_NAME = 80
EVEN = "不算广告费的保本价"
SPELLING = "请确认名字和报告里写的一样。"
# What 今日 says of a shop without any data. The list of first steps says the same in its own words.
NOTHING = "还没有数据，所以还没有建议。"
BEGIN = ("把 Amazon 或 TikTok Shop 的报告，或者对账要用的文件，直接拖进来就可以开始。",
         "要知道每单能赚多少、广告最多花多少，请先填写「产品成本表」。")
COST_WORDS = {acq_costs.STATE_LOSS: "亏钱", acq_costs.STATE_NO_ROOM: "利润不够",
              acq_costs.STATE_MISSING: "缺成本", acq_costs.STATE_OK: "可以投广告"}


def pack():
    return acq_costs.need(acq_costs.load_yaml(PACK), PACK,
                          ("rules", "topics", "places", "start", "buttons", "pages", "names",
                           "words", "verdicts", "no_folder"))


def pack_for(company_id):
    """The pack as this account may read it: without the folder it does not have."""
    data = pack()
    if not file_pickup.offered(company_id):
        told, (href, label, _what) = data["no_folder"], data["places"]["settings"]
        data["places"]["settings"] = [href, label, told["places"]]
        data["pages"] = [[h, name, told["pages"] if h == href else what]
                         for h, name, what in data["pages"]]
    return data


def validate_pack():
    """Called at boot, so a broken file stops the start instead of a seller's page."""
    data = pack()
    acq_costs.need(data["rules"], PACK, (
        "shown", "look_items", "looks", "calls", "seconds", "stuck_minutes", "max_tokens",
        "question_chars", "answer_chars", "about_chars", "products", "history", "turns", "chats",
        "files", "file_changes", "file_names"))
    if data["rules"]["seconds"] >= data["rules"]["stuck_minutes"] * 60:
        raise acq_costs.PackError(f"{PACK}.yaml: stuck_minutes must be longer than seconds")
    acq_costs.need(data["topics"], PACK, TOPICS)
    acq_costs.need(data["buttons"], PACK, (LISTING, PICTURES, VIDEOS, OUTREACH, IDEAS))
    acq_costs.need(data["words"], PACK, (
        "plain", "figures", "links", "acted", "sends", "alone", "rest", "unsure", "top", "over", "limits",
        "even", "promises", "fine", "up", "down", "earns", "loses"))
    for topic in data["topics"].values():
        acq_costs.need(topic, PACK, ("title", "group", "ask", "about", "link"))
    for step in acq_costs.need(data["start"], PACK, first_steps.STEPS).values():
        acq_costs.need(step, PACK, ("title", "gives", "tag"))


# ---------------------------------------------------------------------------
# Writing figures
# ---------------------------------------------------------------------------
def money(value, currency):
    return acq_costs.money_text(Decimal(str(value)), currency, acq_costs.sheet_pack())


def _figure(label, value, trend="", earns=None):
    """`trend` against the four weeks before; `earns` says of a profit whether it is one."""
    return {"label": label, "value": value, "trend": trend, "earns": earns}


def _profit(label, value, currency):
    return _figure(label, money(value, currency), earns=None if not value else value > 0)


def _count(value, unit):
    return f"{value:,.0f} {unit}"


def _clip(text, most=MAX_NAME):
    text = " ".join(str(text or "").split())
    return text if len(text) <= most else text[:most - 1] + "…"


def _item(name, verdict, **more):
    return {"name": _clip(name), "verdict": verdict, "where": "", "why": "", "how": "", "hold": "",
            "figures": [], "key": None, "answered": "", "link": None, "work": None, **more}


def _work(kind, label, product_id="", platform=acq_actions.AMAZON):
    """What a button opens inside the chat: a card of the page that does this work."""
    return {"kind": kind, "label": label, "platform": platform, "product_id": product_id}


def _report(topic, headline, rows=(), of=None, *, count=0, total=0, notes=(), basis=(),
            found=True, about="", state=None, work=None):
    """`of` turns a row into an item. Only the first rows are, a shop can have thousands."""
    rules, rows = pack(), list(rows)
    title, link = (rules["topics"][topic][k] for k in ("title", "link"))
    items = [of(r) if of else r for r in rows[:rules["rules"]["look_items"]]]
    return {"topic": topic, "title": title, "headline": headline, "items": items,
            "count": count, "total": max(total, len(rows)), "notes": [n for n in notes if n],
            "basis": [b for b in basis if b], "found": found, "about": about,
            "state": state or {}, "work": work,
            "link": {"href": link[0], "label": link[1]}}


def _names(rows, most=3):
    return "、".join(_clip(r, 40) for r in rows[:most]) + (f" 等 {len(rows)} 个" if len(rows) > most
                                                          else "")


# ---------------------------------------------------------------------------
# One thing of each kind, from what its page shows
# ---------------------------------------------------------------------------
def _key(x, fixable, stale):
    """The key that answers a suggestion, when it still waits for the seller and is not old."""
    return x["key"] if fixable and not x["answer"] and not stale else None


def _term(t, stale=False):
    figures = [_figure("花费", money(t["spend"], t["currency"])),
               _figure("点击", _count(t["clicks"], "次")), _figure("订单", _count(t["orders"], "单")),
               _profit("广告后利润", t["profit"], t["currency"])]
    if t["bid"] is not None:
        figures.append(_figure("建议出价", money(t["bid"], t["currency"])))
    how = t["how"] if t["bid"] is None else f"{t['how']} {money(t['bid'], t['currency'])}"
    return _item(t["term"], t["label"], why=t["why"], how=how, hold=t["hold"] or "",
                 figures=figures, key=_key(t, t["verdict"] != ads_engine.WATCH, stale),
                 answered=t["answer"]["label"] if t["answer"] else "",
                 where=" · ".join(filter(None, (t["product"]["name"], t["campaign"],
                                                t["ad_group"]))))


def _trend(now, was):
    return "" if now is None or was is None or now == was else DOWN if now < was else UP


def _product(p, stale=False):
    now, was = p["now"], p["was"] or {}
    figures = []
    for label, field, write in (("访客", "sessions", lambda v: _count(v, "人")),
                                ("销量", "units", lambda v: _count(v, "件")),
                                ("转化率", "conversion", lambda v: f"{v}%")):
        if now[field] is not None:
            figures.append(_figure(label, write(now[field]), _trend(now[field], was.get(field))))
        if was.get(field) is not None:
            figures.append(_figure(f"之前的{label}", write(was[field])))
    if p["stake"]:
        figures.append(_figure("估计少赚", money(p["stake"], p["currency"])))
    return _item(p["title"], p["label"], why=p["why"], how=p["how"], where=p["product_id"],
                 figures=figures, key=_key(p, p["fix"], stale),
                 work=_work(LISTING, "改标题和文案", p["product_id"]) if p["rewrite"] else None,
                 answered=p["answer"]["label"] if p["answer"] else "")


def _creator(c, stale=False):
    figures = [_figure("已结算订单", _count(c["orders"], "单"))]
    if c["profit"] is not None:
        figures.insert(0, _profit("利润（未含广告费）", c["profit"], c["currency"]))
    if c["commission_pct"] is not None:
        figures.append(_figure("佣金比例", f"{c['commission_pct']}%"))
    if c["refunded"]:
        figures.append(_figure("退款", _count(c["refunded"], "件")))
    if c["samples"]:
        figures.append(_figure("样品", _count(c["samples"], "件")))
    why = c["why"] or (
        f"还没填好成本：{_names(c['lacking'])}。" if c["reason"] == tiktok.NO_COSTS else
        f"成本表里用的是别的币种：{_names(c['lacking'])}。" if c["reason"] else "")
    return _item(f"@{c['creator']}", c["label"], why=why, how=c["how"], hold=c["hold"] or "",
                 figures=figures, key=_key(c, c["fix"], stale), where=c["product"]["name"],
                 answered=c["answer"]["label"] if c["answer"] else "")


def _finance(it):
    """An item of 今日. It is decided there, so it carries a link and no key."""
    figures, currency = [], str(it["currency"] or "CNY").upper().replace("RMB", "CNY")
    if it["amount_now"] is not None:
        figures.append(_figure("金额", money(it["amount_now"], currency)))
    if it["deadline"]:
        figures.append(_figure(it["deadline_label"], str(it["deadline"])[:10]))
    soon = "" if it["tier"] != 1 else "已经到期" if it["past_deadline"] else "快到期了"
    return _item(it["cause"] or it["source_label"], it["source_label"], figures=figures, hold=soon,
                 where=it["ref"] or "", how=it["deadline_note"],
                 link={"href": operator_today_page(), "label": "去「今日」处理"})


def operator_today_page():
    return pack()["topics"]["today"]["link"][0]


def _even_price(p):
    """The price below which an order loses money before any ad, or None when a cost is missing.
    `p` is a row of the 产品成本表, whose floats hold two decimals."""
    whole = p["currency"] in acq_costs.sheet_pack()["whole_currencies"]
    return acq_costs.even_price({f: None if p[f] is None else str(p[f]) for f in (
        *acq_costs.COST_FIELDS, "refund_pct")}, 1 if whole else acq_costs.CENT)


def _cost(p):
    """One product of the 产品成本表: what is left of an order, and the most it may cost to win."""
    now, name = p["limit"], p["name"] or p["product_id"]
    figures = [] if p["price"] is None else [_figure("售价", money(p["price"], p["currency"]))]
    why = ""
    if now["state"] == acq_costs.STATE_MISSING:
        why = f"还没填：{'、'.join(now['missing'])}。"
    else:
        figures.append(_profit("不算广告费每单赚", now["kept"], p["currency"]))
        if now["state"] == acq_costs.STATE_OK:
            figures.insert(0, _figure("每单最多花", money(now["spend"], p["currency"])))
        elif now["state"] == acq_costs.STATE_LOSS:
            why = "不花广告费，每单也不赚钱。先提高售价或降低成本，再投广告。"
        else:
            why = "每单赚的钱，还不够你想留的利润，付不起广告费。"
    top = (p.get("tiktok") or {}).get("max_commission_pct")
    if top is not None:
        figures.append(_figure("佣金最高", f"{top}%"))
    if (even := _even_price(p)) is not None:
        figures.append(_figure(EVEN, money(even, p["currency"])))
    if p["costs_stale"]:
        why += f"成本已经 {p['costs_age_days']} 天没更新。"
    return _item(name, COST_WORDS[now["state"]], figures=figures, why=why,
                 where=" · ".join(filter(None, (p["platform_label"], p["product_id"], p["sku"]))))


# ---------------------------------------------------------------------------
# Finding what the seller named
# ---------------------------------------------------------------------------
def _search(rows, about, names, more):
    """(rows, "") for the rows `about` speaks of: those whose name is exactly that, else those
    where each of its words begins a word of the name or of `more`. `names` and `more` take a
    row. When there is none, (rows, name) for the rows with the closest name."""
    about = about.casefold().lstrip("@").strip()
    same = [r for r in rows if about in [str(n or "").casefold() for n in names(r)]]
    if same:
        return same, ""
    words = [re.compile(rf"(?<![a-z0-9]){re.escape(w)}" if w[0].isascii() else re.escape(w))
             for w in about.split()]
    known = lambda r: " ".join(str(t or "") for t in (*names(r), *more(r))).casefold()
    found = [r for r in rows if words and all(w.search(known(r)) for w in words)]
    return (found, "") if found else _closest(rows, about, names)


def _slips(a, b, most):
    """How many letters were left out, added, mixed up or changed between two words, or more
    than `most`."""
    if abs(len(a) - len(b)) > most or len(set(a) ^ set(b)) > 2 * most:
        return most + 1
    before, last = None, list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        now = [i]
        for j, y in enumerate(b, 1):
            now.append(min(last[j] + 1, now[-1] + 1, last[j - 1] + (x != y)))
            if before and j > 1 and x == b[j - 2] and a[i - 2] == y:
                now[-1] = min(now[-1], before[j - 2] + 1)
        before, last = last, now
    return last[-1]


def _closest(rows, about, names):
    """(rows, name) of the name that differs least from a misspelt one, else ([], ""). Only for
    words in Latin letters: one other Chinese character is another product, not a slip. A name
    with another number in it is another thing too."""
    if not about.isascii() or len(about) < 4 or not re.search("[a-z]", about):
        return [], ""
    most, size = 1 if len(about) < 8 else 2, len(about.split())
    digits, best, found, name = re.findall(r"\d+", about), most + 1, [], ""
    for r in rows:
        for full in names(r):
            words = str(full or "").split()
            for i in range(max(1, len(words) - size + 1)):
                part = " ".join(words[i:i + size])
                if re.findall(r"\d+", part) != digits:
                    continue
                slips = _slips(about, part.casefold(), most)
                if slips < best:
                    best, found, name = slips, [], part
                if slips == best <= most and part.casefold() == name.casefold() and (
                        not found or found[-1] is not r):
                    found.append(r)
    return found, name


def _named(topic, about, what, found, of, waiting, notes, basis):
    """The answer about something the seller named. `found` is what _search returned."""
    found, close = found
    if close:
        head = (f"：{of(found[0])['verdict']}。" if len(found) == 1 else
                f"，有关的{what}有 {len(found)} 个，{waiting} 个需要处理。")
        return {**_report(topic, f"没有找到「{about}」，名字最接近的是「{_clip(close)}」{head}", found,
                          of, count=waiting, basis=basis, about=about, notes=[
                              f"请确认「{_clip(close)}」是不是你要问的。", *notes]), "close": True}
    if not found:
        return _report(topic, f"没有找到和「{about}」有关的{what}。", found=False, about=about,
                       basis=basis, notes=[SPELLING])
    if len(found) == 1:
        one = of(found[0])
        head = f"「{one['name']}」：{one['verdict']}" + (
            f"，你已经答过「{one['answered']}」。" if one["answered"] else "。")
    else:
        head = f"和「{about}」有关的{what}有 {len(found)} 个，{waiting} 个需要处理。"
    return _report(topic, head, found, of, count=waiting, notes=notes, basis=basis, about=about)


def _by_stake(rows):
    """The most money at stake first. Currencies are only put in order, never added up."""
    rough = acq_actions.actions_pack()["rough_usd"]
    return sorted(rows, key=lambda r: -(r["stake"] or 0) * rough[r["currency"]])


def _tally(rows):
    counts = {}
    for r in rows:
        counts[r["label"]] = counts.get(r["label"], 0) + 1
    return "，".join(f"{label} {n} 个" for label, n in counts.items())


# ---------------------------------------------------------------------------
# The topics
# ---------------------------------------------------------------------------
def _blocked(b):
    """Search terms without a verdict, and what would give them one."""
    what = f"{b['terms']} 个搜索词（花了 {money(b['spend'], b['currency'])}）"
    names = _names([name or code for name, code in zip(b["names"], b["products"])])
    return {
        ads_engine.NO_PRODUCT: f"{what}没有判断：不知道它们的广告组在卖哪个商品。请上传「推广的商品报告」。",
        ads_engine.NO_COSTS: f"{what}没有判断：{names} 还没填好成本。",
        ads_engine.OTHER_CURRENCY: f"{what}没有判断：报告是 {b['currency']}，成本表里 {names} 用的是别的币种。",
        ads_engine.LOSS: f"先停掉 {names} 的广告：不花广告费也亏，这段时间又花了 {money(b['spend'], b['currency'])}。",
        ads_engine.NO_ROOM: f"先停掉 {names} 的广告：利润还不够你想留的，付不起广告费，这段时间花了 "
                            f"{money(b['spend'], b['currency'])}。",
    }[b["reason"]]


def _ads(company_id, about):
    page = acq_actions.search_terms(company_id, whole=True)
    markets, notes = page["markets"], []
    if not markets:
        return _report("ads", "还没有广告数据，暂时回答不了。", found=False,
                       notes=["请上传 Amazon 的「搜索词报告」和「推广的商品报告」。"])
    several, old = len(markets) > 1, {(m["country"], m["currency"]) for m in markets if m["stale"]}
    basis = [f"广告报告：{m['from']} 到 {m['to']} 的点击" + (
        f"（{' '.join(filter(None, (m['country'], m['currency'])))}）" if several else "")
        for m in markets if m["to"]]
    for m in markets:
        if not m["to"]:
            notes.append(f"数据还不满 {page['credit_days']} 天，Amazon 还会补记订单，暂时不能判断。")
        elif m["stale"]:
            notes.append(f"广告数据已经 {m['age_days']} 天没更新，下面的判断可能过时。请上传新的报告。")
    notes = list(dict.fromkeys(notes + [_blocked(b) for b in page["blocked"]]))

    def item(t):
        return _term(t, (t["country"], t["currency"]) in old)

    if about:
        found = _search(page["terms"], about, lambda t: (t["term"],), lambda t: (
            t["campaign"], t["ad_group"], *(t["product"][k] for k in ("name", "product_id", "sku"))))
        return _named("ads", about, "搜索词", found, item, sum(
            t["verdict"] != ads_engine.WATCH and not t["answer"] for t in found[0]), notes, basis)
    open_, held = [], 0
    for t in page["terms"]:
        if t["verdict"] == ads_engine.WATCH or t["answer"]:
            continue
        if t["hold"]:
            held += 1
        else:
            open_.append(t)
    if held:
        notes.append(f"{held} 个可以加价的词先等一等：商品缺货，或者丢了购买按钮。")
    head = (f"{len(open_)} 个搜索词需要处理：{_tally(open_)}。" if open_ else
            "广告数据还太少，暂时不能判断。" if not any(m["to"] for m in markets) else
            "搜索词还没有判断，原因写在下面。" if page["blocked"] and not page["terms"] else
            "有判断的搜索词里，没有需要处理的。" if page["blocked"] else "现在没有需要处理的搜索词。")
    return _report("ads", head, _by_stake(open_), item, count=len(open_), notes=notes, basis=basis,
                   state={tuple(t[f] for f in ("country", "currency", "campaign", "ad_group", "term")):
                          (t["term"], t["label"]) for t in open_})


def _buyers(company_id, about):
    page = acq_actions.diagnosis(company_id)
    now, was = page["now"], page["was"]
    if not now:
        return _report("buyers", "还没有流量数据，暂时回答不了。", found=False,
                       notes=["请上传 Amazon 的「业务报告」：最近四周一份，再之前四周一份。"])
    basis = [f"流量报告：{now['from']} 到 {now['to']}" + (
        f"，对比 {was['from']} 到 {was['to']}" if was else "")]
    notes = []
    if page["stale"]:
        notes.append(f"流量数据已经 {page['age_days']} 天没更新，下面的判断可能过时。请上传新的报告。")
    if not was:
        notes.append("还缺再之前四周的流量报告，所以没法对比。")
    if not page["products"] and not page["unlisted"]:
        notes.append("产品成本表里还没有 Amazon 商品，所以没有判断。请先填写成本表。")
    if page["unlisted"]:
        notes.append(f"报告里没有这些商品：{_names([p['title'] for p in page['unlisted']])}。"
                     "请确认成本表里填的是子 ASIN。")

    def item(p):
        return _product(p, page["stale"])

    if about:
        found = _search(page["products"], about, lambda p: (p["title"], p["product_id"]),
                        lambda p: ())
        return _named("buyers", about, "商品", found, item, sum(
            p["fix"] and not p["answer"] for p in found[0]), notes, basis)
    open_ = [p for p in page["products"] if p["fix"] and not p["answer"]]
    unsure = [p for p in page["products"] if p["verdict"] == traffic.NO_DATA]
    if unsure:
        notes.append(f"{len(unsure)} 个商品数据不足，看不出有没有变化：{_names([p['title'] for p in unsure])}。")
    head = (f"{len(open_)} 个商品需要处理：{_tally(open_)}。" if open_ else
            "数据还不够，看不出有没有流失买家。" if len(unsure) == len(page["products"]) else
            "没有发现新的流失。")
    return _report("buyers", head, open_, item, count=len(open_), notes=notes, basis=basis,
                   state={p["product_id"]: (p["title"], p["label"]) for p in open_})


def _creators(company_id, about):
    page = acq_actions.creators(company_id, whole=True)
    if not page["to"]:
        return _report("creators", "还没有达人订单，暂时回答不了。", found=False,
                       notes=["请上传 TikTok Shop 的「联盟订单」。"])
    basis = [f"联盟订单：{page['from']} 到 {page['to']}。利润里没有扣广告费，因为没有报告能把它分到每个达人"]
    notes = []
    if page["stale"]:
        notes.append(f"达人订单已经 {page['age_days']} 天没更新，下面的判断可能过时。请上传新的订单。")
    if page["unknown"]:
        notes.append(f"有几种订单状态程序不认识，先没有算：{_names(page['unknown'])}。")
    everyone = page["creators"] + page["few"]

    def item(c):
        return _creator(c, page["stale"])

    if about:
        found = _search(everyone, about, lambda c: (c["creator"],), lambda c: (
            c["product"]["name"], c["product"]["product_id"]))
        return _named("creators", about, "达人", found, item, sum(
            c["fix"] and not c["answer"] for c in found[0]), notes, basis)
    open_ = [c for c in everyone if c["fix"] and not c["answer"]]
    costless = [c for c in everyone if c["reason"]]
    if costless:
        notes.append(f"{len(costless)} 个达人算不出利润：他们卖的商品还没填好成本。")
    # Whom to work with more comes first, as the question asks; then the most money at stake.
    order = sorted(_by_stake(open_), key=lambda c: c["verdict"] != tiktok.MORE)
    head = (f"{len(open_)} 个达人需要处理：{_tally(order)}。" if open_ else
            f"现在没有需要处理的达人。满 {page['min_orders']} 个已结算订单才会判断。")
    return _report("creators", head, order, item, count=len(open_), notes=notes, basis=basis,
                   state={(c["creator"], c["currency"]): (f"@{c['creator']}", c["label"])
                          for c in open_})


def _costs(company_id, about):
    labels = {key: p["label"] for key, p in acq_costs.platform_packs().items()}
    rows = [{**p, "platform_label": labels.get(p["platform"], p["platform"])}
            for p in acq_costs.list_products(company_id)]
    if not rows:
        return _report("costs", "产品成本表还是空的，暂时回答不了。", found=False,
                       notes=["请先在「产品成本表」里填写商品的售价和成本。"])
    old = [r for r in rows if r["costs_stale"]]
    basis = [f"产品成本表：{len(rows)} 个商品"]
    notes = [f"{len(old)} 个商品的成本已经很久没更新：{_names([r['name'] or r['product_id'] for r in old])}。"
             ] if old else []
    states = {}
    for r in rows:
        states.setdefault(r["limit"]["state"], []).append(r)
    ok = states.get(acq_costs.STATE_OK, [])
    worry = [r for s in (acq_costs.STATE_LOSS, acq_costs.STATE_NO_ROOM, acq_costs.STATE_MISSING)
             for r in states.get(s, [])]
    if about:
        found = _search(worry + ok, about, lambda r: (r["name"], r["product_id"]),
                        lambda r: (r["sku"],))
        return _named("costs", about, "商品", found, _cost, sum(r in worry for r in found[0]), notes,
                      basis)
    head = f"{len(ok)} 个商品算出了每单上限" + "".join(
        f"，{len(states[s])} 个{words}" for s, words in (
            (acq_costs.STATE_LOSS, "每单都亏"), (acq_costs.STATE_NO_ROOM, "利润不够投广告"),
            (acq_costs.STATE_MISSING, "还缺成本")) if s in states) + "。"
    notes += [f"{COST_WORDS[s]}：{_names([r['name'] or r['product_id'] for r in states[s]])}。"
              for s in (acq_costs.STATE_LOSS, acq_costs.STATE_NO_ROOM, acq_costs.STATE_MISSING)
              if s in states]

    def most(r):
        return f"每单最多花 {money(r['limit']['spend'], r['currency'])}" if (
            r["limit"]["state"] == acq_costs.STATE_OK) else COST_WORDS[r["limit"]["state"]]

    return _report("costs", head, ok + worry, _cost, count=len(worry), notes=notes, basis=basis,
                   state={(r["platform"], r["product_id"], r["sku"]): (
                       r["name"] or r["product_id"], most(r)) for r in rows})


# ---------------------------------------------------------------------------
# The work behind a button
# ---------------------------------------------------------------------------
_WRITTEN = {ACQ_DRAFT_OPEN: ("有新文案", "看新文案"), ACQ_DRAFT_WRITING: ("正在写", "看进度"),
            ACQ_DRAFT_USED: ("已上线", "再写一版"), ACQ_DRAFT_SAVED: ("填了资料，还没写", "写标题和文案")}


def _titles(company_id, about):
    products = acq_listing.overview(company_id)["products"]
    if not products:
        return _report("titles", "还没有 Amazon 商品，所以没有可以写的。", found=False, notes=[
            "请先在「商品素材」里添加商品，还没上架的也可以。标题和文案现在只能给 Amazon 的商品写。"])
    # Only what 流失诊断 still waits for: a text that went live answers its advice.
    wanted = {p["product_id"] for p in acq_actions.diagnosis(company_id)["products"]
              if p["rewrite"] and not p["answer"]}

    def place(p):
        if p["state"] == ACQ_DRAFT_OPEN:
            return 0
        if p["state"] != ACQ_DRAFT_WRITING and p["product_id"] in wanted:
            return 1
        return [ACQ_DRAFT_SAVED, ACQ_DRAFT_WRITING, "", ACQ_DRAFT_USED].index(p["state"]) + 2

    def item(p):
        verdict, label = _WRITTEN.get(p["state"], ("还没写", "写标题和文案"))
        verdict = "建议改" if place(p) == 1 else verdict
        return _item(p["name"], verdict, where=p["product_id"],
                     why="流失诊断看到，问题可能出在标题或主图。" if place(p) == 1 else "",
                     how="选一个标题，检查以后自己复制到 Amazon。" if place(p) == 0 else "",
                     figures=[_figure("上线日期", p["live_on"])] if p["live_on"] else [],
                     work=_work(LISTING, label, p["product_id"]))

    rows = sorted(products, key=place)
    open_ = [p for p in rows if place(p) < 2]
    basis = [f"商品素材：{len(rows)} 个 Amazon 商品"]
    if about:
        found = _search(rows, about, lambda p: (p["name"], p["product_id"]), lambda p: ())
        return _named("titles", about, "Amazon 商品", found, item,
                      sum(p in open_ for p in found[0]), (), basis)
    drafts = sum(place(p) == 0 for p in open_)
    head = "，".join(filter(None, (f"{drafts} 个商品有新文案等你选" if drafts else "",
                                  f"{len(open_) - drafts} 个商品建议改标题或文案" if len(open_) > drafts else "")))
    return _report("titles", f"{head or '没有急着要改的标题。想写哪个商品，就点它下面的按钮'}。", rows, item,
                   count=len(open_), basis=basis)


def _pictures(company_id, about):
    rows = [{**p, "platform": key, "label": one["label"]}
            for key, one in acq_costs.platform_packs().items()
            for p in acq_pictures.overview(company_id, key)["products"]]
    if not rows:
        return _report("pictures", "还没有商品，所以没有可以做的图片。", found=False,
                       notes=["请先在「商品素材」里添加商品，还没上架的也可以。"])

    def item(p):
        figures, why = [], "把你自己拍的照片拖进来，或者点按钮上传。"
        if p["photos"]:
            page = acq_pictures.payload(company_id, p["platform"], p["product_id"])
            figures = [_figure("照片", _count(p["photos"], "张"))] + [
                _figure(f"{s['label']} 能做", _count(len(s["pictures"]), "张")) for s in page["stores"]]
            waits = sum(bool(x["outline"]) and not x["outline"]["ok"] for x in page["photos"])
            why = f"{waits} 张照片的轮廓还没确认，确认以后才能换成白底。" if waits else ""
        return _item(p["name"], "有照片" if p["photos"] else "还没有照片", figures=figures, why=why,
                     where=f"{p['label']} · {p['product_id']}",
                     work=_work(PICTURES, "做商品图片", p["product_id"], p["platform"]))

    rows.sort(key=lambda p: p["photos"] > 0)
    bare = sum(not p["photos"] for p in rows)
    basis = [f"商品素材：{len(rows)} 个商品"]
    if about:
        found = _search(rows, about, lambda p: (p["name"], p["product_id"]), lambda p: (p["label"],))
        return _named("pictures", about, "商品", found, item, sum(not p["photos"] for p in found[0]),
                      (), basis)
    return _report("pictures", f"{bare} 个商品还没有照片，{len(rows) - bare} 个有。" if bare else
                   "每个商品都有照片了。", rows, item, count=bare, basis=basis)


def _videos(company_id, about):
    rows = [{**p, "platform": key, "label": one["label"]}
            for key, one in acq_costs.platform_packs().items()
            for p in acq_videos.overview(company_id, key)["products"]]
    if not rows:
        return _report("videos", "还没有商品，所以没有可以做的视频。", found=False,
                       notes=["请先在「商品素材」里添加商品，还没上架的也可以。"])

    def item(p):
        figures, why, verdict = [], "先在「商品图片」里上传照片，或者点按钮加手机视频。", "还没有照片"
        if p["photos"] or p["clips"]:
            page = acq_videos.payload(company_id, p["platform"], p["product_id"])
            stores = page["stores"]
            figures = [_figure(s["label"], "正在做" if s["video"]["state"] == "making" else
                               "要重新做" if s["video"].get("old") else
                               "做好了" if s["video"].get("made") else
                               "素材不够" if s["why"] else "可以做") for s in stores]
            verdict = "有视频" if p["videos"] else "素材不够" if all(s["why"] for s in stores) \
                else "可以做视频"
            why = next((s["why"] for s in stores if s["why"]), "")
        return _item(p["name"], verdict, figures=figures, why=why,
                     where=f"{p['label']} · {p['product_id']}",
                     work=_work(VIDEOS, "做商品视频", p["product_id"], p["platform"]))

    # Those with photos and no video first: there a click is enough.
    rows.sort(key=lambda p: (bool(p["videos"]), not (p["photos"] or p["clips"])))
    ready = sum(bool(p["photos"] or p["clips"]) and not p["videos"] for p in rows)
    done, basis = sum(bool(p["videos"]) for p in rows), [f"商品素材：{len(rows)} 个商品"]
    notes = [] if config.video_tools() else [site_owner.said(
        company_id, owner="这台服务器还没有安装做视频的工具，「商品视频」页面上写了怎么装。",
        seller=f"这个站点还没有装好做视频的工具，{site_owner.OWNERS_TURN}")]
    if about:
        found = _search(rows, about, lambda p: (p["name"], p["product_id"]), lambda p: (p["label"],))
        return _named("videos", about, "商品", found, item, sum(not p["videos"] for p in found[0]),
                      notes, basis)
    return _report("videos", f"{done} 个商品有视频，{ready} 个有素材但还没有视频。" if ready else
                   f"{done} 个商品有视频，其他商品还没有照片。" if done < len(rows) else
                   "每个商品都有视频了。", rows, item, count=ready, notes=notes, basis=basis)


def _messages(company_id, about):
    page = acq_outreach.payload(company_id)
    everyone = page["today"] + page["waiting"] + page["over"]
    work = _work(OUTREACH, "写消息和跟进" if everyone else "添加达人", platform=acq_actions.TIKTOK)
    if not everyone:
        return _report("messages", "还没有添加想联系的达人，所以名单是空的。", found=False, work=work,
                       notes=["" if page["products"] else
                              "产品成本表里还没有 TikTok Shop 的商品。先填好成本，才知道佣金最多能给多少。"])
    ready = {ACQ_DRAFT_OPEN: "消息写好了，检查以后自己复制到 TikTok 里发。", ACQ_DRAFT_WRITING: "消息正在写。"}

    def item(c):
        figures = [_figure("佣金", f"{c['offer']['commission_pct']}%")] if c["offer"] else []
        if c["due"] and not c["step"]:
            figures.append(_figure("下一步在", c["due"]))
        return _item(f"@{c['creator']}", c["step_label"] or c["label"], where=c["product"],
                     why=f"现在：{c['label']}。" if c["step"] else "", figures=figures,
                     how=ready.get(c.get("message", {}).get("state"), "") if c["step"] else "")

    basis = [f"邀请名单：{page['today_count'] + page['waiting_count'] + page['over_count']} 位达人"]
    queue = sum(c["wait_quota"] for c in page["waiting"])
    notes = [f"还有 {queue} 位要排队：这周或者今天的邀请额度用完了。" if queue else ""]
    if about:
        found = _search(everyone, about, lambda c: (c["creator"],), lambda c: (
            c["product"], c["product_id"]))
        return {**_named("messages", about, "达人", found, item, sum(bool(c["step"]) for c in found[0]),
                         notes, basis), "work": work}
    due = page["today_count"]
    head = f"今天要联系 {due} 位达人：{_tally([{'label': c['step_label']} for c in page['today']])}。" if (
        due) else "今天没有要联系的达人。"
    return _report("messages", head, page["today"], item, count=due, total=due, notes=notes,
                   basis=basis, work=work)


def _ideas(company_id, about):
    page = disc_candidates.payload(company_id)
    rows, work = page["candidates"], _work(IDEAS, "打开候选清单，找点子")
    if not rows:
        return _report("ideas", "还没有想卖的新品，候选清单是空的。", found=False, work=work, notes=[
            "先添加一个想卖的商品，或者用 Google 的热门搜索找点子。"])

    def item(c):
        used = next((p for p in c["check"]["prices"] if p["basis"] == c["check"]["used"]), None)
        figures = []
        if used:
            figures = [_figure(used["label"], money(used["price"], c["currency"])),
                       _profit("不算广告费每单赚", used["kept"], c["currency"])]
            if used["spend"] is not None:
                figures.append(_figure("每单最多花", money(used["spend"], c["currency"])))
        if not c["check"]["stake"]["missing"]:
            figures.append(_figure("最多亏", money(c["check"]["stake"]["total"], c["currency"])))
        return _item(c["name"], c["verdict"]["label"], figures=figures,
                     why=" ".join(c["verdict"]["reasons"]), where="Amazon 美国站")

    ready = (disc_candidates.TRY, disc_candidates.RESTOCK)
    waiting = lambda found: sum(c["verdict"]["answer"] in ready for c in found)
    basis = [f"候选清单：{len(rows)} 个想卖的商品，按 Amazon 美国站算"]
    old = [c["name"] for c in rows if c["costs_stale"]]
    notes = [f"这些商品的成本已经很久没更新：{_names(old)}。" if old else ""]
    if about:
        found = _search(rows, about, lambda c: (c["name"],), lambda c: c["words"])
        return {**_named("ideas", about, "候选商品", found, item, waiting(found[0]), notes, basis),
                "work": work}
    return _report("ideas", f"候选清单里有 {len(rows)} 个商品："
                   f"{_tally([{'label': c['verdict']['label']} for c in rows])}。", rows, item,
                   count=waiting(rows), notes=notes, basis=basis, work=work,
                   state={c["id"]: (c["name"], c["verdict"]["label"]) for c in rows})


# ---------------------------------------------------------------------------
# 财务核对
# ---------------------------------------------------------------------------
# The figures of a check, by the names its own page gives them.
_CHECKED = {"settlement": ("应收", "到账", "未解释差异"), "ar": ("应收账款总额", "逾期总额"),
            **{kind: tuple(key for _label, key, _warn in one["summary_cards"])
               for kind, one in crossborder_orchestrator.REGISTRY.items()}}


def checked(source, summary):
    """The figures of one finance check. Money is a float in its result, a count is not."""
    return [_figure(key, money(summary[key], "CNY") if isinstance(summary[key], float)
                    else f"{summary[key]:,}")
            for key in _CHECKED[source] if summary.get(key) is not None]


def _latest(company_id, source):
    """The last result of one finance check, or None."""
    found = (metrics_store.list_settlement_reports(company_id, 1) if source == "settlement" else
             metrics_store.list_ar_reports(company_id, 1) if source == "ar" else
             metrics_store.list_crossborder_reports(company_id, source, 1))
    return found[0] if found else None


def finance_page(source, run_id=""):
    """Where the whole result of a check is."""
    tab = operator_today._TABS.get(source, source)
    return f"/cross-border/{tab}" + (f"/{run_id}" if run_id else "")


def _held(page):
    """Closures that wait for the seller's word, because so many at once look wrong."""
    held = sum(len(b["items"]) for b in page["needs_look"]["held"])
    return f"有 {held} 个问题在新文件里没有了，请在「今日」确认是不是真的解决了。" if held else ""


def _folder(company_id):
    """What 自动收取文件 cannot settle alone. Counts only: a file's name never reaches a model."""
    seen = file_pickup.payload(company_id)
    if not seen["enabled"]:
        return ""
    failed = [r for r in seen["recent"][:1] if r["status"] == RUN_FAILED]
    wrong = [text for text, there in (
        ("文件夹打不开", seen["folder_error"]),
        (f"{len(seen['waiting'])} 项核对还在等文件", seen["waiting"]),
        (f"{len(seen['problems'])} 个文件没有使用", seen["problems"]),
        ("最近一次核对没有完成", failed)) if there]
    return f"自动收取文件：{'，'.join(wrong)}。请到「设置」里看原因。" if wrong else ""


def _finance_checks(company_id, about):
    page = operator_today.build(company_id)
    open_ = page["act_on"] + [it for group in page["everything_else"] for it in group["items"]
                              if it["state"] == operator_items.ITEM_OPEN]
    used, cash = {s["source_kind"]: s for s in page["sources"]}, page["cash"]
    waits = operator_items.counts_by_source(open_)
    if not used and not cash:
        return _report("finance", "还没有财务数据，暂时回答不了。", found=False, notes=[
            "把一种核对要用的文件一起拖进来，就会算出结果，不用密钥。",
            *(f"{label}：{'、'.join(roles)}。" for label, roles in file_pickup.needs())])
    basis = [f"{s['source_label']}：最近上传 {str(s['latest_upload'])[:10]}" for s in used.values()
             if s["latest_upload"]]
    old = [s["source_label"] for s in used.values() if s["stale"]]
    notes = [f"这些数据较旧，请上传最新文件：{'、'.join(old)}。" if old else "", _held(page)]
    if about:
        found = _search(open_, about, lambda it: (it["ref"], it["source_label"]),
                        lambda it: (it["cause"],))
        return _named("finance", about, "没处理的问题", found, _finance, len(found[0]), notes, basis)

    def item(source):
        verdict = "要处理" if waits.get(source) else "没有要处理的"
        figures = [_figure("要处理", _count(waits[source], "件"))] if source in waits else []
        if source == "cash":
            href = finance_page("cash")
            if cash:
                figures += [_figure("现在可用", money(cash["available_now"], "CNY"))] if (
                    cash["available_now"] is not None) else []
                figures += [_figure("最早缺钱", cash["crunch_date"])] if cash["crunch_date"] else []
        else:
            last = _latest(company_id, source)
            href = finance_page(source, last["run_id"] if last else "")
            figures += checked(source, last["summary"]) if last else []
        return _item(used[source]["source_label"], verdict, figures=figures,
                     link={"href": href, "label": "看明细"})

    rows = sorted(used, key=lambda k: k not in waits)                   # a stable sort
    head = f"{len(open_)} 件事要处理：" + "，".join(
        f"{used[k]['source_label']} {waits[k]} 件" for k in rows if k in waits) + "。" if (
        open_) else "最近的核对里，没有要处理的事。"
    return _report("finance", head, rows, item, count=len(open_), notes=notes, basis=basis,
                   state={it["id"]: (" ".join(filter(None, (it["ref"], it["cause"]))),
                                     it["source_label"]) for it in open_})


_OF_TYPE = {"term": _term, "product": _product, "creator": _creator}


def _today(company_id, _about):
    page = operator_today.build(company_id)
    weekly = acq_actions.overview(company_id)["actions"]
    due, products = acq_outreach.due(company_id), acq_costs.list_products(company_id)
    if not (page["has_data"] or weekly["has_data"] or due):
        return _report("today", NOTHING, found=False, notes=[
            BEGIN[0], "" if products else BEGIN[1], _folder(company_id)])
    # What has a deadline first, then the most valuable sales work, then the rest of the money.
    soon = [_finance(it) for it in page["act_on"] if it["tier"] == 1]
    later = [_finance(it) for it in page["act_on"] if it["tier"] != 1]
    items = [*soon, *(_OF_TYPE[it["type"]](it) for it in weekly["items"]), *later]
    if due:
        items.append(_item("给 TikTok 达人写消息", "达人跟进", work=_work(OUTREACH, "写消息"),
                           figures=[_figure("今天要写", _count(due, "位"))]))
    waiting = sum(it["state"] == operator_items.ITEM_OPEN for group in page["everything_else"]
                  for it in group["items"])
    count = len(items) + weekly["more"] + waiting
    old = [s["source_label"] for s in page["sources"] if s["stale"]]
    notes = [f"这些数据较旧，请上传最新文件：{'、'.join(old)}。" if old else "",
             "获客的报告太旧，所以没有给销售方面的建议。请上传新的报告。" if weekly["stale"] else "",
             _held(page), _folder(company_id)]
    basis = [f"{s['source_label']}：最近上传 {str(s['latest_upload'])[:10]}" for s in page["sources"]
             if s["latest_upload"]]
    if weekly["has_data"]:
        basis.append("广告、流量和达人订单：你最近上传的报告")
    return _report("today", "今天先做下面的事，最急、最值钱的在前面。" if count > 1 else
                   "今天只有一件事要处理。" if count else "今天没有要处理的事。",
                   items, count=count, total=count, notes=notes, basis=basis)


TOPICS = {"today": _today, "ads": _ads, "buyers": _buyers, "creators": _creators, "costs": _costs,
          "titles": _titles, "pictures": _pictures, "videos": _videos, "messages": _messages,
          "finance": _finance_checks, "ideas": _ideas}


# Where a name is looked for when it is not in the topic asked: "stop bigdeals" can mean a search
# or a creator. A name that is nowhere else in the list is found in the first few.
_KNOWN_IN = ("creators", "ads", "finance", "ideas", "messages", "costs", "buyers", "titles",
             "pictures", "videos")


def look(company_id, topic, about=""):
    """What the app knows about one topic, or only about the thing the seller named. When that
    is not in it, `elsewhere` names the topics that do have it, and a note says so."""
    about = " ".join(str(about or "").split())
    report = TOPICS[topic](company_id, about)
    if about and topic in _KNOWN_IN and (not report["found"] or report.get("close")):
        report["elsewhere"] = _elsewhere(company_id, topic, about)
        if report["elsewhere"]:
            titles = "和".join(f"「{pack()['topics'][t]['title']}」" for t in report["elsewhere"])
            report["notes"] = [f"「{_clip(about, 40)}」在{titles}里有。",
                               *(n for n in report["notes"] if n != SPELLING)]
    return report


def _elsewhere(company_id, topic, about, most=2):
    """The topics with something of exactly this name or number."""
    named, out = about.casefold().lstrip("@").strip(), []
    for other in _KNOWN_IN:
        if other == topic or len(out) >= most:
            continue
        try:
            items = TOPICS[other](company_id, about)["items"]
        except Exception:  # noqa: BLE001 — a hint must not cost the seller the answer
            log.exception("looking for a name in %s failed", other)
            continue
        if any(named in (i["name"].casefold().lstrip("@"),
                         *i["where"].casefold().split(" · ")) for i in items):
            out.append(other)
    return out


def failed(topic):
    """In the place of a report that could not be made."""
    return cut(_report(topic, "今天的要点暂时算不出来，请稍后刷新页面。", found=False, notes=[
        "其他功能不受影响：可以继续提问，也可以在「全部页面」里打开别的页面。"]), [])


def changes(before, after, notes=False):
    """What is different between two reports on one topic, in sentences. [] for nothing, and
    when there was nothing to compare with. `notes` adds what has become missing or urgent, for
    a topic whose report is not shown: a product that can no longer pay for ads takes its
    searches off the list, and the reason is the thing to act on."""
    if not before["found"] or not after["found"]:
        return []
    most, was, now = pack()["rules"]["file_names"], before["state"], after["state"]

    def names(rows):
        return "、".join(rows[:most]) + (f" 等 {len(rows)} 个" if len(rows) > most else "")

    new = [f"{_clip(n, 40)}（{verdict}）" for k, (n, verdict) in now.items() if k not in was]
    gone = [_clip(n, 40) for k, (n, _v) in was.items() if k not in now]
    other = [f"{_clip(n, 40)}（{was[k][1]} → {verdict}）" for k, (n, verdict) in now.items()
             if k in was and was[k][1] != verdict]
    more, less, changed = ("新增 {} 个商品", "少了 {} 个商品", "{} 个商品变了") if (
        after["topic"] == "costs") else (
        "新增 {} 个要处理的", "{} 个不在要处理的清单里了", "{} 个判断变了")
    return [f"{words.format(len(rows))}：{names(rows)}。" for words, rows in (
        (more, new), (changed, other), (less, gone)) if rows] + [
        n for n in after["notes"] if notes and n not in before["notes"]]


def cut(report, items):
    """A topic as it is stored and shown: these things, and how many more there are."""
    shown = {k: v for k, v in report.items() if k not in ("state", "close", "elsewhere")}
    return {**shown, "items": list(items), "more": report["total"] - len(items)}


def short(report, most):
    """The app's own choice: the first things of its own order."""
    return cut(report, report["items"][:most])
