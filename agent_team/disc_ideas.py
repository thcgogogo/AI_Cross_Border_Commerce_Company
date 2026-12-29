"""
disc_ideas.py — 发现新品: 找点子, products that Americans search for more and more (step 3 of the
feature).

The seller picks a category, downloads Google's rising searches of the past 12 months for
Google Shopping in the US, and uploads the file or pastes the list. One list per category is
kept in an `acq_drafts` row of kind "ideas" (acq_drafts has the states, the claim for one run
and the cost):

    facts_json   {category, words: [{word, growth}], left_out, until, fixed: {word: kind}}
    body         what the model made of it: {kinds: {word: kind}, invented}

Sorting is the only model call of 发现新品 and runs after a click. disc_ideas_engine holds its
answer to the list, and the seller's own answer (`fixed`) always wins, also in the next list of
that category. The seller can sort by hand without any model.

The strongest product words are then looked up in Google Trends, and 需求走势 (disc_trends)
judges them. A word goes to the 候选清单 or is hidden, only when the seller says so. Rules,
categories and column names are in acquisition_packs/discover_ideas.yaml.
"""
import csv
import logging
import re
from datetime import date, datetime

from . import acq_costs, acq_drafts, acq_writer, disc_candidates, disc_trends, metrics_store
from . import disc_ideas_engine as engine
from .acq_costs import PackError, ProductError, as_text
from .db import session_scope
from .models import (ACQ_DRAFT_SAVED, ACQ_DRAFT_WRITING, DISC_IDEAS, DISC_REJECTED,
                     DISC_SOURCE_TRENDS, AcqDraft, DiscCandidate, Run)

log = logging.getLogger(__name__)

PACK = "discover_ideas"
MAX_ROWS = 1_000
PASTE = "也可以把列表粘贴到下面。"
# searched_with_rising-searches_queries_US_20250213-1124_20260213-1124.csv
_NAMED = re.compile(r"_([A-Za-z]+(?:-[A-Za-z0-9]+)*)_(\d{8})-\d{4}_(\d{8})-\d{4}")
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def pack():
    out = acq_costs.need(acq_costs.load_yaml(PACK), PACK, (
        "link", "columns", "topics", "rising", "breakout", "breakout_pct", "rules", "categories"))
    acq_costs.need(out["columns"], PACK, ("word", "growth"))
    acq_costs.need(out["rules"], PACK, ("max_words", "period_days", "strongest",
                                        "stuck_minutes"))
    return out


def validate_pack():
    """Called at boot, so a broken file stops the start instead of a seller's page."""
    rules = pack()
    if not str(rules["link"]).startswith("https://trends.google.com/"):
        raise PackError(f"{PACK}.yaml: the link must open Google Trends")
    ids = [c[0] for c in rules["categories"]]
    if not ids or len(set(ids)) != len(ids) or not all(isinstance(i, int) for i in ids):
        raise PackError(f"{PACK}.yaml: every category needs its own number")


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------
def _word(text):
    """A search as the 候选清单 keeps it: one line, no commas, small letters."""
    return re.sub(r"\s+", " ", re.sub(r"[,，;；、]", " ", as_text(text))).strip().lower()


def _growth(text, rules):
    return engine.growth(as_text(text), rules["breakout"], rules["breakout_pct"])


def _in_us(country):
    home = disc_trends.pack()
    return country.strip() in (home["country"], *home["country_names"])


def _check_period(start, end, rules):
    low, high = rules["rules"]["period_days"]
    if not low <= (end - start).days <= high:
        raise ProductError("这份列表看的不是过去 12 个月。请选「过去 12 个月」再下载，"
                           "不然应季商品会被当成一直在涨。")
    return end


def _period(text, rules):
    """The last day of "7/21/23 - 7/21/24" or "2025/12/30 - 2026/12/30", in any order of day,
    month and year that makes about 12 months."""
    parts, failed = [int(n) for n in re.findall(r"\d+", text)], None
    for order in ((0, 1, 2), (2, 0, 1), (2, 1, 0)) if len(parts) == 6 else ():
        try:
            start, end = (date(p[order[0]] + (2000 if p[order[0]] < 100 else 0), p[order[1]],
                               p[order[2]]) for p in (parts[:3], parts[3:]))
            return _check_period(start, end, rules)
        except (ValueError, ProductError) as e:
            failed = e if isinstance(e, ProductError) else failed
    raise failed or ProductError("看不出这份列表是哪段时间的。请选「过去 12 个月」再下载。" + PASTE)


def recognise(lines):
    """Whether these first lines of a file are a list of rising searches."""
    rules = pack()
    first = [as_text(line[0]).lower() for line in lines if line]
    return bool(first) and (first[0] in (rules["columns"]["word"], rules["topics"])
                            or rules["rising"].lower() in first)


def _new_layout(lines, filename, rules):
    """(rows of [word, growth, line number], last day) of the new page's file."""
    header = [as_text(c).lower() for c in lines[0]]
    if header[0] == rules["topics"]:
        raise ProductError("这是「主题」的列表。请下载「热度上升的查询」。")
    if rules["columns"]["growth"] not in header:
        raise ProductError(f"文件里没有「{rules['columns']['growth']}」这一列。" + PASTE)
    named, at = _NAMED.search(filename or ""), header.index(rules["columns"]["growth"])
    if not named:
        raise ProductError("看不出这份文件是哪个国家的。请不要改文件名，直接上传 Google 给的文件。" + PASTE)
    if not _in_us(named[1].upper()):
        raise ProductError(f"这份文件的地区是「{named[1]}」。请在 Google Trends 里选「美国」再下载。")
    try:
        start, end = (datetime.strptime(d, "%Y%m%d").date() for d in named.groups()[1:])
    except ValueError:
        raise ProductError("文件名里的日期看不懂。请不要改文件名，直接上传 Google 给的文件。") from None
    return ([(line[0], line[at] if at < len(line) else "", n)
             for n, line in enumerate(lines[1:], start=2)], _check_period(start, end, rules))


def _classic_layout(lines, filename, rules):
    """The same of the classic page's file, which has both lists; only RISING counts."""
    if "relatedentities" in (filename or "").lower():
        raise ProductError("这是「主题」的列表。请下载「搜索查询」。")
    at = next(n for n, line in enumerate(lines) if line and as_text(line[0]) == rules["rising"])
    about = re.search(r"[（(]([^（）()]+)[,，]([^,，（）()]+)[)）]", " ".join(
        ",".join(map(as_text, line)) for line in lines[:min(at, 4)]))
    if not about:
        raise ProductError("看不出这份列表是哪个国家、哪段时间的。" + PASTE)
    if not _in_us(about[2]):
        raise ProductError(f"这份文件的地区是「{about[2].strip()}」。请在 Google Trends 里选「美国」再下载。")
    return ([(line[0], line[1] if len(line) > 1 else "", n) for n, line in
             enumerate(lines[at + 1:], start=at + 2) if line], _period(about[1], rules))


def read_file(raw, filename, rules):
    """The words of one file: ([{word, growth}], how many were left out, last day)."""
    lines = acq_costs.read_rows(raw, filename, MAX_ROWS)
    first = as_text(lines[0][0]).lower() if lines and lines[0] else ""
    if first in (rules["columns"]["word"], rules["topics"]):
        rows, until = _new_layout(lines, filename, rules)
    elif any(line and as_text(line[0]) == rules["rising"] for line in lines):
        rows, until = _classic_layout(lines, filename, rules)
    else:
        raise ProductError("认不出这份文件。请上传 Google Trends 里「热度上升的搜索」下载的文件。" + PASTE)
    found = []
    for word, text, n in rows:
        if not as_text(word) and not as_text(text):
            continue
        pct = _growth(text, rules)
        if pct is None:
            raise ProductError(f"第 {n} 行的涨幅看不懂：{as_text(text)[:20] or '（空）'}")
        found.append((_word(word), pct))
    return (*_keep(found, rules), until)


def read_paste(text, rules):
    """The same of a list copied off the page: one search per line, its growth behind it or on
    the line below. Ranks, figures and Chinese labels in between are passed over."""
    marks = "|".join(re.escape(b) for b in rules["breakout"])
    behind = re.compile(rf"(.+?)[\s,，:：]+([+＋\-−]?\s?\d[\d,.]*\s?[%％]|{marks})", re.I)
    found = []
    for line in as_text(text).replace("\r", "\n").split("\n"):
        for cell in next(csv.reader([line])) if line.startswith('"') else line.split("\t"):
            cell = re.sub(r"^\d+[.、)]\s+", "", " ".join(cell.split()))
            pct = _growth(cell, rules)
            if pct is not None:
                if found and found[-1][1] is None:
                    found[-1] = (found[-1][0], pct)
                continue
            split = behind.fullmatch(cell)
            word = _word(split[1] if split else cell)
            if re.search("[a-z]", word) and not _CJK.search(word) and word not in (
                    *rules["columns"].values(), "search interest", "top", "rising"):
                found.append((word, _growth(split[2], rules) if split else None))
    return _keep(found, rules)


def _keep(found, rules):
    """Rising English searches, each one once: ([{word, growth}], how many were left out)."""
    longest, kept = disc_candidates.pack()["word_chars"], {}
    for word, pct in found:
        if (re.search("[a-z]", word) and not _CJK.search(word) and len(word) <= longest
                and (pct is None or pct > 0)):
            kept.setdefault(word, pct)
    if not kept:
        raise ProductError("没有读到在涨的英文搜索词。粘贴时每行写一个词，后面可以带涨幅，"
                           "例如 portable blender +250%。")
    if len(kept) > rules["rules"]["max_words"]:
        raise ProductError(f"一次最多 {rules['rules']['max_words']} 个词，这里有 {len(kept)} 个。")
    return [{"word": w, "growth": g} for w, g in kept.items()], len(found) - len(kept)


# ---------------------------------------------------------------------------
# Keeping
# ---------------------------------------------------------------------------
def _rows(session, company_id):
    return (session.query(AcqDraft).filter_by(company_id=company_id, kind=DISC_IDEAS)
            .order_by(AcqDraft.id.desc()))


def _row(session, company_id, list_id):
    row = _rows(session, company_id).filter_by(id=list_id).one_or_none()
    if row is None:
        raise ProductError("这份列表已经不在了，请刷新页面。", 404)
    return row


def _state(row, rules):
    now, error = acq_drafts.state(row, rules["rules"]["stuck_minutes"])
    return now, ("上次没有分完，程序中途停了。请再试一次。" if error == acq_drafts.INTERRUPTED
                 else error)


def _kinds(facts, body):
    return {**((body or {}).get("kinds") or {}), **facts["fixed"]}


def _products(facts, body):
    kinds = _kinds(facts, body)
    return [w["word"] for w in facts["words"] if kinds.get(w["word"]) == engine.PRODUCT]


def save_list(company_id, category, file=None, text=""):
    """Keep the list of one category, given as (name, bytes) or pasted. It replaces the one
    before; the seller's own answers stay. Returns its id."""
    rules = pack()
    category = next((c for c, _name in rules["categories"] if str(c) == as_text(category)), None)
    if category is None:
        raise ProductError("请先选一个类目。")
    if file:
        words, left_out, until = read_file(file[1], file[0], rules)
    else:
        (words, left_out), until = read_paste(text, rules), None
    now, listed = datetime.utcnow(), {w["word"] for w in words}
    with session_scope() as session:
        row = next((r for r in _rows(session, company_id)
                    if acq_drafts.read(r.facts_json)["category"] == category), None)
        if row is None:
            row = AcqDraft(company_id=company_id, kind=DISC_IDEAS, created_at=now,
                           platform=disc_candidates.pack()["platform"])
            session.add(row)
            fixed = {}
        else:
            if _state(row, rules)[0] == ACQ_DRAFT_WRITING:
                raise ProductError("这个类目正在分类，请等分完再换列表。", 409)
            fixed = acq_drafts.read(row.facts_json)["fixed"]
        row.facts_json = acq_drafts.write({
            "category": category, "words": words, "left_out": left_out,
            "until": until and until.isoformat(),
            "fixed": {w: k for w, k in fixed.items() if w in listed}})
        row.body = row.edited_body = row.audit_warning = row.run_id = None
        row.state, row.updated_at = ACQ_DRAFT_SAVED, now
        session.flush()
        return row.id


def delete(company_id, list_id):
    with session_scope() as session:
        session.delete(_row(session, company_id, list_id))


# ---------------------------------------------------------------------------
# Sorting, the one model call
# ---------------------------------------------------------------------------
def begin(company_id, list_id):
    """Claim the list for one run. Returns what `write` needs; the caller starts it in the
    background."""
    rules, name = pack(), acq_drafts.need_model(company_id, "分类")
    with session_scope() as session:
        facts = acq_drafts.read(_row(session, company_id, list_id).facts_json)
    if all(w["word"] in facts["fixed"] for w in facts["words"]):
        raise ProductError("这些词你都已经分好了，不用再分。")
    run_id = acq_drafts.claim(company_id, list_id, f"找点子分类 {_name(facts, rules)}",
                              rules["rules"]["stuck_minutes"], "已经在分类了，请等一会儿。")
    return {"list_id": list_id, "run_id": run_id, "model": name}


def write(list_id, run_id, model):
    """Sort the words and store the answer. Never raises: the page shows what went wrong."""
    (cost, tally), body, error = acq_drafts.meter(run_id), None, None
    try:
        with session_scope() as session:
            facts = acq_drafts.read(session.get(AcqDraft, list_id).facts_json)
        words = [w["word"] for w in facts["words"] if w["word"] not in facts["fixed"]]
        kinds, invented = acq_writer.sort_words(acq_writer.router(tally), model, words)
        body = {"kinds": kinds, "invented": invented}
    except acq_writer.WriterError as e:
        error = str(e)
    except Exception:  # noqa: BLE001 — a background job has nobody to raise to
        log.exception("sorting failed for run %s", run_id)
        error = "分类时出错了，请再试一次。"
    acq_drafts.finish(list_id, run_id, cost[0], body, error)


# ---------------------------------------------------------------------------
# What the seller decides
# ---------------------------------------------------------------------------
def settings(company_id):
    """{lead_weeks, branded}: what every idea is judged with and takes to the 候选清单."""
    kept = (metrics_store.get_profile(company_id).get("acquisition") or {}).get("ideas") or {}
    return {"lead_weeks": kept.get("lead_weeks"), "branded": kept.get("branded")}


def save_settings(company_id, data):
    problems, longest = [], disc_candidates.pack()["max_lead_weeks"]
    weeks = disc_candidates.figure("lead_weeks", data.get("lead_weeks"), problems)
    if weeks and weeks > longest:
        problems.append(f"多少周后能开卖不能超过 {longest} 周")
    if problems:
        raise ProductError(problems)
    kept = metrics_store.get_profile(company_id).get("acquisition") or {}
    metrics_store.merge_profile(company_id, {"acquisition": {**kept, "ideas": {
        "lead_weeks": weeks,
        "branded": {"yes": True, "no": False}.get(as_text(data.get("branded")))}}})
    with session_scope() as session:        # the forecasts the page shows from now on
        words = {w for row in _rows(session, company_id) for w in _products(
            acq_drafts.read(row.facts_json), acq_drafts.read(row.body))}
        disc_trends.remember(session, company_id, sorted(words), weeks)


def fix(company_id, list_id, word, kind):
    """The seller's own answer for one word."""
    if kind not in engine.KINDS:
        raise ProductError("请选择这个词是哪一类。")
    with session_scope() as session:
        row = _row(session, company_id, list_id)
        facts = acq_drafts.read(row.facts_json)
        if word not in {w["word"] for w in facts["words"]}:
            raise ProductError("列表里没有这个词，请刷新页面。", 404)
        if _state(row, pack())[0] == ACQ_DRAFT_WRITING:
            raise ProductError("正在分类，请等分完再改。", 409)
        facts["fixed"][word] = kind
        row.facts_json = acq_drafts.write(facts)


def import_trends(company_id, list_id, files):
    """Save Google Trends files, given as [(name, bytes)], for the products of one list."""
    with session_scope() as session:
        row = _row(session, company_id, list_id)
        words = _products(acq_drafts.read(row.facts_json), acq_drafts.read(row.body))
    if not words:
        raise ProductError("请先分类，再查商品词的走势。")
    return disc_trends.import_files(
        company_id, words, settings(company_id)["lead_weeks"], files,
        unknown="不是这份列表里的商品。请重新下载，或者先在「分类结果」里把它改成商品。")


def _listed(session, company_id, list_id, word):
    facts = acq_drafts.read(_row(session, company_id, list_id).facts_json)
    if word not in {w["word"] for w in facts["words"]}:
        raise ProductError("列表里没有这个词，请刷新页面。", 404)


def add(company_id, list_id, word):
    """Put a word on the 候选清单. Everything else about it is still to be filled in."""
    mine = settings(company_id)
    with session_scope() as session:
        _listed(session, company_id, list_id, word)
        if word in disc_candidates.listed_words(session, company_id):
            raise ProductError(f"「{word}」已经在候选清单里了。", 409)
    if mine["branded"] is None:
        raise ProductError("请先选「用自己的品牌卖吗」，再加入候选清单。")
    return disc_candidates.save(company_id, {
        "name": word, "words": word, "branded": "yes" if mine["branded"] else "no",
        "lead_weeks": mine["lead_weeks"]}, source=DISC_SOURCE_TRENDS)


def _hidden(session, company_id):
    return session.query(DiscCandidate).filter_by(company_id=company_id, state=DISC_REJECTED)


def hide(company_id, list_id, word):
    """不要: this word is not suggested again, in any list."""
    rules = disc_candidates.pack()
    with session_scope() as session:
        _listed(session, company_id, list_id, word)
        if not _hidden(session, company_id).filter_by(name=word).count():
            session.add(DiscCandidate(
                company_id=company_id, platform=rules["platform"], country=rules["country"],
                currency=rules["currency"], source=DISC_SOURCE_TRENDS, state=DISC_REJECTED,
                name=word, words=word, branded=False))      # `branded` says nothing here


def show(company_id, word):
    """Take 不要 back."""
    with session_scope() as session:
        _hidden(session, company_id).filter_by(name=word).delete(synchronize_session=False)


# ---------------------------------------------------------------------------
# For the page
# ---------------------------------------------------------------------------
def _name(facts, rules):
    return dict(rules["categories"]).get(facts["category"], str(facts["category"]))


def state(company_id, list_id):
    """Only whether a list is still being sorted, for the page to ask often."""
    with session_scope() as session:
        return _state(_row(session, company_id, list_id), pack())[0]


def _public(facts, body, rules, trends, mine, added, hidden):
    """One list: every word with its kind, the products grouped, and what to look up next."""
    kinds, words = _kinds(facts, body), []
    for w in engine.by_strength(facts["words"]):
        word, kind = w["word"], kinds.get(w["word"])
        out = {**w, "breakout": w["growth"] == rules["breakout_pct"], "kind": kind,
               "added": word in added, "hidden": word in hidden, "group": None, "trend": None}
        if kind == engine.PRODUCT and not out["hidden"]:
            out["trend"] = disc_trends.judge_word(trends, word, mine["lead_weeks"])
            out["group"] = engine.group(out["trend"])
            out["url"] = disc_trends.links([word], trends["rules"])[0]["url"]
        words.append(out)
    words.sort(key=lambda w: engine.order(w["trend"]) if w["group"] == engine.WORTH else (True, 0))
    look_up = [w["word"] for w in words if w["group"] == engine.WAITING and not w["added"]]
    return {"category": facts["category"], "name": _name(facts, rules), "until": facts["until"],
            "left_out": facts["left_out"], "words": words,
            "invented": (body or {}).get("invented", 0),
            "next": disc_trends.links(look_up[:rules["rules"]["strongest"]], trends["rules"])}


def payload(company_id):
    """Every list, the newest first, and what the page needs to make another."""
    rules, mine, lists = pack(), settings(company_id), []
    with session_scope() as session:
        rows = [(row, acq_drafts.read(row.facts_json), acq_drafts.read(row.body)) for row in
                sorted(_rows(session, company_id), key=lambda r: r.updated_at, reverse=True)]
        trends = disc_trends.load(session, company_id, sorted(
            {w for _row, facts, body in rows for w in _products(facts, body)}))
        added = disc_candidates.listed_words(session, company_id)
        hidden = {name for (name,) in _hidden(session, company_id).with_entities(
            DiscCandidate.name)}
        for row, facts, body in rows:
            now, error = _state(row, rules)
            run = session.get(Run, row.run_id) if row.run_id else None
            lists.append({**_public(facts, body, rules, trends, mine, added, hidden),
                          "id": row.id, "state": now, "error": error,
                          "cost": round(run.total_cost_yuan or 0, 2)
                          if run and run.status != "running" else None})
    return {"categories": [{"id": c, "name": name, "url": f"{rules['link']}{c}"}
                           for c, name in rules["categories"]],
            "kinds": list(engine.KINDS.items()), "groups": engine.GROUPS, "settings": mine, "lists": lists}
