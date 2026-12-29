"""
acq_outreach.py — AI 获客, TikTok Shop: 邀请与样品跟进, who to write to today and which samples
led to nothing (design doc: "AI 获客: design of the first six features", step 6). The rules
are in acq_outreach_engine; the page is worked out again on every request, so nothing has to
run at night.

A creator has one `acq_creators` row, shared with 达人利润榜: `samples` and `updated_at` belong
to the sample count, everything else is written here. Texts live in `acq_drafts`:

    facts      one row per product: its facts and the language of its messages
    invite     one row per round of contact, made when the seller adds the creator. It keeps
               the offer (commission, sample)
    reminder, checkin    made when one is due

A message is written by a model only after 写消息, checked by Python, copied into TikTok by
hand and marked 已发送. The app never sends anything. The commission can never be more than the
product's limit, so a product without costs cannot be offered.

A sample counts in 达人利润榜 from the day it is entered, so 样品落空 only names it.
"""
import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, func

from . import (acq_costs, acq_creators, acq_drafts, acq_listing, acq_writer, config, crypto,
               metrics_store, operator_items)
from . import acq_outreach_engine as engine
from .acq_costs import PackError, ProductError
from .acq_imports import TIKTOK
from .acq_outreach_engine import (CHECKIN, CONTACTED, ENDED, INVITE, POSTED, REMINDER, REPLIED,
                                  SAMPLED, TO_CONTACT)
from .db import session_scope
from .models import (ACQ_DRAFT_OPEN, ACQ_DRAFT_SAVED, ACQ_DRAFT_USED, ACQ_DRAFT_WRITING,
                     ACQ_FACTS, AcqCreator, AcqCreatorOrder, AcqDraft, Run)

MAX_NAMES, MAX_NOTE, MAX_FACTS, MAX_QUOTA = 100, 200, 40, 1_000_000
SHOWN, SHOWN_WAITING = 30, 100   # of today's creators and the finished ones; of the waiting
RULES = ("daily_max", "unanswered_max", "week_starts", "min_commission_pct", "max_commission_pct",
         "remind_days", "close_days", "reminders", "checkin_days", "lost_days", "message_chars",
         "stuck_minutes")
LISTS = ("checked_languages", "commission_words", "sample_words", "contact_words", "opinions",
         "not_claims", "not_posts")
log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def pack():
    data = acq_costs.need(acq_costs.load_yaml("tiktok_outreach"), "tiktok_outreach",
                          ("rules", "languages", "promises", *LISTS))
    acq_costs.need(data["rules"], "tiktok_outreach", RULES)
    return data


def validate_pack():
    """Called at boot. YAML reads a bare `no` as false."""
    data = pack()
    for words in [*(data[name] for name in LISTS), *data["promises"].values(),
                  *data["languages"].values(), list(data["languages"])]:
        if not all(isinstance(w, str) and w for w in words):
            raise PackError(f"tiktok_outreach.yaml: every word must be text: {words}")
    weekday, hour = data["rules"]["week_starts"]
    if not (0 <= weekday <= 6 and 0 <= hour <= 23):
        raise PackError("tiktok_outreach.yaml: week_starts must be [weekday 0-6, hour 0-23]")


# ---------------------------------------------------------------------------
# What is stored
# ---------------------------------------------------------------------------
_COLUMNS = ("id", "handle", "state", "reminders", "last_contact_on", "samples")


def _facts_row(session, company_id, product_id):
    return (session.query(AcqDraft).filter_by(company_id=company_id, platform=TIKTOK,
                                              kind=ACQ_FACTS, product_id=product_id)
            .order_by(AcqDraft.id.desc()).first())


def _contacts(company_id, creator_id=None):
    """Every creator the seller is in touch with, or one of them: the creator row, the round's
    offer and messages, and whether something was posted. Rows that only hold a sample count
    without a date are left out."""
    C, D, O, minutes = AcqCreator, AcqDraft, AcqCreatorOrder, _stuck_minutes()
    mine = [C.company_id == company_id, C.platform == TIKTOK]
    if creator_id is not None:
        mine.append(C.id == creator_id)
    with session_scope() as session:
        out = {}
        for c in session.query(C).filter(*mine):
            out[c.id] = {**{f: getattr(c, f) for f in _COLUMNS}, "product_id": c.product_id or "",
                         "note": crypto.decrypt_string_strict(c.note) or "",
                         "delivered_on": c.sample_delivered_on, "drafts": [], "orders": []}
        for d in (session.query(D).join(C, C.id == D.creator_id).filter(*mine)
                  .order_by(D.id)):
            out[d.creator_id]["drafts"].append(
                {"id": d.id, "kind": d.kind, "state": d.state, "product_id": d.product_id or "",
                 "facts": acq_drafts.read(d.facts_json) or {}, "body": d.body,
                 "edited": d.edited_body, "used_at": d.used_at, "run_id": d.run_id,
                 "now": acq_drafts.state(d, minutes)})
        for creator, *found in session.query(
                C.id, O.product_id, O.content_id, O.content_type, func.min(O.ordered_on)).join(
                O, and_(O.company_id == C.company_id, O.platform == C.platform,
                        O.creator == C.handle)).filter(*mine, O.ordered_on.isnot(None)).group_by(
                C.id, O.product_id, O.content_id, O.content_type):
            out[creator]["orders"].append(dict(zip(
                ("product_id", "content_id", "content_type", "first"), found)))
    return [_round(c) for c in out.values() if c["drafts"] or c["state"] != TO_CONTACT]


def _stuck_minutes():
    return pack()["rules"]["stuck_minutes"]


def _round(c):
    """Add what the latest invitation says to a creator."""
    at = max((i for i, d in enumerate(c["drafts"]) if d["kind"] == INVITE), default=None)
    invite = c["drafts"][at] if at is not None else None
    c["messages"] = c["drafts"][at or 0:]
    c["invite"], c["offer"] = invite, invite and {
        k: invite["facts"][k] for k in ("commission_pct", "sample")}
    if invite and c["state"] != SAMPLED:
        c["product_id"] = invite["product_id"]          # else the product of the sample
    sent = [d for d in c["drafts"] if d["state"] == ACQ_DRAFT_USED]
    c["sent"] = [d for d in c["messages"] if d["state"] == ACQ_DRAFT_USED]
    # A creator who answered, or whose posts already sold something, needs no quota.
    c["talked"] = c["state"] in engine.TALKED or bool(
        invite and (invite["facts"].get("talked") or invite["facts"].get("before")))
    c["known"] = bool(c["orders"])
    c["unanswered"] = 0 if c["talked"] or c["known"] else len(sent)
    return c


def _place(c, today, rules, not_posts):
    """The creator with where they stand (`stage`, `step`, `due`)."""
    since = c["delivered_on"] if c["state"] == SAMPLED else (
        operator_items._business_date(c["invite"]["used_at"]) if c["invite"] else None)
    c["posted_on"] = since and engine.first_post(c["orders"], c["product_id"], since, not_posts)
    c.update(engine.follow(c, today, rules))
    # The text the page shows: the unsent one of this step.
    c["draft"] = c["step"] and next((d for d in reversed(c["messages"]) if
                                     d["kind"] == c["step"] and d["state"] != ACQ_DRAFT_USED), None)
    return c


def _one(company_id, creator_id):
    rules = pack()
    found = _contacts(company_id, creator_id)
    if not found:
        raise ProductError("名单里没有这个达人，请刷新页面。", 404)
    return _place(found[0], operator_items.business_today(), rules["rules"], rules["not_posts"])


# ---------------------------------------------------------------------------
# Products: what may be offered, and what may be said
# ---------------------------------------------------------------------------
def _products(company_id):
    """{product ID: {name, limit_pct, reason, cost, …}} from the cost sheet. A product with
    several SKUs goes by the one that can afford least."""
    sheet, out = acq_costs.sheet_pack(), {}
    for row in acq_costs.cost_rows(company_id, TIKTOK):
        found = acq_costs.limit(row)
        p = out.setdefault(row["product_id"], {
            "product_id": row["product_id"], "row": row["id"], "name": "", "limit_pct": None,
            "reason": "", "cost": None, "costs_age_days": 0, "costs_stale": False})
        p["name"] = p["name"] or row["name"]
        p["costs_age_days"] = max(p["costs_age_days"], row["costs_age_days"])
        p["costs_stale"] = p["costs_stale"] or row["costs_stale"]
        if found["state"] != acq_costs.STATE_OK:
            p["reason"] = ("还没填好成本，算不出佣金上限。" if found["state"] ==
                           acq_costs.STATE_MISSING else "付完成本就剩不下你想留的利润，给不了佣金。")
        elif p["limit_pct"] is None or found["limit_pct"] < p["limit_pct"]:
            p["limit_pct"] = found["limit_pct"]
        if found["state"] != acq_costs.STATE_MISSING and p["cost"] is None:
            p["cost"] = acq_costs.money_text(acq_costs.other_costs(row, row["price"]),
                                             row["currency"], sheet)
    for p in out.values():
        p["name"] = p["name"] or p["product_id"]
        if p["reason"]:
            p["limit_pct"] = None
    return out


def _offer_problem(product, commission_pct):
    """Why this commission cannot be offered for the product, or None."""
    if product is None:
        return "成本表里没有这个商品，算不出佣金上限。"
    if product["reason"]:
        return f"「{product['name']}」{product['reason']}"
    limit = acq_costs.plain_number(str(product["limit_pct"]))
    if acq_costs.plain_number(str(commission_pct)) > limit:
        return (f"佣金 {engine.percent(commission_pct)}% 超过了「{product['name']}」的上限 "
                f"{engine.percent(limit)}%，每单会赚不到你想留的利润。")
    return None


def _material(session, company_id, product_id):
    row = _facts_row(session, company_id, product_id)
    return {"facts": [], "language": "en", **((acq_drafts.read(row.facts_json) if row else None)
                                              or {})}


def save_facts(company_id, data):
    """{product, facts (one per line), language}: what messages about a product may say."""
    rules, problems = pack(), []
    product_id = acq_costs.as_text(data.get("product"))
    if product_id not in _products(company_id):
        raise ProductError("请选择商品。")
    facts = acq_drafts.lines(data.get("facts"), "商品事实", MAX_FACTS, 300, problems)
    language = data.get("language") or "en"
    if language not in rules["languages"]:
        problems.append("请选择消息用的语言。")
    if problems:
        raise ProductError(list(dict.fromkeys(problems)))
    now = datetime.utcnow()
    with session_scope() as session:
        row = _facts_row(session, company_id, product_id)
        if row is None:
            row = AcqDraft(company_id=company_id, platform=TIKTOK, product_id=product_id,
                           kind=ACQ_FACTS, state=ACQ_DRAFT_SAVED, created_at=now)
            session.add(row)
        row.facts_json = acq_drafts.write({"facts": facts, "language": language})
        row.updated_at = now


# ---------------------------------------------------------------------------
# The list
# ---------------------------------------------------------------------------
def _names(text, problems):
    """{handle: note} from one creator per line, a note after the name. A line may also hold
    a link to the creator's page, or several names with commas between them."""
    out, lines = {}, []
    for line in str(text or "").replace("\r", "\n").split("\n"):
        line = re.sub(r"^\s*\S*tiktok\.com/@([\w.]+)\S*", r"\1", line)
        many = re.split(r"\s*[,，、]\s*", line.strip(" ,，、"))
        lines += many if all(re.fullmatch(r"@?[A-Za-z0-9._]+", n) for n in many) else [line]
    for line in lines:
        handle, note = (line.split(None, 1) + ["", ""])[:2]
        handle, note = handle.lstrip("@").lower(), " ".join(note.strip(" ,，-:：").split())
        if not handle:
            continue
        if len(handle) > 128 or re.search("[,，、/]", handle):
            problems.append(f"「{handle[:40]}」不像达人用户名。每行写一个，后面空一格可以写备注。")
        elif len(note) > MAX_NOTE:
            problems.append(f"@{handle} 的备注太长，最多 {MAX_NOTE} 个字符。")
        else:
            out[handle] = note or out.get(handle, "")
    if len(out) > MAX_NAMES:
        problems.append(f"一次最多加 {MAX_NAMES} 个达人。")
    if not out and not problems:
        problems.append("请填写达人用户名。")
    return out


def add(company_id, data):
    """Put creators on the list, or change the offer of those not contacted yet: {creators
    (one per line), product, commission_pct, sample}. Creators still being talked to are left
    alone and returned in `skipped`."""
    rules, problems = pack(), []
    names = _names(data.get("creators"), problems)
    product = _products(company_id).get(acq_costs.as_text(data.get("product")))
    commission = acq_costs.plain_number(acq_costs.as_text(data.get("commission_pct")))
    least, most = (rules["rules"][k] for k in ("min_commission_pct", "max_commission_pct"))
    if product is None:
        problems.append("请选择商品。")
    if commission is None or not least <= commission <= most \
            or commission != round(commission, 2):
        problems.append(f"佣金要填 {least} 到 {most} 之间的数字，最多两位小数。")
    elif product and (refused := _offer_problem(product, commission)):
        problems.append(refused)
    if problems:
        raise ProductError(problems)
    offer = {"commission_pct": engine.percent(commission), "sample": bool(data.get("sample"))}
    today, now = operator_items.business_today(), datetime.utcnow()
    known = {c["handle"]: _place(c, today, rules["rules"], rules["not_posts"])
             for c in _contacts(company_id)}
    out = {"added": 0, "updated": 0, "skipped": []}
    with session_scope() as session:
        rows = {c.handle: c for c in session.query(AcqCreator).filter_by(
            company_id=company_id, platform=TIKTOK)}
        for handle, note in names.items():
            old, row = known.get(handle), rows.get(handle)
            if old and old["stage"] in (CONTACTED, REPLIED, SAMPLED):
                out["skipped"].append({"creator": handle, "why": engine.STAGES[old["stage"]]})
                continue
            if old and old["draft"] and old["draft"]["now"][0] == ACQ_DRAFT_WRITING:
                out["skipped"].append({"creator": handle, "why": "正在写消息"})
                continue
            if old and old["unanswered"] >= rules["rules"]["unanswered_max"]:
                out["skipped"].append({"creator": handle, "why": "已经发过 "
                                       f"{old['unanswered']} 条都没有回复，TikTok 不让再发"})
                continue
            if row is None:
                row = AcqCreator(company_id=company_id, platform=TIKTOK, handle=handle,
                                 created_at=now, updated_at=now)
                session.add(row)
            if note:
                row.note = crypto.encrypt_string(note)
            if not row.samples:
                row.product_id = None           # it only ever names the product of samples
            fresh = not old or old["state"] != TO_CONTACT
            if fresh:
                row.state, row.reminders = TO_CONTACT, 0
                row.last_contact_on = row.sample_delivered_on = None
                session.flush()
                session.add(AcqDraft(
                    company_id=company_id, creator_id=row.id, platform=TIKTOK, kind=INVITE,
                    product_id=product["product_id"], state=ACQ_DRAFT_SAVED, created_at=now,
                    updated_at=now, facts_json=acq_drafts.write(
                        {**offer, "before": bool(old and old["talked"])})))
            else:
                draft = session.get(AcqDraft, old["invite"]["id"])
                if draft.product_id != product["product_id"]:       # the text is about another
                    draft.body = draft.edited_body = None
                    draft.state, draft.product_id = ACQ_DRAFT_SAVED, product["product_id"]
                draft.facts_json = acq_drafts.write({**old["invite"]["facts"], **offer})
            row.commission_pct = commission
            out["added" if fresh else "updated"] += 1
    return out


def delete(company_id, creator_id):
    """Take a creator off the list with every message. What was sent this week still counts
    against the quota, without saying to whom, and the sample count of 达人利润榜 stays."""
    since = datetime.utcnow() - timedelta(days=8)
    with session_scope() as session:
        row = session.query(AcqCreator).filter_by(company_id=company_id, platform=TIKTOK,
                                                  id=creator_id).one_or_none()
        if row is None:
            return 0
        drafts = session.query(AcqDraft).filter_by(creator_id=row.id).all()
        counted = max((d for d in drafts if d.used_at and d.used_at > since
                       and (acq_drafts.read(d.facts_json) or {}).get("quota")),
                      key=lambda d: d.used_at, default=None)
        for d in drafts:
            if d is counted:
                d.creator_id = d.body = d.edited_body = d.product_id = None
                d.facts_json = acq_drafts.write({"quota": True})
            else:
                session.delete(d)
        session.flush()
        if row.samples:
            row.state, row.reminders = TO_CONTACT, 0
            row.note = row.commission_pct = row.last_contact_on = row.sample_delivered_on = None
        else:
            session.delete(row)
    return 1


# ---------------------------------------------------------------------------
# Writing a message
# ---------------------------------------------------------------------------
def begin(company_id, creator_id):
    """Claim today's message to a creator for one run. Returns what `write` needs; the caller
    starts it in the background."""
    c = _one(company_id, creator_id)
    if not c["step"]:
        raise ProductError("现在不用给这个达人发消息，请刷新页面。", 409)
    product = _products(company_id).get(c["product_id"])
    if c["offer"] and c["step"] != CHECKIN:
        refused = _offer_problem(product, c["offer"]["commission_pct"])
        if refused:
            raise ProductError(refused)
    with session_scope() as session:
        if c["step"] == INVITE and not _material(session, company_id, c["product_id"])["facts"]:
            raise ProductError("请先在「商品资料」里至少写一条商品事实。消息里的数字和说法只能来自那里。")
    name = acq_drafts.need_model(company_id)
    draft_id = _open_row(company_id, c)
    run_id = acq_drafts.claim(company_id, draft_id, f"达人消息 {engine.STEPS[c['step']]}",
                              _stuck_minutes())
    return {"company_id": company_id, "creator_id": creator_id, "draft_id": draft_id,
            "kind": c["step"], "run_id": run_id, "model": name}


def _open_row(company_id, c):
    """The row of the message that is due, made when there is none. The older of two made at
    the same moment wins, so two clicks still write once."""
    if c["draft"]:
        return c["draft"]["id"]
    now = datetime.utcnow()
    after = c["messages"][-1]["id"] if c["messages"] else 0
    with session_scope() as session:
        row = AcqDraft(company_id=company_id, creator_id=c["id"], platform=TIKTOK,
                       kind=c["step"], product_id=c["product_id"], state=ACQ_DRAFT_SAVED,
                       facts_json=acq_drafts.write({}), created_at=now, updated_at=now)
        session.add(row)
        session.flush()
        made = row.id
    with session_scope() as session:
        first = session.query(func.min(AcqDraft.id)).filter(
            AcqDraft.creator_id == c["id"], AcqDraft.kind == c["step"],
            AcqDraft.id > after).scalar()
        if first != made:
            session.query(AcqDraft).filter_by(id=made).delete()
    return first


def _brief(company_id, c):
    """What a message is written from and checked against."""
    with session_scope() as session:
        material = _material(session, company_id, c["product_id"])
    return {**material, "note": c["note"]}


def write(company_id, creator_id, draft_id, kind, run_id, model):
    """Draft the message and store it. Never raises: the page shows what went wrong."""
    (cost, tally), draft, error = acq_drafts.meter(run_id), None, None
    try:
        rules, c = pack(), _one(company_id, creator_id)
        product = _products(company_id).get(c["product_id"])
        material = _brief(company_id, c)
        sent = c["sent"][-1] if c["sent"] else None
        draft = acq_writer.write_message(
            acq_writer.router(tally), model, kind, handle=c["handle"],
            product=product["name"] if product else "", offer=c["offer"], material=material,
            known=c["known"], last=_text(sent) if sent and kind == REMINDER else "", pack=rules,
            words_pack=acq_listing.pack())
    except acq_writer.WriterError as e:
        error = str(e)
    except Exception:  # noqa: BLE001 — a background job has nobody to raise to
        log.exception("creator message failed for run %s", run_id)
        error = "写消息时出错了，请再试一次。"
    acq_drafts.finish(draft_id, run_id, cost[0], draft, error)


def _text(d):
    """The message as the seller left it."""
    return ((acq_drafts.read(d["edited"]) if d["edited"] else acq_drafts.read(d["body"]))
            or {}).get("text", "")


def edit(company_id, creator_id, data):
    """Keep the seller's version of today's message. It may also be written without a model."""
    text = data.get("text")
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip() if isinstance(text, str) else ""
    if not text:
        raise ProductError("消息不能是空的。")
    if len(text) > 5000:
        raise ProductError("消息太长。")
    c = _one(company_id, creator_id)
    if not c["step"]:
        raise ProductError("现在不用给这个达人发消息，请刷新页面。", 409)
    draft_id = _open_row(company_id, c)
    with session_scope() as session:
        row = session.get(AcqDraft, draft_id)
        if acq_drafts.state(row, _stuck_minutes())[0] == ACQ_DRAFT_WRITING:
            raise ProductError("正在写这条消息，请等它写完再改。", 409)
        row.edited_body, row.state = acq_drafts.write({"text": text}), ACQ_DRAFT_OPEN
        row.audit_warning, row.updated_at = None, datetime.utcnow()


# ---------------------------------------------------------------------------
# What the seller did on TikTok
# ---------------------------------------------------------------------------
def _change(session, company_id, c, **values):
    """Update a creator who is still where the seller saw them, or refuse."""
    changed = session.query(AcqCreator).filter_by(
        company_id=company_id, id=c["id"], state=c["state"], reminders=c["reminders"],
        last_contact_on=c["last_contact_on"]).update(values, synchronize_session=False)
    if not changed:
        raise ProductError("刚刚已经处理过了，请刷新页面。", 409)


def sent(company_id, creator_id):
    """已发送: the seller sent today's message on TikTok, with or without a text from here."""
    c = _one(company_id, creator_id)
    if not c["step"]:
        raise ProductError("现在不用给这个达人发消息，请刷新页面。", 409)
    draft_id = _open_row(company_id, c)
    values = {"last_contact_on": operator_items.business_today()}
    if c["step"] == INVITE:
        values["state"] = CONTACTED
    else:
        values["reminders"] = c["reminders"] + 1
    with session_scope() as session:
        row = session.get(AcqDraft, draft_id)
        if acq_drafts.state(row, _stuck_minutes())[0] == ACQ_DRAFT_WRITING:
            raise ProductError("正在写这条消息，请等它写完。", 409)
        _change(session, company_id, c, **values)
        row.state, row.used_at = ACQ_DRAFT_USED, datetime.utcnow()
        row.facts_json = acq_drafts.write({
            **(acq_drafts.read(row.facts_json) or {}),
            "quota": c["step"] != CHECKIN and not (c["talked"] or c["known"])})


def _can_unsend(c):
    """Whether the last message is still the last thing that happened."""
    if not c["sent"]:
        return False
    kind = c["sent"][-1]["kind"]
    return (c["state"] == (SAMPLED if kind == CHECKIN else CONTACTED)
            and (c["reminders"] > 0) == (kind != INVITE))


def unsend(company_id, creator_id):
    """The last 已发送 was a mistake: back to the message as it was."""
    c = _one(company_id, creator_id)
    if not _can_unsend(c):
        raise ProductError("没有可以撤销的发送记录。", 409)
    last = c["sent"][-1]
    before = operator_items._business_date(c["sent"][-2]["used_at"]) if len(c["sent"]) > 1 else None
    values = {"last_contact_on": before}
    if last["kind"] == INVITE:
        values["state"] = TO_CONTACT
    else:
        values["reminders"] = c["reminders"] - 1
    with session_scope() as session:
        _change(session, company_id, c, **values)
        row = session.get(AcqDraft, last["id"])
        row.state = ACQ_DRAFT_OPEN if row.body or row.edited_body else ACQ_DRAFT_SAVED
        row.used_at = None


def move(company_id, creator_id, data):
    """What happened with a creator: {to: replied | sampled | posted | ended | contacted}.
    `sampled` (the sample arrived) needs {delivered_on, samples}, the total of 达人利润榜.
    `contacted` takes back a reply that was marked by mistake."""
    c, to = _one(company_id, creator_id), data.get("to")
    if to == SAMPLED:
        product = _products(company_id).get(c["product_id"])
        if product is None:
            raise ProductError("成本表里没有这个商品，请先补上，才能算样品成本。")
        acq_creators.save_samples(company_id, {
            "creator": c["handle"], "product": product["row"], "samples": data.get("samples"),
            "delivered_on": data.get("delivered_on") or ""})
    elif to not in (REPLIED, POSTED, ENDED, CONTACTED):
        raise ProductError("没有这个选项。")
    elif to == CONTACTED and (c["state"] != REPLIED or not c["sent"]):
        raise ProductError("没有可以撤销的回复。", 409)
    elif c["state"] == TO_CONTACT and to != ENDED:
        raise ProductError("还没有联系过这个达人。", 409)
    with session_scope() as session:
        if to != SAMPLED:
            _change(session, company_id, c, state=to)
        if c["invite"] and to in (*engine.TALKED, CONTACTED):
            row = session.get(AcqDraft, c["invite"]["id"])
            row.facts_json = acq_drafts.write({**acq_drafts.read(row.facts_json),
                                               "talked": to != CONTACTED})


def save_quota(company_id, text):
    """The seller's own weekly invitation quota, from TikTok. Empty forgets it."""
    text = acq_costs.as_text(text)
    number = acq_costs.plain_number(text) if text else None
    if text and (number is None or number != number.to_integral_value()
                 or not 0 <= number <= MAX_QUOTA):
        raise ProductError("每周额度要填整数，不知道就留空。")
    settings = metrics_store.get_profile(company_id).get("acquisition") or {}
    metrics_store.merge_profile(company_id, {"acquisition": {
        **settings, "invite_quota": None if number is None else int(number)}})


# ---------------------------------------------------------------------------
# For the page
# ---------------------------------------------------------------------------
def _quota(company_id, rules):
    now = datetime.utcnow()
    with session_scope() as session:
        found = [(d.creator_id or f"row {d.id}", d.used_at) for d in session.query(AcqDraft).filter(
            AcqDraft.company_id == company_id, AcqDraft.platform == TIKTOK,
            AcqDraft.kind.in_((INVITE, REMINDER)), AcqDraft.used_at > now - timedelta(days=8))
            if (acq_drafts.read(d.facts_json) or {}).get("quota")]
    limit = (metrics_store.get_profile(company_id).get("acquisition") or {}).get("invite_quota")
    return engine.quota(found, now, limit, rules)


def _lists(company_id, rules):
    """(today's creators, the waiting ones, the finished ones, the quota)."""
    today, quota = operator_items.business_today(), _quota(company_id, rules["rules"])
    now, waiting, over = [], [], []
    for c in _contacts(company_id):
        _place(c, today, rules["rules"], rules["not_posts"])
        (now if c["step"] else over if c["stage"] in engine.OVER else waiting).append(c)
    order = list(engine.STEPS)
    # Creators who answered before come first: they are likelier to, and need no quota.
    now.sort(key=lambda c: (order.index(c["step"]), not (c["talked"] or c["known"]), c["id"]))
    left, shown = quota["left"], []
    for c in now:
        if c["step"] == INVITE and not (c["talked"] or c["known"]):
            left -= 1
            if left < 0:
                waiting.append({**c, "wait_quota": True})
                continue
        shown.append(c)
    far = today + timedelta(days=9999)
    waiting.sort(key=lambda c: (c["stage"] != REPLIED, c["due"] or far, c["id"]))
    over.sort(key=lambda c: (c["stage"] == engine.LOST, c["last_contact_on"] or c["delivered_on"]
                             or today - timedelta(days=9999), c["id"]), reverse=True)
    return shown, waiting, over, quota


def due(company_id):
    """How many creators to write to today, for 总览."""
    return len(_lists(company_id, pack())[0])


def writing(company_id):
    """The creators whose message is still being written, for the page to ask often."""
    minutes = _stuck_minutes()
    with session_scope() as session:
        return [d.creator_id for d in session.query(AcqDraft).filter(
            AcqDraft.company_id == company_id, AcqDraft.platform == TIKTOK,
            AcqDraft.creator_id.isnot(None), AcqDraft.state == ACQ_DRAFT_WRITING)
            if acq_drafts.state(d, minutes)[0] == ACQ_DRAFT_WRITING]


def _message(c, product, material, costs, rules, words_pack):
    """Today's message for the page: its text, and everything wrong with it."""
    d = c["draft"]
    if d is None:
        return {"state": "", "text": "", "problems": [], "error": ""}
    state, error = d["now"]
    body = acq_drafts.read(d["body"]) or {}
    text = _text(d)
    found = engine.check(text, c["step"], c["offer"], {**material, "note": c["note"]},
                         c["handle"], rules, words_pack) if text else []
    if c["offer"] and c["step"] != CHECKIN and text:
        refused = _offer_problem(product, c["offer"]["commission_pct"])
        if refused:
            found.insert(0, {"level": engine.MUST, "text": refused})
    return {"state": state, "error": error, "text": text, "edited": bool(d["edited"]),
            "chinese": "" if d["edited"] else body.get("chinese", ""),
            "problems": found, "must": sum(p["level"] == engine.MUST for p in found),
            "cost": costs.get(d["run_id"])}


def payload(company_id):
    """Everything the 邀请与样品跟进 card shows."""
    rules, words_pack = pack(), acq_listing.pack()
    now, waiting, over, quota = _lists(company_id, rules)
    products = _products(company_id)
    shown = now[:SHOWN]
    codes = {*products, *(c["product_id"] for c in shown)}
    with session_scope() as session:
        materials = {code: _material(session, company_id, code) for code in codes}
        runs = [c["draft"]["run_id"] for c in shown if c["draft"] and c["draft"]["run_id"]]
        costs = {r.id: r.total_cost_yuan for r in session.query(Run).filter(Run.id.in_(runs))}
        O = AcqCreatorOrder             # a video after this day cannot be seen yet
        orders_to = session.query(func.max(O.ordered_on)).filter(
            O.company_id == company_id, O.platform == TIKTOK).scalar()

    def public(c, message=False):
        product = products.get(c["product_id"])
        out = {"id": c["id"], "creator": c["handle"], "note": c["note"], "stage": c["stage"],
               "label": engine.STAGES[c["stage"]], "step": c["step"],
               "step_label": engine.STEPS.get(c["step"], ""), "known": c["known"],
               "product_id": c["product_id"],
               "product": product["name"] if product else c["product_id"],
               "offer": c["offer"], "samples": c["samples"], "due": _iso(c["due"]),
               "last_contact_on": _iso(c["last_contact_on"]),
               "delivered_on": _iso(c["delivered_on"]), "posted_on": _iso(c["posted_on"]),
               "wait_quota": bool(c.get("wait_quota")), "reminded": c["reminders"] > 0,
               "sample_cost": product and product["cost"],
               "can_unsend": _can_unsend(c)}
        if message:
            out["message"] = _message(c, product, materials[c["product_id"]], costs, rules,
                                      words_pack)
        return out

    quota["resets"] = _local(quota["resets"])
    return {
        "today": [public(c, True) for c in shown], "today_count": len(now),
        "waiting": [public(c) for c in waiting[:SHOWN_WAITING]], "waiting_count": len(waiting),
        "over": [public(c) for c in over[:SHOWN]], "over_count": len(over),
        "orders_to": _iso(orders_to), "quota": quota, "rules": rules["rules"], "date": _iso(operator_items.business_today()),
        "active": sorted(c["handle"] for c in [*now, *waiting]),
        "languages": [{"key": k, "label": v[0]} for k, v in rules["languages"].items()],
        "products": [{**p, "facts": materials[code]["facts"],
                      "language": materials[code]["language"]} for code, p in products.items()],
    }


def _iso(value):
    return value and value.isoformat()


def _local(value):
    """A UTC time in the seller's own, to the minute."""
    tz = config.app_timezone()
    value = value.replace(tzinfo=timezone.utc)
    return (value.astimezone(tz) if tz else value).strftime("%Y-%m-%dT%H:%M")
