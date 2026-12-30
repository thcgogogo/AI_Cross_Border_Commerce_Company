"""
chat.py — 聊天 (/chat): one box where the seller asks about their shop and gets a short report.

Two ways to ask:

    ready-made   a button. chat_facts answers from the app's own figures; no model, no key
    typed        a model on the seller's own key finds the right topic and words the answer
                 (chat_agent), in the background, after the seller sends it

A file can be dropped in as well: chat_files reads it and says what it changed, without a model.

Every question with its answer is one `acq_drafts` row of kind `chat`, so no table was added. Its
states are those of acq_drafts: `writing` while the model works, `draft` when the answer is there,
`saved` when it failed. `product_id` holds the ID of the chat, which is the ID of its first
question. The question is in `facts_json` and the answer in `body`, encrypted when the install has
keys; while a model works `edited_body` says what it is looking at. Fusion's conversations are
apart: a chat never appears there.

An answer keeps the figures of its day and says which day that was. Whether the seller has
answered a suggestion since then is read again each time.
"""
import logging
import os
import tempfile
from datetime import datetime

from sqlalchemy import func

from . import (acq_costs, acq_drafts, acq_writer, chat_agent, chat_facts, chat_files, config,
               first_steps, metrics_store, model_keys, pdf_report, providers)
from .acq_actions import DECISIONS
from .acq_costs import ProductError
from .db import session_scope
from .models import (ACQ_ACTION_LATER, ACQ_CHAT, ACQ_DRAFT_OPEN, ACQ_DRAFT_WRITING, RUN_FAILED,
                     RUN_KIND_ACQ_DRAFT, AcqAction, AcqDraft, Run)
from .operator_items import _business_date, business_today

log = logging.getLogger(__name__)
GONE = "没有这个聊天，可能已经删除。"
BUSY = "上一个问题还在回答，请等一会儿。"
UNREADABLE = "（读不出来了，可能是服务器的加密设置变了）"
NO_KEY = ("打字提问要用你自己的阿里云（千问）密钥。请先在「设置」页面填写。"
          "不填也可以用：现成的问题不需要密钥。")


# ---------------------------------------------------------------------------
# The rows
# ---------------------------------------------------------------------------
def _rows(session, company_id, chat_id=None):
    found = session.query(AcqDraft).filter_by(company_id=company_id, kind=ACQ_CHAT)
    return found if chat_id is None else found.filter_by(product_id=str(chat_id))


def _open(session, company_id, chat_id, rules, but=None):
    """The questions of a chat that can take one more, oldest first. [] for a new chat. `but`
    is the one just added."""
    if chat_id is None:
        return []
    rows = _rows(session, company_id, chat_id).filter(AcqDraft.id != (but or 0)).order_by(
        AcqDraft.id).all()
    if not rows:
        raise ProductError(GONE, 404)
    if acq_drafts.state(rows[-1], rules["stuck_minutes"])[0] == ACQ_DRAFT_WRITING:
        raise ProductError(BUSY, 409)
    if len(rows) >= rules["turns"]:
        raise ProductError(f"一个聊天最多 {rules['turns']} 个问题，请开始新的聊天。", 409)
    return rows


def _add(session, company_id, chat_id, facts, **values):
    now = datetime.utcnow()
    row = AcqDraft(company_id=company_id, kind=ACQ_CHAT, platform="", created_at=now,
                   updated_at=now, facts_json=acq_drafts.write(facts), **values)
    session.add(row)
    session.flush()
    row.product_id = str(chat_id or row.id)
    return row


def _facts(row):
    """The question of a row. One that cannot be read any more, because the encryption key has
    changed, keeps its place in the list, so that it can be deleted."""
    return acq_drafts.read(row.facts_json) or {"question": UNREADABLE}


def _dated(answer):
    return {**answer, "date": business_today().isoformat()}


# ---------------------------------------------------------------------------
# Asking
# ---------------------------------------------------------------------------
def ready(company_id, topic, chat_id=None):
    """A ready-made question, answered at once and without a model. Returns the chat's ID."""
    rules = chat_facts.pack()
    if not isinstance(topic, str) or topic not in rules["topics"]:
        raise ProductError("没有这个问题，请刷新页面。")
    with session_scope() as session:
        _open(session, company_id, chat_id, rules["rules"])
    answer = opening(company_id, topic)
    with session_scope() as session:
        row = _add(session, company_id, chat_id, {"question": rules["topics"][topic]["ask"],
                                                  "topic": topic},
                   state=ACQ_DRAFT_OPEN, body=acq_drafts.write(answer))
        return int(row.product_id)


def opening(company_id, topic="today"):
    """The app's own report on one topic, as an answer."""
    report = chat_facts.look(company_id, topic)
    return _dated({"kind": chat_agent.REPORT, "said": None, "note": "",
                   "topics": [chat_facts.short(report, chat_facts.pack()["rules"]["shown"])]})


def files(company_id, uploads, answers, chat_id=None, account_id=None):
    """Files dropped into the chat, [(name, bytes, the day it was saved or None)]. Returns the
    chat's ID, or raises chat_files.Question: then nothing was stored, and the same files come
    again with the seller's answer to it."""
    rules = chat_facts.pack()["rules"]
    if len(uploads) > rules["files"]:
        raise ProductError(f"一次最多传 {rules['files']} 个文件。")
    with session_scope() as session:
        _open(session, company_id, chat_id, rules)
    answer = _dated(chat_files.take(company_id, uploads, answers, account_id))
    names = "、".join(name for name, _raw, _saved in uploads)
    with session_scope() as session:
        row = _add(session, company_id, chat_id, {"question": f"上传文件：{names}", "files": True},
                   state=ACQ_DRAFT_OPEN, body=acq_drafts.write(answer))
        return int(row.product_id)


def _question(value, most):
    text = "\n".join(filter(None, (" ".join(line.split()) for line in value.splitlines()))) \
        if isinstance(value, str) else ""
    if not text:
        raise ProductError("请先写下你的问题。")
    if len(text) > most:
        raise ProductError(f"问题太长，最多 {most} 个字符。")
    return text


def _asked(facts):
    """An earlier question as the model reads it. The name of a file stays here."""
    return "（上传了文件）" if facts.get("files") else facts["question"]


def begin(company_id, question, chat_id=None):
    """Store a typed question for one run to answer. Call it inside `providers.own_keys`.
    Returns what `write` needs; the caller starts it in the background."""
    rules = chat_facts.pack()["rules"]
    question = _question(question, rules["question_chars"])
    name = chat_agent.model()
    if name is None:
        raise acq_drafts.NoModel(NO_KEY)
    with session_scope() as session:
        history = [{"question": _asked(_facts(r)), "answer": chat_agent.plain(answer),
                    "listed": chat_agent.listed(answer)}
                   for r in _open(session, company_id, chat_id, rules)
                   if (answer := acq_drafts.read(r.body))]
    # The run says nothing about the question: its title is not encrypted.
    run_id = metrics_store.create_run(company_id, "聊天提问", kind=RUN_KIND_ACQ_DRAFT)
    try:
        with session_scope() as session:
            if chat_id is not None:         # one after the other, also when two arrive at once
                _rows(session, company_id, chat_id).with_for_update().all()
            row = _add(session, company_id, chat_id, {"question": question},
                       state=ACQ_DRAFT_WRITING, run_id=run_id)
            _open(session, company_id, chat_id, rules, but=row.id)
            turn_id, chat_id = row.id, int(row.product_id)
    except Exception:
        metrics_store.finish_run(run_id, RUN_FAILED)
        raise
    return {"company_id": company_id, "turn_id": turn_id, "chat_id": chat_id, "run_id": run_id,
            "model": name, "question": question, "history": history[-rules["history"]:]}


def _doing(turn_id, run_id):
    """Tells the page what is being looked at."""
    def tell(topic):
        with session_scope() as session:
            session.query(AcqDraft).filter_by(
                id=turn_id, run_id=run_id, state=ACQ_DRAFT_WRITING).update(
                {"edited_body": acq_drafts.write({"topic": topic})}, synchronize_session=False)
    return tell


def write(company_id, chat_id, turn_id, run_id, model, question, history):
    """Answer one question and store the answer. Never raises: the page shows what went wrong."""
    (cost, tally), answer, error = acq_drafts.meter(run_id), None, None
    try:
        rules = chat_facts.pack_for(company_id)
        names = [p["name"] or p["product_id"] for p in acq_costs.list_products(company_id)]
        answer = _dated(chat_agent.answer(
            acq_writer.router(tally), model, question,
            lambda topic, about: chat_facts.look(company_id, topic, about), rules,
            history=history, doing=_doing(turn_id, run_id),
            products=list(dict.fromkeys(names))[:rules["rules"]["products"]]))
    except acq_writer.WriterError as e:
        error = str(e)
    except Exception:  # noqa: BLE001 — a background job has nobody to raise to
        log.exception("chat answer failed for run %s", run_id)
        error = "回答时出错了，请再试一次。"
    acq_drafts.finish(turn_id, run_id, cost[0], answer, error)


def delete(company_id, chat_id):
    with session_scope() as session:
        if not _rows(session, company_id, chat_id).delete(synchronize_session=False):
            raise ProductError(GONE, 404)


# ---------------------------------------------------------------------------
# For the page
# ---------------------------------------------------------------------------
def _chats(session, company_id, most):
    """The newest chats, by their first question."""
    chat = AcqDraft.product_id
    newest = [int(i) for (i,) in _rows(session, company_id).with_entities(chat).group_by(chat)
              .order_by(func.max(AcqDraft.id).desc()).limit(most)]
    rows = {r.id: r for r in _rows(session, company_id).filter(AcqDraft.id.in_(newest))}
    return [{"id": i, "title": _facts(rows[i])["question"][:60],
             "date": _business_date(rows[i].created_at).isoformat()} for i in newest if i in rows]


def _key(company_id):
    """Whether typed questions can be answered, and by whom they are paid."""
    out = {"ready": False, "reason": NO_KEY, "local": config.local_model_mode()}
    try:
        with providers.own_keys(model_keys.of(company_id)):
            ready = chat_agent.model() is not None
    except ProductError as e:                       # a key that cannot be read
        return {**out, "reason": str(e)}
    return {**out, "ready": True, "reason": ""} if ready else out


def _start(company_id):
    """Today's summary. Every other page is reached from this one, so a summary that fails must
    not take the page with it."""
    try:
        return opening(company_id)
    except Exception:                                                   # noqa: BLE001
        log.exception("today's summary failed on the chat page")
        return _dated({"kind": chat_agent.REPORT, "said": None, "note": "",
                       "topics": [chat_facts.failed("today")]})


def _first_steps(company_id, texts, opening):
    """The list of a new seller, or None: the page is whole without it. On an empty shop it says
    what today's summary would say, so it stands in its place; `also` is what only that one has."""
    try:
        steps = first_steps.payload(company_id, texts)
    except Exception:                                                   # noqa: BLE001
        log.exception("the list of first steps failed on the chat page")
        return None
    today = opening["topics"][0]
    if steps:
        steps["instead"] = today["headline"] == chat_facts.NOTHING
        steps["also"] = [n for n in today["notes"] if n not in chat_facts.BEGIN]
    return steps


def home(company_id):
    """What the page needs before anything is asked."""
    rules, opening_ = chat_facts.pack_for(company_id), _start(company_id)
    with session_scope() as session:
        chats = _chats(session, company_id, rules["rules"]["chats"])
    return {"key": _key(company_id), "chats": chats, "opening": opening_,
            "start": _first_steps(company_id, rules["start"], opening_),
            "notice": model_keys.standing_notice(company_id),
            "question_chars": rules["rules"]["question_chars"], "pages": rules["pages"],
            "names": {**{label: href for href, label, _what in rules["pages"]}, **rules["names"]},
            "outside": model_keys.pages(),
            "files": rules["start"]["file"]["files"],       # what can be dropped in: also after the first steps
            "questions": [{"topic": key, "ask": t["ask"], "group": t["group"]}
                          for key, t in rules["topics"].items()]}


def _answered(session, company_id, answers):
    """{key: the seller's answer} of every suggestion in these answers."""
    keys = {item["key"] for a in answers for t in a["topics"] for item in t["items"] if item["key"]}
    today = business_today()
    return {a.action_key: DECISIONS[a.state] for a in session.query(AcqAction).filter(
        AcqAction.company_id == company_id, AcqAction.action_key.in_(keys))
        if a.state != ACQ_ACTION_LATER or a.snooze_until > today} if keys else {}


def read(company_id, chat_id):
    """One chat with every question and answer, for the page to ask again while one is written."""
    rules, turns = chat_facts.pack(), []
    with session_scope() as session:
        rows = _rows(session, company_id, chat_id).order_by(AcqDraft.id).all()
        if not rows:
            raise ProductError(GONE, 404)
        costs = dict(session.query(Run.id, Run.total_cost_yuan).filter(
            Run.id.in_([r.run_id for r in rows if r.run_id])))
        for r in rows:
            state, error = acq_drafts.state(r, rules["rules"]["stuck_minutes"])
            facts, answer = _facts(r), acq_drafts.read(r.body)
            doing = acq_drafts.read(r.edited_body) if state == ACQ_DRAFT_WRITING else None
            turns.append({
                "id": r.id, "question": facts["question"], "ready": "topic" in facts,
                "state": state, "error": error, "answer": answer, "cost": costs.get(r.run_id),
                "doing": rules["topics"].get((doing or {}).get("topic"), {}).get("title", "")})
        answered = _answered(session, company_id, [t["answer"] for t in turns if t["answer"]])
    return {"id": chat_id, "turns": turns, "answered": answered,
            "today": business_today().isoformat(),
            "writing": any(t["state"] == ACQ_DRAFT_WRITING for t in turns)}


# ---------------------------------------------------------------------------
# One answer as a PDF
# ---------------------------------------------------------------------------
def _markdown(answer, answered):
    """An answer as it is on the page, for pdf_report."""
    out = []
    if answer.get("read"):
        out += ["## 读入的文件", *(f"- **{r['label']}**（{'、'.join(r['names'])}）：{r['text']}"
                               for r in answer["read"])]
    if answer.get("others"):
        out += ["## 没有读入的文件", *(f"- {o['name']}：{o['text']}" for o in answer["others"])]
    if answer.get("changes"):
        out += ["## 和上传前比", *(f"- {c}" for c in answer["changes"])]
    said = "".join(words for _kind, words in answer.get("said") or [])
    for t in answer["topics"]:
        out += [f"## {t['title']}", f"**{t['headline']}**"]
        if said:
            out.append(f"AI 说明：{said}")
            said = ""
        for i in t["items"]:
            mine = answered.get(i["key"]) or i["answered"]
            out += [f"### {i['name']}：{i['verdict']}",
                    *(i[k] for k in ("where", "why", "how", "hold") if i[k]),
                    *(f"- {f['label']}：{f['value']}" for f in i["figures"]),
                    *([f"你的回答：{mine}"] if mine else [])]
        if t["more"]:
            out.append(f"还有 {t['more']} 条没有列出。")
        if t["notes"]:
            out += ["### 要注意", *(f"- {n}" for n in t["notes"])]
        out += [f"依据：{b}" for b in t["basis"]]
    return "\n\n".join(out)


def pdf(company_id, chat_id, turn_id):
    """(bytes, file name) of one answer. Made when it is asked for; no copy is kept."""
    with session_scope() as session:
        row = _rows(session, company_id, chat_id).filter_by(id=turn_id).one_or_none()
        answer = acq_drafts.read(row.body) if row else None
        if not answer or not answer["topics"]:
            raise ProductError("没有这份报告，请刷新页面。", 404)
        question = _facts(row)["question"]
        text = _markdown(answer, _answered(session, company_id, [answer]))
    look, name = metrics_store.get_branding(company_id), metrics_store.get_profile(company_id)
    logo = look["logo_path"]
    fd, path = tempfile.mkstemp(prefix="chat-", suffix=".pdf")
    os.close(fd)
    try:
        pdf_report.build_report_pdf(
            out_path=path, markdown_text=text, report_title=" ".join(question.split())[:80],
            company_name=(name.get("company_name") or "").strip() or "本公司",
            period_label=f"数据日期：{answer['date']}", brand_color=look["brand_color"],
            logo_path=logo and os.path.join(metrics_store.PROJECT_ROOT, logo))
        with open(path, "rb") as fh:
            return fh.read(), f"聊天报告-{answer['date']}.pdf"
    finally:
        os.unlink(path)
