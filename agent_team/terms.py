"""
terms.py — 使用条款, the terms of use every seller accepts before they work on somebody else's site.

The text sellers accept is docs/terms.md, in Chinese; docs/terms.en.md says the same in English, for the
owner and a lawyer. Its version is the date in acquisition_packs/terms.yaml, and a new date asks
everybody again. What only the owner knows (name, address, contact, law) comes from the settings and
stands in the text as a named gap until it is filled in.

    in_force()   whether sellers are asked: on a server (config.terms_of_use), and only while the
                 text has no open point. Until then nobody can accept it, and the owner page says
                 what is missing (`open_points`).
    needed()     whether this account still has to accept. Never the owner: they are the terms of
                 the owner.

An acceptance is a row of `terms_acceptances`: account, version, time. Rows are only ever added; they
go with the account when it is deleted. What an account may do without one is in app._terms_first.
"""
import functools
import hashlib
import os
import re

from . import acq_costs, config, metrics_store
from .customers import CustomerStore
from .db import session_scope
from .models import Account, TermsAcceptance

CHINESE, ENGLISH = "terms.md", "terms.en.md"
DOCS = os.path.join(metrics_store.PROJECT_ROOT, "docs")
# What the text needs from the owner: its name there, the setting, and what is missing in both
# languages.
GAPS = (
    ("operator", "TERMS_OPERATOR", config.terms_operator, "站点所有者的姓名或公司名",
     "your full name, or the name of your company"),
    ("address", "TERMS_ADDRESS", config.terms_address, "站点所有者的地址", "your postal address"),
    ("contact", "SITE_CONTACT", config.site_contact, "联系方式",
     "how sellers can reach you, such as an email address"),
    ("law", "TERMS_LAW", config.terms_law, "适用哪里的法律，争议由哪里的法院处理",
     "which law applies and which courts decide, as your lawyer words it, in Chinese"),
)


@functools.lru_cache(maxsize=1)
def pack():
    return acq_costs.need(acq_costs.load_yaml("terms"), "terms", ("version", "fingerprint"))


def version():
    """The date of the text that is in force."""
    return str(pack()["version"])


@functools.lru_cache(maxsize=2)
def _fingerprint(path, _changed):
    with open(path, encoding="utf-8") as fh:
        return hashlib.sha256(fh.read().encode()).hexdigest()[:16]


def fingerprint():
    """Of the Chinese text as it is now."""
    path = os.path.join(DOCS, CHINESE)
    return _fingerprint(path, os.stat(path).st_mtime_ns)


def validate_pack():
    """Called at boot."""
    if len(version()) > 16:
        raise acq_costs.PackError("terms.yaml: the version is longer than its column")
    for name in (CHINESE, ENGLISH):
        if not os.path.isfile(os.path.join(DOCS, name)):
            raise acq_costs.PackError(f"docs/{name} is missing")


def text(name):
    """One of the two texts, as Markdown, with what the owner filled in."""
    with open(os.path.join(DOCS, name), encoding="utf-8") as fh:
        out = fh.read()
    known = {"version": version()}
    for key, _setting, value, chinese, english in GAPS:
        missing = f"【{chinese}：还没有填写】" if name == CHINESE else f"[NOT FILLED IN YET: {english}]"
        known[key] = " ".join(value().split()) or missing
    return re.sub(r"\{\{(\w+)\}\}", lambda m: known[m.group(1)], out)


def open_points():
    """What keeps sellers from being asked, in English for the owner: gaps, a text that was changed
    under an old date, and settings with which a sentence of it would be untrue."""
    out = [f"{setting} is empty: {english}." for _key, setting, value, _zh, english in GAPS
           if not value()]
    if fingerprint() != str(pack()["fingerprint"]):
        out.append("docs/terms.md was changed. Put the day of the change and the fingerprint "
                   f"{fingerprint()} into agent_team/acquisition_packs/terms.yaml, so that every "
                   "seller is asked again.")
    if not config.sellers_pay():
        out.append("The terms say that every seller's own Alibaba key pays for the AI, but "
                   "SELLERS_PAY_FOR_AI is off.")
    if not config.own_mailbox_for_reminders():
        out.append("The terms say that the site never writes to a seller's customers, but "
                   "OWN_MAILBOX_FOR_REMINDERS is off.")
    return out


def in_force():
    return config.terms_of_use() and not open_points()


def _newest(session, account_id):
    return session.query(TermsAcceptance.version, TermsAcceptance.created_at).filter_by(
        account_id=str(account_id)).order_by(TermsAcceptance.id.desc()).first()


def needed(account_id):
    """Whether this account has to accept the terms before it goes on."""
    if not in_force() or account_id == CustomerStore().owner_id():
        return False
    with session_scope() as session:
        newest = _newest(session, account_id)
    return newest is None or newest.version != version()


def accept(account_id, seen):
    """The account accepts the version it has `seen`. Returns whether that is the one in force."""
    if not in_force() or seen != version():
        return False
    if needed(account_id):
        with session_scope() as session:
            session.add(TermsAcceptance(account_id=str(account_id), version=version()))
    return True


def standing(account_id):
    """For the pages of a seller: {version, needed, accepted, at}. `accepted` is an older version, or
    this one. None where nobody is asked."""
    if not in_force() or account_id == CustomerStore().owner_id():
        return None
    with session_scope() as session:
        newest = _newest(session, account_id)
    return {"version": version(), "needed": newest is None or newest.version != version(),
            "accepted": newest and newest.version, "at": newest and _iso(newest.created_at)}


def _iso(at):
    return at.isoformat() + "Z"


def overview():
    """For the owner page: whether sellers are asked, what is open, and who accepted what."""
    owner = CustomerStore().owner_id()
    with session_scope() as session:
        newest = {row.account_id: row for row in session.query(TermsAcceptance).order_by(
            TermsAcceptance.id)}
        accounts = [{"email": a.email or "", "version": got and got.version,
                     "at": got and _iso(got.created_at), "current": bool(got and got.version == version())}
                    for a in session.query(Account).order_by(Account.created_at, Account.id)
                    if a.id != owner for got in [newest.get(a.id)]]
    return {"wanted": config.terms_of_use(), "in_force": in_force(), "version": version(),
            "open": open_points(), "copies": bool(config.backup_remote()), "accounts": accounts}
