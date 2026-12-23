"""
acq_listing.py — AI 获客, Amazon: Listing 改进, from what the seller types in to the text they
copy into Amazon (design doc: "AI 获客: design of the first six features", step 4).

One product is worked on in one `acq_drafts` row, the newest of its kind:

    saved    the current text, the product facts and the reviews are stored and checked
    writing  a model is drafting in the background (run_id says which run)
    draft    there is a text to edit and copy
    used     已上线: the seller put it in Amazon. The next save starts a new row

Saving is free: it checks the current text against Amazon's rules and lists the searches that
bring orders but are missing from it. Only 写新文案 calls a model (acq_writer), and its cost is
kept with the run. Problems are worked out again on every request, so a fact added later
clears them at once. What the seller types in, the reviews and the texts are encrypted when
the install has keys.
"""
import hashlib
import json
import logging
import re
from datetime import datetime, timedelta

from sqlalchemy import and_, or_

from . import (acq_actions, acq_costs, acq_diagnosis, acq_imports, acq_writer, config, crypto,
               metrics_store, operator_items)
from . import acq_amazon_engine as ads_engine
from . import acq_listing_engine as engine
from . import acq_traffic_engine as traffic
from .acq_costs import PackError, ProductError
from .acq_imports import AMAZON, SOURCE_QUERIES
from .db import session_scope
from .models import (ACQ_DRAFT_OPEN, ACQ_DRAFT_SAVED, ACQ_DRAFT_USED, ACQ_DRAFT_WRITING,
                     ACQ_LISTING, RUN_FAILED, RUN_KIND_ACQ_DRAFT, RUN_SUCCEEDED, AcqDraft, Run)

MAX_REVIEWS, MAX_FACTS, MAX_OTHERS, MAX_LINES = 200, 40, 30, 10
SHOWN_TERMS = 20
INTERRUPTED = "上次没有写完，程序中途停了。请再试一次。"
RULES = ("title_chars", "highlights_chars", "title_symbols", "title_repeats", "bullet_symbols",
         "bullets_min", "bullets_max", "bullet_more_than", "bullet_fewer_than", "bullets_total",
         "quote_words", "quote_chars", "max_terms", "query_days", "stuck_minutes")
log = logging.getLogger(__name__)


class NoModel(ProductError):
    """No model key is configured."""


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def pack():
    data = acq_costs.need(acq_costs.load_yaml("amazon_listing"), "amazon_listing", (
        "rules", "small_words", "phrases", "claims", "claim_endings", "not_claims",
        "product_faults", "units", "number_words", "fact_numerals", "reviews"))
    acq_costs.need(data["rules"], "amazon_listing", RULES)
    acq_costs.need(data["reviews"], "amazon_listing", ("columns", "star_lines", "end_lines",
                                                       "drop_lines"))
    return data


def validate_pack():
    """Called at boot. YAML reads a bare `on` or `no` as true or false."""
    data = pack()
    lists = [data["small_words"], data["not_claims"], data["product_faults"], *data["claims"],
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


def _read(text):
    plain = crypto.decrypt_string_strict(text)
    return json.loads(plain) if plain else None


def _write(value):
    return crypto.encrypt_string(json.dumps(value, ensure_ascii=False))


def _cutoff(rules):
    return datetime.utcnow() - timedelta(minutes=rules["stuck_minutes"])


def _state(row, rules):
    """(state, why the last attempt failed). A run that never came back was interrupted."""
    if row.state == ACQ_DRAFT_WRITING and row.updated_at < _cutoff(rules):
        return (ACQ_DRAFT_OPEN if row.body else ACQ_DRAFT_SAVED), INTERRUPTED
    return row.state, row.audit_warning or ""


def _product(company_id, product_id):
    product = acq_diagnosis.cost_products(company_id).get(product_id)
    if product is None:
        raise ProductError("成本表里没有这个 Amazon 商品。", 404)
    return product


# ---------------------------------------------------------------------------
# What the seller types in
# ---------------------------------------------------------------------------
def _line(value, label, most, problems):
    text = " ".join(value.split()) if isinstance(value, str) else ""
    if len(text) > most:
        problems.append(f"{label}太长，最多 {most} 个字符。")
    return text


def _lines(value, label, count, most, problems):
    lines = value if isinstance(value, list) else str(value or "").replace("\r", "\n").split("\n")
    out = [t for t in (_line(v, label, most, problems) for v in lines) if t]
    if len(out) > count:
        problems.append(f"{label}最多 {count} 条。")
    return list(dict.fromkeys(out))


def _listing(form, problems):
    return {"title": _line(form.get("title"), "标题", 500, problems),
            "highlights": _line(form.get("highlights"), "商品亮点", 500, problems),
            "bullets": _lines(form.get("bullets"), "五点描述", MAX_LINES, 1000, problems)}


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
    others (other brands), reviews (added to the stored ones) and clear_reviews. `file` is
    (bytes, name) of a review file."""
    product, rules, problems = _product(company_id, product_id), pack(), []
    listing = _listing(form, problems)
    facts = _lines(form.get("facts"), "商品事实", MAX_FACTS, 300, problems)
    others = _lines(re.sub("[,，、]", "\n", form.get("others") or "").lower(), "其他品牌",
                    MAX_OTHERS, 60, problems)
    if not listing["title"]:
        problems.append("请填写现在的标题。")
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
        if row and _state(row, rules["rules"])[0] == ACQ_DRAFT_WRITING:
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
            "said": old.get("said")})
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


def _coverage(terms, listing, rules, others):
    return engine.coverage(terms, "\n".join([listing["title"], listing["highlights"],
                                             *listing["bullets"]]), rules, others=others,
                           code=re.compile(acq_imports.ads_pack()["code_pattern"]))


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
def begin(company_id, product_id):
    """Claim the product's row for one run. Returns what `write` needs; the caller starts it
    in the background."""
    _product(company_id, product_id)
    rules, name = pack()["rules"], acq_writer.model()
    if name is None:
        key = config.PROVIDERS[config.provider_for(config.acq_writer_model())]["env_key"]
        raise NoModel(f"写文案要用到模型，但还没有配置 API 密钥。请在服务器的 .env 中设置 {key}"
                      "（其他模型的密钥也可以）后重试。")
    with session_scope() as session:
        row = _rows(session, company_id, product_id).first()
        content = _read(row.facts_json) if row else None
        if not content or row.state == ACQ_DRAFT_USED:
            raise ProductError("请先填写现在的文案和商品事实。")
        if not content["facts"]:
            raise ProductError("请至少写一条商品事实。新文案里的数字和说法只能来自这里。")
        draft_id = row.id
    run_id = metrics_store.create_run(company_id, f"Listing 改进 {product_id}",
                                      kind=RUN_KIND_ACQ_DRAFT)
    with session_scope() as session:
        # One statement, so that two clicks cannot both win.
        claimed = session.query(AcqDraft).filter(
            AcqDraft.id == draft_id, AcqDraft.state != ACQ_DRAFT_USED,
            or_(AcqDraft.state != ACQ_DRAFT_WRITING,
                and_(AcqDraft.state == ACQ_DRAFT_WRITING, AcqDraft.updated_at < _cutoff(rules)))
        ).update({"state": ACQ_DRAFT_WRITING, "run_id": run_id, "audit_warning": None,
                  "updated_at": datetime.utcnow()}, synchronize_session=False)
    if not claimed:
        metrics_store.finish_run(run_id, RUN_FAILED)
        raise ProductError("已经在写了，请等一会儿。", 409)
    return {"company_id": company_id, "product_id": product_id, "draft_id": draft_id,
            "run_id": run_id, "model": name}


def write(company_id, product_id, draft_id, run_id, model):
    """Draft a listing and store it. Never raises: the page shows what went wrong."""
    cost, said, draft, error = [0.0], None, None, None

    def tally(name, input_tokens, output_tokens):
        cost[0] += config.cost_cny(name, input_tokens, output_tokens)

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
        draft = acq_writer.write_listing(llm, model, listing, content["facts"], missing, said,
                                         rules, others=others, own=own)
    except acq_writer.WriterError as e:
        error = str(e)
    except Exception:  # noqa: BLE001 — a background job has nobody to raise to
        log.exception("listing draft failed for run %s", run_id)
        error = "写文案时出错了，请再试一次。"
    try:
        # The run first: the page reads the cost as soon as the row says it is done.
        metrics_store.finish_run(run_id, RUN_SUCCEEDED if draft else RUN_FAILED,
                                 total_cost_yuan=round(cost[0], 4))
    finally:
        with session_scope() as session:
            row = session.query(AcqDraft).filter_by(id=draft_id, run_id=run_id,
                                                    state=ACQ_DRAFT_WRITING).one_or_none()
            if row is not None:             # otherwise deleted, or given up on meanwhile
                if said and said.get("read_from"):    # paid for, so kept even without a draft
                    row.facts_json = _write({**_read(row.facts_json), "said": said})
                if draft:
                    row.body, row.edited_body = _write(draft), None
                row.state = ACQ_DRAFT_OPEN if row.body else ACQ_DRAFT_SAVED
                row.audit_warning, row.updated_at = error, datetime.utcnow()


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
def state(company_id, product_id):
    """Only whether a draft is still being written, for the page to ask often."""
    with session_scope() as session:
        row = _rows(session, company_id, product_id).first()
        return _state(row, pack()["rules"])[0] if row else ""


def overview(company_id):
    """Every Amazon product, the ones a better listing can help first."""
    rules, flow = pack()["rules"], acq_actions._diagnose(company_id)
    with session_scope() as session:
        rows = {}
        for row in _rows(session, company_id):
            rows.setdefault(row.product_id, (_state(row, rules)[0], row.used_at))
    out = []
    for p in flow["products"] or [{**p, "diagnosis": None} for p in
                                  acq_diagnosis.cost_products(company_id).values()]:
        help_ = p["diagnosis"] in traffic.LISTING_FIXES
        now, used = rows.get(p["product_id"], ("", None))
        out.append({"product_id": p["product_id"], "name": p["name"], "suggested": help_,
                    "label": traffic.FIXES[p["diagnosis"]] if help_ else "", "state": now,
                    "live_on": used and operator_items._business_date(used).isoformat()})
    return {"products": sorted(out, key=lambda p: not p["suggested"])}


def _shown(text, found, original):
    """One draft's lines with their problems, and the facts each still-unchanged line used."""
    facts = {part["text"]: part["facts"] for part in (
        original["title"], original["highlights"], *original["bullets"])}

    def line(value, problems):
        return {"text": value, "length": len(value), "problems": problems,
                "facts": facts.get(value, [])}

    return {"title": line(text["title"], found["title"]),
            "highlights": line(text["highlights"], found["highlights"]),
            "bullets": [line(b, p) for b, p in zip(text["bullets"], found["bullets"])],
            "all": found["all"], "must": found["must"]}


def payload(company_id, product_id):
    """Everything the page shows about one product."""
    product, rules = _product(company_id, product_id), pack()
    out = {"product": {"product_id": product_id, "name": product["name"]}, "state": "",
           "limits": {k: rules["rules"][k] for k in ("title_chars", "highlights_chars",
                                                     "bullets_max", "bullet_fewer_than")},
           "error": "", "inputs": None, "current": None, "terms": None, "said": None,
           "draft": None, "live_on": None, "cost": None, "max_reviews": MAX_REVIEWS}
    with session_scope() as session:
        row = _rows(session, company_id, product_id).first()
        content = _read(row.facts_json) if row else None
        if not content:
            return out
        out["state"], out["error"] = _state(row, rules["rules"])
        body, edited = _read(row.body), _read(row.edited_body)
        used, run = row.used_at, session.get(Run, row.run_id) if row.run_id else None
        if run and run.status != "running":
            out["cost"] = round(run.total_cost_yuan or 0, 2)
    own, said, facts = acq_actions.brand_words(company_id), content.get("said"), content["facts"]
    others = _others(content)
    text = edited or (acq_writer.only_text(body) if body else None)
    live = out["state"] == ACQ_DRAFT_USED
    listing = text if live else content["listing"]
    terms = _terms(company_id, product, rules["rules"])
    here = _coverage(terms, listing, rules, others)
    out["inputs"] = {**listing, "facts": facts, "others": content["others"],
                     "reviews": len(content["reviews"]), "left_out": content["left_out"]}
    out["current"] = _shown(listing, engine.check(listing, facts, rules, others=others, own=own),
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
                        "added": [t["term"] for t in here["missing"] if t["term"] not in gone]}
    return out
