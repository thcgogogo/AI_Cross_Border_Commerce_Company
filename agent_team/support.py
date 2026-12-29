"""
support.py — messages between a seller and the owner of the site: 给站点所有者留言 in the app, and
"Messages" on /owner. One conversation per account, in `support_messages`, encrypted like the chats.

The seller writes Chinese and sees before sending what goes along: the page and the code of the
error, never figures or files. The owner reads English. A click has a model translate one message or
one answer; the owner's account pays for it (model_keys.payer), and the page of the seller says that
this may happen. A text is translated once: the result is stored, and `_translate` lets one
translation run at a time on the whole site.

An answer is written in English and translated, and the owner sees the Chinese before it goes out.
Until then it is a row marked MESSAGE_UNSENT, at most one per account, which the seller sees neither
here nor in the copy of the data. What is sent is the stored row, so it is what the owner saw. The
seller reads the Chinese with the English below it, and gets an email that says only that there is
an answer: mail services in China refuse mail with words like WeChat or QQ in it, and the text is
nobody else's business.

What the seller reads is Chinese, what the owner reads is English.
"""
import hashlib
import re
import time
from datetime import datetime, timedelta

from sqlalchemy import or_

from . import (access, account_mail, acq_drafts, acq_writer, crypto, marks, metrics_store,
               model_keys, providers)
from .acq_costs import ProductError
from .db import session_scope
from .models import (MESSAGE_UNSENT, RUN_FAILED, RUN_KIND_ACQ_DRAFT, RUN_SUCCEEDED, Account,
                     SupportMessage)

CHARS = 2000                        # of one message or answer
PER_HOUR = 10                       # messages of one account
SHOWN = 100                         # of one conversation, the newest
_PAGE = re.compile(r"/[A-Za-z0-9/_-]{0,63}")
_CODE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_BUSY, _LONGEST = "support:translating", 60         # seconds one translation may take

NO_MODEL = ("There is no AI model to translate with: put a key in the .env file (see docs/ops.md). "
            "You can still send your answer as you wrote it.")
NOT_TRANSLATED = "The AI provider refused the call or did not answer. Nothing is lost: please try again."


def _open_text(text):
    plain = crypto.decrypt_string_strict(text) if text else None
    return "(this text cannot be decrypted)" if text and plain is None else plain


def _mine(session, account_id):
    return session.query(SupportMessage).filter(SupportMessage.account_id == str(account_id))


def _sent():
    return or_(SupportMessage.page.is_(None), SupportMessage.page != MESSAGE_UNSENT)


# ---------------------------------------------------------------------------
# The seller
# ---------------------------------------------------------------------------
def conversation(account_id):
    """What the seller sees: {messages, unread, chars}."""
    with session_scope() as s:
        rows = _mine(s, account_id).filter(_sent()).order_by(
            SupportMessage.created_at.desc(), SupportMessage.id.desc()).limit(SHOWN).all()
        return {"messages": [{"from_owner": r.from_owner, "text": _open_text(r.body),
                              # The words of the owner; a translation of the seller's own stays away.
                              "original": _open_text(r.translation) if r.from_owner else None,
                              "at": access._iso(r.created_at)} for r in reversed(rows)],
                "unread": sum(r.from_owner and r.read_at is None for r in rows), "chars": CHARS}


def write(account_id, text, page=None, code=None):
    """Store a message of the seller. `page` and `code` are kept only when they look like one."""
    text = text.strip() if isinstance(text, str) else ""
    if not text:
        raise ProductError("请先写下要说的话。")
    if len(text) > CHARS:
        raise ProductError(f"留言太长，最多 {CHARS} 个字。")
    with session_scope() as s:
        if _mine(s, account_id).filter(
                SupportMessage.from_owner.is_(False),
                SupportMessage.created_at > datetime.utcnow() - timedelta(hours=1)).count() >= PER_HOUR:
            raise ProductError(f"一小时最多发 {PER_HOUR} 条留言。请晚一点再写，或者把要说的写在一条里。", 429)
        s.add(SupportMessage(
            account_id=account_id, body=crypto.encrypt_string(text),
            page=page if isinstance(page, str) and _PAGE.fullmatch(page) else None,
            error_code=code if isinstance(code, str) and _CODE.fullmatch(code) else None))


def read(account_id, by_owner=False):
    """The seller has seen the answers, or the owner the messages."""
    with session_scope() as s:
        _mine(s, account_id).filter(
            SupportMessage.from_owner.is_(not by_owner), SupportMessage.read_at.is_(None),
            _sent()).update({"read_at": datetime.utcnow()}, synchronize_session=False)


# ---------------------------------------------------------------------------
# The owner
# ---------------------------------------------------------------------------
def conversations():
    """Every conversation, the one with the newest message first."""
    with session_scope() as s:
        accounts = {a.id: a for a in s.query(Account)}
        found = {}
        for r in s.query(SupportMessage).order_by(SupportMessage.created_at, SupportMessage.id):
            if r.account_id in accounts:
                found.setdefault(r.account_id, []).append(r)
        out = []
        for account_id, rows in found.items():
            sent = [r for r in rows if r.page != MESSAGE_UNSENT]
            draft = next((r for r in rows if r.page == MESSAGE_UNSENT), None)
            if not sent:
                continue
            a = accounts[account_id]
            out.append({
                "account": a.id, "email": a.email or "", "name": a.name or "", "last": access._iso(sent[-1].created_at),
                "unread": sum(not r.from_owner and r.read_at is None for r in sent),
                "messages": [{"id": r.id, "from_owner": r.from_owner, "text": _open_text(r.body),
                              "english": _open_text(r.translation), "page": r.page,
                              "code": r.error_code, "at": access._iso(r.created_at),
                              "read": access._iso(r.read_at)} for r in sent[-SHOWN:]],
                "draft": draft and {"id": _version(draft), "text": _open_text(draft.body),
                                    "english": _open_text(draft.translation)}})
        out.sort(key=lambda c: c["last"], reverse=True)
        return {"conversations": out, "chars": CHARS, "mail": account_mail.on()}


def _account(session, account_id):
    """The seller the owner writes to: somebody who wrote first."""
    account = session.get(Account, account_id) if isinstance(account_id, str) else None
    if account is None or not _mine(session, account_id).filter(
            SupportMessage.from_owner.is_(False)).first():
        raise access.Refused("There is no such conversation.", 404)
    return account


def _ask(company_id, text, into):
    """One translation, paid for by the owner's account and recorded like every use of a model."""
    try:
        who = model_keys.payer(company_id, own=True)
    except ProductError:
        raise access.Refused("Your key in Settings cannot be read. Please enter it again.", 503)
    with providers.paid_by(who):
        name = acq_writer.model()
        if name is None:
            raise access.Refused(NO_MODEL, 409)
        # The run says nothing about the message: its title is not encrypted.
        run_id = metrics_store.create_run(company_id, "Translation", kind=RUN_KIND_ACQ_DRAFT)
        cost, tally = acq_drafts.meter(run_id)
        done = None
        try:
            with providers.request_deadline(time.monotonic() + _LONGEST):
                done = acq_writer.translate(acq_writer.router(tally), name, text, into)
        except acq_writer.WriterError:
            raise access.Refused(NOT_TRANSLATED, 502)
        finally:
            metrics_store.finish_run(run_id, RUN_SUCCEEDED if done else RUN_FAILED,
                                     total_cost_yuan=round(cost[0], 4))
    return done


def _translate(company_id, known, text, into, keep):
    """`known()`, the translation that is stored already; else ask a model for one and `keep` it."""
    if known():
        return
    now = datetime.utcnow()
    if not marks.claim(_BUSY, now, now + timedelta(seconds=_LONGEST + 30)):
        raise access.Refused("Another translation is still running. Please try again in a minute.", 409)
    try:
        if not known():                     # the one before may have been for this text
            keep(_ask(company_id, text, into))
    finally:
        marks.put(_BUSY, datetime.utcnow())


def translate(company_id, message_id):
    """Put a seller's message into English."""
    with session_scope() as s:
        row = s.get(SupportMessage, message_id) if isinstance(message_id, int) else None
        if row is None or row.from_owner:
            raise access.Refused("There is no such message.", 404)
        text = _open_text(row.body)

    def known():
        with session_scope() as s:
            return s.query(SupportMessage.translation).filter_by(id=message_id).scalar()

    def keep(done):
        with session_scope() as s:
            s.query(SupportMessage).filter_by(id=message_id).update(
                {"translation": crypto.encrypt_string(done)}, synchronize_session=False)
    _translate(company_id, known, text, "English", keep)


def _answer(text):
    text = text.strip() if isinstance(text, str) else ""
    if not text:
        raise access.Refused("Please write an answer first.")
    if len(text) > CHARS:
        raise access.Refused(f"The answer is too long: {CHARS} characters at most.")
    return text


def _unsent(session, account_id):
    return _mine(session, account_id).filter(SupportMessage.page == MESSAGE_UNSENT)


def prepare(company_id, account_id, text):
    """Put the owner's answer into Chinese, to look at before it is sent."""
    text = _answer(text)
    with session_scope() as s:
        _account(s, account_id)

    def known():
        with session_scope() as s:
            row = _unsent(s, account_id).first()
            return bool(row) and _open_text(row.translation) == text

    def keep(done):
        with session_scope() as s:
            _unsent(s, account_id).delete(synchronize_session=False)
            s.add(SupportMessage(account_id=account_id, from_owner=True, page=MESSAGE_UNSENT,
                                 body=crypto.encrypt_string(done),
                                 translation=crypto.encrypt_string(text)))
    _translate(company_id, known, text, "Simplified Chinese", keep)


def _version(row):
    """Names a draft by its text: a new one may get the number of the one it replaced."""
    return hashlib.sha256(f"{_open_text(row.body)}\0{_open_text(row.translation)}".encode()).hexdigest()


def send(account_id, draft=None, text=None):
    """Send the answer that was translated (`draft`, as `conversations` named it), or one as it was
    written (`text`). Returns what became of the email to the seller: {sent, why}."""
    now = datetime.utcnow()
    with session_scope() as s:
        account = _account(s, account_id)
        to = {"email": account.email, "status": account.status}
        if draft is None:
            s.add(SupportMessage(account_id=account_id, from_owner=True, created_at=now,
                                 body=crypto.encrypt_string(_answer(text))))
            _unsent(s, account_id).delete(synchronize_session=False)
        else:
            row = _unsent(s, account_id).first()
            if row is None or _version(row) != draft or not _unsent(s, account_id).filter(
                    SupportMessage.id == row.id, SupportMessage.body == row.body).update(
                        {"page": None, "created_at": now}, synchronize_session=False):
                raise access.Refused("This answer was already sent, or replaced by a newer one.", 409)
        # Who answers has read what was asked.
        _mine(s, account_id).filter(
            SupportMessage.from_owner.is_(False), SupportMessage.read_at.is_(None)).update(
                {"read_at": now}, synchronize_session=False)
    if not account_mail.on():
        return {"sent": False, "why": account_mail.NOT_SET_UP}
    return account_mail.answered(to)
