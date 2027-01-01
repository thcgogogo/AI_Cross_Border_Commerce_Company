"""
acq_listing.py — 商品素材, Amazon: Listing 改进, from what the seller types in to the text they copy
into Amazon. studio.py has the list of products; the reports and the results it uses belong to
获客.

One product is worked on in one `acq_drafts` row, the newest of its kind; acq_drafts.py has
its states and runs the model. `used` is 已上线: the next save starts a new row.

Saving is free: it checks the current text against Amazon's rules and lists the searches that
bring orders but are missing from it. Two buttons call a model (acq_writer), and each cost is
kept with its run: 写新文案, which gives up to three titles to choose from, and 从资料里找事实,
which suggests product facts out of a supplier's text. A suggestion counts only once the seller
has ticked it, which puts it into the product facts. A product that is not on Amazon yet
(`fresh`) has no current text. Problems are worked out again on every request, so a fact added
later clears them at once.
"""
import hashlib
import json
import logging
import re
from datetime import datetime, timedelta

from . import (acq_actions, acq_costs, acq_diagnosis, acq_drafts, acq_imports, acq_writer,
               operator_items, studio)
from . import acq_amazon_engine as ads_engine
from . import acq_listing_engine as engine
from . import acq_traffic_engine as traffic
from .acq_costs import PackError, ProductError
from .acq_drafts import read as _read
from .acq_drafts import write as _write
from .acq_imports import AMAZON, SOURCE_QUERIES
from .db import session_scope
from .models import (ACQ_DRAFT_OPEN, ACQ_DRAFT_SAVED, ACQ_DRAFT_USED, ACQ_DRAFT_WRITING,
                     ACQ_LISTING, AcqDraft, Run)

MAX_REVIEWS, MAX_FACTS, MAX_OTHERS, MAX_LINES = 200, 40, 30, 10
SHOWN_TERMS = 20
RULES = ("title_chars", "highlights_chars", "title_symbols", "title_repeats", "bullet_symbols",
         "bullets_min", "bullets_max", "bullet_more_than", "bullet_fewer_than", "bullets_total",
         "quote_words", "quote_chars", "max_terms", "query_days", "stuck_minutes",
         "title_measure_symbols", "title_letters", "caps_letters", "lead_reviews",
         "supplier_chars", "fact_chars")
LISTING, SUPPLIER = "listing", "supplier"      # the two things a model does here
log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def pack():
    data = acq_costs.need(acq_costs.load_yaml("amazon_listing"), "amazon_listing", (
        "rules", "small_words", "phrases", "title_phrases", "claims", "claim_endings", "not_claims",
        "product_faults", "units", "number_words", "fact_numerals", "reviews"))
    acq_costs.need(data["rules"], "amazon_listing", RULES)
    acq_costs.need(data["reviews"], "amazon_listing", ("columns", "star_lines", "end_lines",
                                                       "drop_lines"))
    return data


def validate_pack():
    """Called at boot. YAML reads a bare `on` or `no` as true or false."""
    data = pack()
    lists = [data["small_words"], data["title_phrases"], data["not_claims"], data["product_faults"], *data["claims"],
             list(data["claim_endings"]), *data["claim_endings"].values(),
             *data["phrases"].values(), *data["units"].values(),
             *data["reviews"]["columns"].values(), data["reviews"]["end_lines"]]
    for words in lists:
        if not all(isinstance(w, str) and w for w in words):
            raise PackError(f"amazon_listing.yaml: every word must be text: {words}")
    try:
        for line in data["reviews"]["star_lines"] + data["reviews"]["drop_lines"]:
            re.compile(line)
    except re.error as e:
        raise PackError(f"amazon_listing.yaml: '{line}': {e}") from e


# ---------------------------------------------------------------------------
# The stored row
# ---------------------------------------------------------------------------
def _rows(session, company_id, product_id=None):
    """This company's listing rows, newest first."""
    found = session.query(AcqDraft).filter_by(company_id=company_id, platform=AMAZON,
                                              kind=ACQ_LISTING)
    if product_id is not None:
        found = found.filter_by(product_id=product_id)
    return found.order_by(AcqDraft.id.desc())


def _product(company_id, product_id):
    """What is known of a product: from the 产品成本表, else what was typed in on 商品素材."""
    name = studio.names(company_id, AMAZON).get(product_id)
    if name is None:
        raise ProductError("没有这个 Amazon 商品。", 404)
    return {"product_id": product_id, "currency": studio.CURRENCY,
            **acq_diagnosis.cost_products(company_id).get(product_id, {}), "name": name}


# ---------------------------------------------------------------------------
# What the seller types in
# ---------------------------------------------------------------------------
def _listing(form, problems):
    return {"title": acq_drafts.line(form.get("title"), "标题", 500, problems),
            "highlights": acq_drafts.line(form.get("highlights"), "商品亮点", 500, problems),
            "bullets": acq_drafts.lines(form.get("bullets"), "五点描述", MAX_LINES, 1000, problems)}


def recognise(lines):
    """Whether these first lines of a file name a review column."""
    names = {acq_costs._header(n) for n in pack()["reviews"]["columns"]["text"]}
    return any(names & {acq_costs._header(c) for c in header} for header in lines[:10])


def read_review_file(raw, filename, rules):
    """Reviews from a file with a review column. Other columns, such as the buyer's name, are
    not read."""
    names = {acq_costs._header(name): field for field, all_names in rules["columns"].items()
             for name in all_names}
    lines = acq_costs.read_rows(raw, filename)
    for at, header in enumerate(lines[:10]):
        index = {}
        for i, cell in enumerate(header):
            index.setdefault(names.get(acq_costs._header(cell)), i)
        if "text" in index:
            break
    else:
        raise ProductError("没有找到评论那一列。请把那一列的列名改成「评论」。")

    def cell(row, field):
        i = index.get(field)
        return row[i].strip() if i is not None and i < len(row) else ""

    out = []
    for row in lines[at + 1:]:
        stars = re.match(r"[1-5](?:\.\d)?", cell(row, "stars"))
        out.append({"text": f"{cell(row, 'title')} {cell(row, 'text')}".strip(),
                    "stars": float(stars[0]) if stars else None})
    return engine.tidy(out)


def save(company_id, product_id, form, file=None):
    """Store what the seller typed in: title, highlights, bullets and facts (one per line),
    fresh (not on Amazon yet: there is no current text), keyword (what buyers would search
    for), supplier (a supplier's text), others (other brands), reviews (added to the stored
    ones) and clear_reviews. `file` is (bytes, name) of a review file."""
    product, rules, problems = _product(company_id, product_id), pack(), []
    fresh = bool(form.get("fresh"))
    listing = _listing({} if fresh else form, problems)
    keyword = acq_drafts.line(form.get("keyword"), "买家会搜的词", 80, problems)
    supplier, most = form.get("supplier") or "", rules["rules"]["supplier_chars"]
    if len(supplier) > most:
        problems.append(f"供应商资料太长，最多 {most:,} 个字符。只粘贴讲商品本身的部分就够了。")
    else:                               # its patterns are slow on a text without an end
        supplier = engine.tidy_supplier(supplier)
    facts = acq_drafts.lines(form.get("facts"), "商品事实", MAX_FACTS, 300, problems)
    others = acq_drafts.lines(re.sub("[,，、]", "\n", form.get("others") or "").lower(),
                              "其他品牌", MAX_OTHERS, 60, problems)
    if not listing["title"] and not fresh:
        problems.append("请填写现在的标题。商品还没有上架的话，请勾选「还没有上架」。")
    if problems:
        raise ProductError(list(dict.fromkeys(problems)))
    new = engine.read_reviews(form.get("reviews"), rules)
    if file:
        new += read_review_file(*file, rules["reviews"])
        if not new:
            raise ProductError("这个文件里没有评论。")
    now = datetime.utcnow()
    with session_scope() as session:
        row = _rows(session, company_id, product_id).first()
        old = (_read(row.facts_json) if row else None) or {}
        if row and acq_drafts.state(row, rules["rules"]["stuck_minutes"])[0] == ACQ_DRAFT_WRITING:
            raise ProductError("正在写新文案，请等它写完再改。", 409)
        if row is None or row.state == ACQ_DRAFT_USED:
            row = AcqDraft(company_id=company_id, platform=AMAZON, product_id=product_id,
                           kind=ACQ_LISTING, state=ACQ_DRAFT_SAVED, created_at=now)
            session.add(row)
        kept = [] if form.get("clear_reviews") else old.get("reviews") or []
        reviews = engine.tidy(kept + new)
        row.facts_json = _write({
            "listing": listing, "facts": facts, "others": others,
            "reviews": reviews[:MAX_REVIEWS], "left_out": max(len(reviews) - MAX_REVIEWS, 0),
            "said": old.get("said"), "fresh": fresh, "keyword": keyword, "supplier": supplier,
            "found": old.get("found")})
        row.updated_at, row.audit_warning = now, None
        if row.state == ACQ_DRAFT_WRITING:              # it had been interrupted
            row.state = ACQ_DRAFT_OPEN if row.body else ACQ_DRAFT_SAVED
    return product


# ---------------------------------------------------------------------------
# Searches that bring orders
# ---------------------------------------------------------------------------
def _terms(company_id, product, rules):
    """[{term, ads, queries}]: the searches that brought this product orders, by source. The
    two reports count the same orders in different ways, so they are never added up."""
    ads_rules = acq_imports.ads_pack()["rules"]
    ads = ads_engine.sold_on(*acq_actions._reports(company_id, ads_rules), product["product_id"],
                             product["currency"], ads_rules)
    today, queries = operator_items.business_today(), {}
    reports = [r for r in acq_imports.period_reports(company_id)
               if r["kind"] == SOURCE_QUERIES and r["product_id"] == product["product_id"]]
    window = (today - timedelta(days=rules["query_days"]), today)
    for row in acq_diagnosis.search_rows(company_id, reports, window).get(
            product["product_id"], ()):
        if row["orders"]:
            queries[row["term"]] = row["orders"]
    return [{"term": t, "ads": ads.get(t), "queries": queries.get(t)} for t in {**ads, **queries}]


def _code():
    """What a search that is only a product number looks like."""
    return re.compile(acq_imports.ads_pack()["code_pattern"])


def _coverage(terms, listing, rules, others):
    return engine.coverage(terms, "\n".join([listing["title"], listing["highlights"],
                                             *listing["bullets"]]), rules, others=others,
                           code=_code())


def _others(content):
    """Brands that must stay out: the seller's list, and what the model found unless the
    seller uses the word in the product facts."""
    found, facts = (content.get("said") or {}).get("brands", []), "\n".join(content["facts"])
    return content["others"] + [b for b in found
                                if not ads_engine.is_brand(engine.plain(facts), [b])]


def _digest(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------
def begin(company_id, product_id, task=LISTING):
    """Claim the product's row for one run: to write a listing, or to find facts in the
    supplier's text. Returns what `write` needs; the caller starts it in the background."""
    _product(company_id, product_id)
    name = acq_drafts.need_model(company_id, "从资料里找事实" if task == SUPPLIER else "写文案")
    with session_scope() as session:
        row = _rows(session, company_id, product_id).first()
        content = _read(row.facts_json) if row else None
        if not content or row.state == ACQ_DRAFT_USED:
            raise ProductError("请先填写现在的文案和商品事实。")
        if task == SUPPLIER and not content.get("supplier"):
            raise ProductError("请先粘贴供应商资料。")
        if task == LISTING and not content["facts"]:
            raise ProductError("请至少写一条商品事实。新文案里的数字和说法只能来自这里。")
        draft_id = row.id
    title = "供应商资料" if task == SUPPLIER else "Listing 改进"
    run_id = acq_drafts.claim(company_id, draft_id, f"{title} {product_id}",
                              pack()["rules"]["stuck_minutes"])
    return {"company_id": company_id, "product_id": product_id, "draft_id": draft_id,
            "run_id": run_id, "model": name, "task": task}


def write(company_id, product_id, draft_id, run_id, model, task=LISTING):
    """Do what `begin` claimed the row for. Never raises: the page shows what went wrong."""
    if task == SUPPLIER:
        _find_facts(draft_id, run_id, model)
    else:
        _write_listing(company_id, product_id, draft_id, run_id, model)


def _find_facts(draft_id, run_id, model):
    """Ask what the supplier's text says about the product. The page checks the answer against
    the text on every request; nothing becomes a product fact here."""
    (cost, tally), found, error = acq_drafts.meter(run_id), None, None
    try:
        with session_scope() as session:
            text = _read(session.get(AcqDraft, draft_id).facts_json)["supplier"]
        found = {"facts": acq_writer.read_supplier(acq_writer.router(tally), model, text),
                 "read_from": _digest(text), "run_id": run_id}
    except acq_writer.WriterError as e:
        error = str(e)
    except Exception:  # noqa: BLE001 — a background job has nobody to raise to
        log.exception("reading a supplier's text failed for run %s", run_id)
        error = "读资料时出错了，请再试一次。"
    acq_drafts.finish(draft_id, run_id, cost[0], None, error, {"found": found} if found else None)


def _write_listing(company_id, product_id, draft_id, run_id, model):
    """Draft a listing and store it."""
    (cost, tally), said, draft, error = acq_drafts.meter(run_id), None, None, None
    try:
        rules, product = pack(), _product(company_id, product_id)
        with session_scope() as session:
            content = _read(session.get(AcqDraft, draft_id).facts_json)
        listing, own = content["listing"], acq_actions.brand_words(company_id)
        terms = _terms(company_id, product, rules["rules"])
        most, llm = rules["rules"]["max_terms"], acq_writer.router(tally)
        asked = _coverage(terms, listing, rules, content["others"])["missing"][:2 * most]
        read_from = _digest(content["reviews"], [t["term"] for t in asked], own)
        said = content.get("said")
        if not said or said["read_from"] != read_from:
            said = {"praise": [], "text": [], "product": [], "invented": 0, "brands": []}
            if content["reviews"] or asked:
                said = acq_writer.read_reviews(llm, model, content["reviews"], asked, rules)
            said["brands"] = engine.real_brands(
                said["brands"], [t["term"] for t in asked] + [r["text"] for r in
                                                              content["reviews"]],
                " ".join([listing["title"], listing["highlights"], *listing["bullets"]]), own)
            said.update(read_from=read_from, reviews=_digest(content["reviews"]))
        others = _others({**content, "said": said})
        missing = _coverage(terms, listing, rules, others)["missing"][:most]
        leads = engine.leads(terms, said["praise"], content.get("keyword") or "",
                             content["facts"], rules, others=others, own=own, code=_code())
        draft = acq_writer.write_listing(llm, model, listing, content["facts"], missing, said,
                                         rules, others=others, own=own, leads=leads,
                                         product=product["name"])
        draft["run_id"] = run_id
    except acq_writer.WriterError as e:
        error = str(e)
    except Exception:  # noqa: BLE001 — a background job has nobody to raise to
        log.exception("listing draft failed for run %s", run_id)
        error = "写文案时出错了，请再试一次。"
    acq_drafts.finish(draft_id, run_id, cost[0], draft, error,
                      {"said": said} if said and said.get("read_from") else None)


# ---------------------------------------------------------------------------
# The seller's own changes
# ---------------------------------------------------------------------------
def _open_draft(session, company_id, product_id):
    row = _rows(session, company_id, product_id).first()
    if row is None or row.state != ACQ_DRAFT_OPEN or not row.body:
        raise ProductError("现在没有可以修改的新文案，请刷新页面。", 409)
    return row


def edit(company_id, product_id, form):
    """Keep the seller's version of the draft. The model's own stays in `body`."""
    problems = []
    text = _listing(form, problems)
    if not text["title"] or not text["bullets"]:
        problems.append("标题和五点描述不能是空的。")
    if problems:
        raise ProductError(list(dict.fromkeys(problems)))
    with session_scope() as session:
        row = _open_draft(session, company_id, product_id)
        row.edited_body, row.updated_at = _write(text), datetime.utcnow()


def go_live(company_id, product_id):
    """已上线: the seller has put the text in Amazon. 效果追踪 follows it from today."""
    product = _product(company_id, product_id)
    if studio.no_id(product_id):
        raise ProductError("商品上架以后就有 ASIN 了。请先在页面上方的「商品」里填上 ASIN，"
                           "再点「已上线」。这样「效果追踪」才能找到它。")
    with session_scope() as session:
        draft_id = _open_draft(session, company_id, product_id).id
    action = acq_actions.listing_action(company_id, product, draft_id)
    with session_scope() as session:
        done = session.query(AcqDraft).filter_by(id=draft_id, state=ACQ_DRAFT_OPEN).update(
            {"state": ACQ_DRAFT_USED, "used_at": datetime.utcnow()})
        if not done:
            raise ProductError("刚刚已经处理过了，请刷新页面。", 409)
        session.add(action)


def delete(company_id, product_id):
    """Forget everything typed in and drafted for a product, reviews included. What went live
    stays in 效果追踪."""
    with session_scope() as session:
        return _rows(session, company_id, product_id).order_by(None).delete(
            synchronize_session=False)


# ---------------------------------------------------------------------------
# For the page
# ---------------------------------------------------------------------------
def reviews(company_id, product_id):
    """The stored reviews of a product as plain texts. Strangers wrote them."""
    with session_scope() as session:
        row = _rows(session, company_id, product_id).first()
        return [r["text"] for r in ((_read(row.facts_json) if row else None) or {}).get("reviews") or []]


def state(company_id, product_id):
    """Only whether a draft is still being written, for the page to ask often."""
    with session_scope() as session:
        row = _rows(session, company_id, product_id).first()
        return acq_drafts.state(row, pack()["rules"]["stuck_minutes"])[0] if row else ""


def overview(company_id):
    """Every Amazon product, the ones a better listing can help first."""
    rules, flow = pack()["rules"], acq_actions._diagnose(company_id)
    with session_scope() as session:
        rows = {}
        for row in _rows(session, company_id):
            rows.setdefault(row.product_id, (acq_drafts.state(row, rules["stuck_minutes"])[0],
                                             row.used_at))
    named, out = studio.names(company_id, AMAZON), []
    found = {p["product_id"]: p["diagnosis"] for p in flow["products"]
             if p["product_id"] in named}                       # those that lost most come first
    for code in [*found, *(c for c in named if c not in found)]:
        help_ = found.get(code) in traffic.LISTING_FIXES
        now, used = rows.get(code, ("", None))
        out.append({"product_id": code, "name": named[code], "suggested": help_,
                    "label": traffic.FIXES[found[code]] if help_ else "", "state": now,
                    "live_on": used and operator_items._business_date(used).isoformat()})
    return {"products": sorted(out, key=lambda p: not p["suggested"])}


def _shown(text, found, original):
    """One draft's lines with their problems, and the facts each still-unchanged line used."""
    facts = {part["text"]: part["facts"] for part in (
        *original.get("titles", ()), original["title"], original["highlights"],
        *original["bullets"])}

    def line(value, problems):
        return {"text": value, "length": len(value), "problems": problems,
                "facts": facts.get(value, [])}

    return {"title": line(text["title"], found["title"]),
            "highlights": line(text["highlights"], found["highlights"]),
            "bullets": [line(b, p) for b, p in zip(text["bullets"], found["bullets"])],
            "all": found["all"], "must": found["must"]}


def _titles(titles, chosen, now, terms, facts, rules, others, own):
    """The titles to choose from, and how many of the searches that bring orders each one holds.
    There is no score: nobody can tell from a title how well it will sell."""
    checked = engine.check_titles(titles, facts, rules, others=others, own=own)

    def holds(title):
        return engine.coverage(terms, title, rules, others=others, code=_code())

    all_ = holds("")
    return {"list": [{**{k: t[k] for k in ("lead", "why", "left_out", "text", "facts")},
                      "length": len(t["text"]), "problems": problems, "off": off,
                      "searches": holds(t["text"])["covered"], "chosen": t["text"] == chosen}
                     for t, (problems, off) in zip(titles, checked)],
            "searches": all_["covered"] + len(all_["missing"]),
            "now": holds(now)["covered"] if now else None}


def _suggested(content, facts, rules):
    """The facts a model found in the supplier's text, checked against the text again."""
    found = content.get("found")
    if not found or found["read_from"] != _digest(content.get("supplier") or ""):
        return None, None               # the text has changed since
    kept, left_out = engine.check_facts(found["facts"], content["supplier"], facts, rules)
    return {"facts": kept, "left_out": left_out}, found["run_id"]


def _cost(session, run_id):
    run = session.get(Run, run_id) if run_id else None
    return round(run.total_cost_yuan or 0, 2) if run and run.status != "running" else None


def payload(company_id, product_id):
    """Everything the page shows about one product."""
    product, rules = _product(company_id, product_id), pack()
    out = {"product": {"product_id": product_id, "name": product["name"],
                       "no_id": studio.no_id(product_id)}, "state": "",
           "limits": {k: rules["rules"][k] for k in ("title_chars", "highlights_chars",
                                                     "bullets_max", "bullet_fewer_than")},
           "error": "", "inputs": None, "current": None, "terms": None, "said": None,
           "draft": None, "live_on": None, "cost": None, "max_reviews": MAX_REVIEWS,
           "found": None}
    with session_scope() as session:
        row = _rows(session, company_id, product_id).first()
        content = _read(row.facts_json) if row else None
        if not content:
            return out
        out["state"], out["error"] = acq_drafts.state(row, rules["rules"]["stuck_minutes"])
        body, edited = _read(row.body), _read(row.edited_body)
        used = row.used_at
        out["found"], found_by = _suggested(content, content["facts"], rules)
        if out["found"]:
            out["found"]["cost"] = _cost(session, found_by)
        # What the draft cost, not what a later look at the supplier's text did.
        last = row.run_id if row.run_id != found_by else None
        out["cost"] = _cost(session, (body or {}).get("run_id") or last)
    own, said, facts = acq_actions.brand_words(company_id), content.get("said"), content["facts"]
    others = _others(content)
    text = edited or (acq_writer.only_text(body) if body else None)
    live = out["state"] == ACQ_DRAFT_USED
    listing = text if live else content["listing"]
    terms = _terms(company_id, product, rules["rules"])
    here = _coverage(terms, listing, rules, others)
    out["inputs"] = {**listing, "facts": facts, "others": content["others"],
                     "reviews": len(content["reviews"]), "left_out": content["left_out"],
                     "fresh": bool(content.get("fresh")) and not live,
                     "keyword": content.get("keyword") or "",
                     "supplier": content.get("supplier") or ""}
    if listing["title"]:                # a product that is not on Amazon yet has no text to check
        out["current"] = _shown(
            listing, engine.check(listing, facts, rules, others=others, own=own),
            {"title": {"text": "", "facts": []}, "bullets": [],
             "highlights": {"text": "", "facts": []}})
    out["terms"] = {"missing": here["missing"][:SHOWN_TERMS], "covered": here["covered"],
                    "more": max(len(here["missing"]) - SHOWN_TERMS, 0), "brands": here["brands"],
                    "any": bool(terms)}
    if said and said["reviews"] == _digest(content["reviews"]) and content["reviews"]:
        out["said"] = {k: said[k] for k in ("praise", "text", "product", "invented")}
    if live:
        out["live_on"] = operator_items._business_date(used).isoformat()
    elif text:
        now = _coverage(terms, text, rules, others)
        gone = {t["term"] for t in now["missing"]}
        out["draft"] = {**_shown(text, engine.check(text, facts, rules, others=others, own=own),
                                 body), "edited": bool(edited),
                        "added": [t["term"] for t in here["missing"] if t["term"] not in gone],
                        "titles": _titles(body.get("titles") or [], text["title"],
                                          listing["title"], terms, facts, rules, others, own)}
    return out
