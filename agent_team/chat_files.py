"""
chat_files.py — 聊天 (/chat): files dropped into the chat.

The app tells by its column names what a file is, reads it with the strict reader of its own page,
and says what it held and what that changed. No model takes part, no key is needed and nothing
leaves the install. The files are read in memory; only their rows are kept.

  recognise   the product cost sheet, Amazon's ad, traffic and search query reports and TikTok
              Shop's affiliate orders are read here; finance exports, photos and the files of
              发现新品 by chat_work. Buyers' reviews are named and their page is linked. Anything
              else is refused.
  ask         what a file does not say (its currency, its dates, its product) only the seller
              knows, and a cost sheet that would change saved figures shows them first. One
              question at a time. Nothing is stored before the last answer: the page keeps the
              files and sends them again with the answers.
  store       all reports and the cost sheet of one drop, or none of them. Then the steps of
              chat_work, each on its own: what one of them refuses is said in the answer.
  compare     the reports of chat_facts before and after.
"""
import hashlib
import os

from sqlalchemy.exc import IntegrityError

from . import (acq_actions, acq_costs, acq_imports, acq_listing, chat_facts, chat_work,
               disc_ideas, disc_market, disc_trends, file_pickup)
from .acq_costs import ProductError
from .acq_imports import (AMAZON, ORDERS, SOURCE_ADS, SOURCE_PRODUCTS, SOURCE_QUERIES, TIKTOK,
                          TRAFFIC)
from .chat_work import FINANCE, NICHE, PHOTO, RISING, TREND, YES, Question
from .db import session_scope

FILE = "file"                           # the kind of answer
COSTS = "costs"
LABELS = {COSTS: "产品成本表", **acq_imports.KIND_LABELS, **acq_imports.PERIOD_LABELS,
          ORDERS: acq_imports.ORDERS_LABEL}
# The topic a file is about, and the others whose verdicts it can move.
FEEDS = {COSTS: ("costs", "ads", "buyers", "creators"), SOURCE_ADS: ("ads",),
         SOURCE_PRODUCTS: ("ads",), TRAFFIC: ("buyers", "ads"), SOURCE_QUERIES: ("buyers",),
         ORDERS: ("creators",)}
PICTURES = (".jpg", ".jpeg", ".png", ".webp", ".heic")
PEEK = 60                               # lines that tell what a file is


# ---------------------------------------------------------------------------
# What a file is
# ---------------------------------------------------------------------------
def _recognise(company_id, name, raw):
    """What a file is, as {kind} and what its reader needs. {elsewhere: (topic, what it is)}
    for one that another page reads. Raises ProductError for anything else."""
    ext = os.path.splitext(name)[1].lower()
    if ext in PICTURES:
        return {"kind": PHOTO}
    if ext not in file_pickup.EXTENSIONS:
        raise ProductError("聊天里只能读 Excel 或 CSV 表格，和商品照片。")
    lines = [] if ext == ".xls" else acq_costs.read_rows(raw, name, PEEK)
    kind = acq_imports.recognise(lines) or (COSTS if acq_costs.recognise(lines) else None)
    if kind:
        return {"kind": kind}
    if disc_market.recognise(lines):
        return {"kind": NICHE}
    found = file_pickup.inspect(company_id, name, raw)
    words = file_pickup.in_words(company_id, found)
    if words:
        return {"kind": FINANCE, "found": found, "words": words}
    if disc_trends.recognise(lines, name):
        return {"kind": TREND}
    if disc_ideas.recognise(lines):
        return {"kind": RISING}
    if acq_listing.recognise(lines):
        return {"elsewhere": ("titles", "买家评论")}
    if ext == ".xls":
        raise ProductError("这是旧版 Excel 文件，请另存为 .xlsx 再传。")
    raise ProductError("认不出这份文件。聊天里可以读：" + "、".join(
        [*LABELS.values(), *chat_work.LABELS.values()]) + "。")


# ---------------------------------------------------------------------------
# What a file does not say
# ---------------------------------------------------------------------------
def _span(start, end):
    return f"{start} 到 {end}"


def _key(missing, file):
    """What an answer is called: files of one kind share their currency, the dates and the
    product belong to one file."""
    return f"{missing}:{file['at'] if missing != 'currency' else 'orders' if file['kind'] == ORDERS else 'ads'}"


def _ask(company_id, missing, file, files, answers):
    """The question about what `file` does not say."""
    key, kind, name = _key(missing, file), file["kind"], file["name"]
    if missing == "currency":
        platform = TIKTOK if kind == ORDERS else AMAZON
        used = [p["currency"] for p in acq_costs.list_products(company_id)
                if p["platform"] == platform and p["currency"]]
        names = [f["name"] for f in files if _key(missing, f) == key]
        return Question(key, f"「{'、'.join(names)}」里没有写币种。里面的金额是哪种货币？", [
            (c, c) for c in dict.fromkeys([*used, *acq_costs.sheet_pack()["currencies"]])])
    if missing == "product":
        products = {p["product_id"]: p["name"] or p["product_id"]
                    for p in acq_costs.list_products(company_id) if p["platform"] == AMAZON}
        if not products:
            raise ProductError("文件里没有写是哪个商品。请先在「产品成本表」里加上这个商品，再传一次。")
        return Question(key, f"「{name}」里没有写是哪个商品。它是哪一个的报告？", products.items())
    # The dates the traffic page asks for, or those it has when it asks for none. Two traffic
    # reports of one drop are never of the same dates.
    page = acq_actions.diagnosis(company_id)
    had = [p for p in (page["now"], page["was"]) if p]
    periods = page["wanted"] + (had if kind == SOURCE_QUERIES or not page["wanted"] else [])
    taken = {answers.get(_key(missing, f)) for f in files if f["kind"] == kind == TRAFFIC}
    spans = dict.fromkeys((p["from"], p["to"]) for p in periods)
    return Question(key, f"「{name}」里没有写日期。你下载时选的是哪一段？选错的话，对比就会出错。",
                    [(f"{a}/{b}", _span(a, b)) for a, b in spans if f"{a}/{b}" not in taken],
                    dates=True)


# ---------------------------------------------------------------------------
# Reading, storing, comparing
# ---------------------------------------------------------------------------
def _read(file, answers):
    """What the file holds, by the reader of its page. A cost sheet is read while it is stored,
    because blank cells keep what is saved."""
    kind, raw, name = (file[k] for k in ("kind", "raw", "name"))

    def said(missing):
        return answers.get(_key(missing, file), "")

    if kind in (SOURCE_ADS, SOURCE_PRODUCTS):
        return {**acq_imports.read_report(raw, name, said("currency")),
                "saved_on": file["saved_on"]}
    if kind == ORDERS:
        return acq_imports.read_creator_orders(raw, name, said("currency"))
    if kind == COSTS:
        return None
    period = said("period")
    return acq_imports.read_period_report(
        raw, name, acq_imports.read_period(*(period.split("/") + [""])[:2]) if period else None,
        said("product"))


def _line(files, text):
    return {"label": LABELS[files[0]["kind"]], "names": [f["name"] for f in files], "text": text}


def _store(session, company_id, files, answers, rules):
    """Keep everything in one transaction. Returns what each file held, for the page."""
    out, of = [], lambda *kinds: [f for f in files if f["kind"] in kinds]
    for f in of(COSTS):
        got = acq_costs.save_products(session, company_id, f["raw"], f["name"])
        if got["changes"] and answers.get(COSTS) != YES:
            most = rules["rules"]["file_changes"]
            more = len(got["changes"]) - most
            raise Question(COSTS, f"「{f['name']}」会改动产品成本表里已有的 {len(got['changes'])} 个数。要更新吗？",
                           [(YES, "更新")], lines=[*got["changes"][:most], *(
                               [f"还有 {more} 处没有列出。"] if more > 0 else [])])
        ignored = got["ignored_columns"]
        out.append(_line([f], f"新增 {got['added']} 个商品，更新 {got['updated']} 个。" + (
            f"没有用到的列：{'、'.join(ignored)}。" if ignored else "")))
    ads = of(SOURCE_ADS, SOURCE_PRODUCTS)
    acq_imports.save_reports(session, company_id, [f["read"] for f in ads])
    out += [_line([f], f"{len(f['read']['rows']):,} 行，{_span(f['read']['date_from'], f['read']['date_to'])}。" + (
        "" if f["read"]["kept"] else "这些日子已经有更新的数据，所以没有改动。")) for f in ads]
    totals = of(TRAFFIC, SOURCE_QUERIES)
    acq_imports.save_period_reports(session, company_id, [f["read"] for f in totals])
    for f in totals:
        r = f["read"]
        held = f"{len(r['rows']):,} 个商品" if f["kind"] == TRAFFIC else \
            f"{r['product_id']} 的 {len(r['rows']):,} 个搜索词"
        out.append(_line([f], f"{held}，{_span(r['date_from'], r['date_to'])}。"))
    orders = of(ORDERS)
    if orders:
        got = acq_imports.save_creator_orders(session, company_id, [
            f["read"] for f in orders])
        out.append(_line(orders, f"{got['creators']:,} 个达人的 {got['orders']:,} 个订单，"
                         f"{_span(got['date_from'], got['date_to'])}。" + (
                             f"没有付款的 {got['unpaid']} 个订单没有算。" if got["unpaid"] else "")
                         + ("" if got["kept"] else "这些订单已经有更新的数据，所以没有改动。")))
    return out


def _sorted_out(company_id, uploads):
    """(files to read, files that are not). Raises ProductError when one is neither."""
    files, others, problems, seen = [], [], [], {}
    topics = chat_facts.pack()["topics"]
    for at, (name, raw, saved_on) in enumerate(uploads):
        digest = hashlib.sha256(raw).hexdigest()
        if digest in seen:
            others.append({"name": name, "text": f"和「{seen[digest]}」的内容一样，只算一次。",
                           "link": None})
            continue
        seen[digest] = name
        try:
            what = _recognise(company_id, name, raw)
        except ProductError as e:
            problems += [f"{name}：{m}" for m in e.messages]
            continue
        if "kind" in what:
            files.append({"at": at, "name": name, "raw": raw, "saved_on": saved_on, **what})
        else:
            topic, words = what["elsewhere"]
            href, label = topics[topic]["link"]
            others.append({"name": name, "text": f"这是{words}，要在它的页面里上传，所以没有读。",
                           "link": {"href": href, "label": label}})
    sheets = [f["name"] for f in files if f["kind"] == COSTS]
    if len(sheets) > 1:
        problems.append(f"一次只能传一份产品成本表，现在有 {len(sheets)} 份：{'、'.join(sheets)}。")
    if problems:
        raise ProductError(problems + (["所有文件都没有保存。"] if len(uploads) > 1 else []))
    return files, others


def _reports(company_id, topics):
    return {t: chat_facts.look(company_id, t) for t in topics}


def _worked(step):
    """(the page's line about one step, what it refused, the thing it was about)."""
    try:
        got = step.run()
    except ProductError as e:
        return None, [("、".join(step.names), f"没有保存。{''.join(e.messages)}")], ""
    line = {"label": step.label, "names": step.names, "text": got["text"], "link": got["link"]}
    return line if got["text"] else None, got["refused"], got["about"]


def take(company_id, uploads, answers, account_id=None):
    """Read `uploads`, [(name, bytes, the day it was saved or None)], and store them. `answers`
    are the seller's own to earlier questions. Returns the answer for the chat; raises Question
    or ProductError, and then nothing was stored."""
    rules = chat_facts.pack()
    everything, others = _sorted_out(company_id, uploads)
    files = [f for f in everything if f["kind"] in LABELS]
    problems, asking = [], None
    for f in files:
        try:
            f["read"] = _read(f, answers)
        except ProductError as e:
            if e.missing:
                asking = asking or (e.missing, f)
            else:
                problems += [f"{f['name']}：{m}" if len(uploads) > 1 else m for m in e.messages]
    if problems:                        # the seller has to download again: do not ask first
        most = acq_costs.MAX_ERRORS
        raise ProductError(problems[:most] + (
            [f"还有 {len(problems) - most} 处问题没有列出。"] if len(problems) > most else []))
    if asking:
        raise _ask(company_id, *asking, files, answers)
    steps, waiting = chat_work.prepare(company_id, account_id, [
        f for f in everything if f["kind"] not in LABELS], answers)
    others += waiting

    kinds = [f["kind"] for f in files]
    main = list(dict.fromkeys(FEEDS[k][0] for k in kinds))
    moved = list(dict.fromkeys([*main, *(t for k in kinds for t in FEEDS[k]),
                                *(s.topic for s in steps if s.compared)]))
    before = _reports(company_id, moved)
    held = []
    if files:
        try:
            with session_scope() as session:
                held = _store(session, company_id, files, answers, rules)
        except IntegrityError as e:
            raise ProductError("另一份报告正在保存，请稍后再上传。", 409) from e
    shown = {(t, ""): None for t in main}                       # (topic, the thing it is about)
    for step in steps:
        line, refused, about = _worked(step)
        others += [{"name": name, "text": text, "link": None} for name, text in refused]
        if line:
            held.append(line)
            shown[step.topic, about] = None
    after, changes = _reports(company_id, moved), []
    named = {t for t, _about in shown}
    for t in moved:
        lines = chat_facts.changes(before[t], after[t], notes=t not in named)
        if lines or (t in named and before[t]["found"]):
            changes.append(f"{after[t]['title']}：{''.join(lines) or '没有变化。'}")
    return {"kind": FILE, "said": None, "note": "", "read": held, "others": others,
            "changes": changes, "topics": [chat_facts.short(
                chat_facts.look(company_id, t, about) if about or t not in after else after[t],
                rules["rules"]["shown"]) for t, about in shown]}
