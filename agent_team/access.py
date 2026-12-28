"""
access.py — who may come in, decided by the owner of the site on /owner.

  links      a one-time link to join (`invite`) or to set a new password (`reset`). The owner copies
             it to the seller; the app sends nothing. Its secret stands after the "#" of the address
             (/login#invite=…), which no browser sends to a server, so it is in no log; the page
             posts it in a body. Only its hash is stored. Used, withdrawn, replaced, too old, of
             the other kind and never made all give the same answer (LinkGone).
  history    what the audit log knows about an account: sign-ins, password changes and what the
             owner did. The owner's actions are stored as "block cus_…" or "invite link:12", so the
             log never names an address that a deleted account took with it.

Blocking itself is `CustomerStore.set_blocked`; app._current_customer, the timed work and
delivery.py ask for it. The texts here are English, because only the owner reads them.
"""
import hashlib
import re
import secrets
from datetime import datetime, timedelta
from urllib.parse import urlparse

from sqlalchemy import and_, exists, func, or_, update
from sqlalchemy.orm import aliased

from . import config, metrics_store
from .db import session_scope
from .models import (ACCOUNT_SUSPENDED, AUDIT_ADMIN, AUDIT_LOGIN, AUDIT_PASSWORD_CHANGE,
                     LINK_INVITE, LINK_RESET, Account, AccountLink, AuditLog)

KEEP_DEAD_LINKS = timedelta(days=30)    # an address that never joined is not kept for ever
NEWEST = 200                            # lines of a history

# Notes of the audit log that the history tells apart. Written by app.py.
IN_SETTINGS, BY_LINK = "changed in settings", "set with a reset link"
_NOTES = {IN_SETTINGS: "Changed the password in Settings",
          BY_LINK: "Set a new password with a reset link"}
_OWN = {AUDIT_LOGIN: "Signed in", AUDIT_PASSWORD_CHANGE: "Got a new password"}
_DID = {"invite": "You invited {}", "withdraw": "You withdrew the invitation for {}",
        "block": "You blocked {}", "unblock": "You unblocked {}",
        "reset": "You made a reset link for {}"}
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_TOKEN = re.compile(r"[0-9a-f]{64}")


class LinkGone(Exception):
    """The link does not work. Why is not said."""


class Refused(Exception):
    """The owner asked for something that cannot be done; the text says why."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# Links
# ---------------------------------------------------------------------------
def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _newest():
    """The condition for the newest link of its kind for its address."""
    later = aliased(AccountLink)
    return ~exists().where(later.kind == AccountLink.kind, later.email == AccountLink.email,
                           later.id > AccountLink.id)


def _works(kind, token):
    """The condition for the one link of this kind that `token` opens now."""
    if kind not in (LINK_INVITE, LINK_RESET) or not (
            isinstance(token, str) and _TOKEN.fullmatch(token)):
        raise LinkGone()
    return and_(AccountLink.token_hash == _hash(token),
                AccountLink.kind == kind, AccountLink.used_at.is_(None),
                AccountLink.cancelled_at.is_(None), AccountLink.expires_at > datetime.utcnow(),
                _newest())


def _make(kind, email, lasts, account_id=None):
    """A new link; the older one of this kind for this address stops working. The address of
    the page comes from APP_BASE_URL, never from the request."""
    token = secrets.token_hex(32)       # letters and digits only: a chat app cuts off a last "-"
    now = datetime.utcnow()
    with session_scope() as s:
        row = AccountLink(kind=kind, email=email, account_id=account_id, token_hash=_hash(token),
                          created_at=now, expires_at=now + lasts)
        s.add(row)
        s.flush()
        return {"id": row.id, "email": email, "until": _iso(row.expires_at),
                "link": f"{config.app_base_url()}/login#{kind}={token}"}


def invite(email):
    """A link for somebody without an account. Asked again for the same address, a new one."""
    email = email.strip().lower() if isinstance(email, str) else ""
    if not _EMAIL.fullmatch(email) or len(email) > 320:
        raise Refused("This is not an email address.")
    with session_scope() as s:
        if s.query(Account.id).filter(Account.email == email).first():
            raise Refused("This address already has an account.", 409)
    return _make(LINK_INVITE, email, timedelta(days=config.invite_days()))


def reset(account):
    """A link with which the seller sets a new password."""
    return _make(LINK_RESET, account["email"], timedelta(hours=config.reset_link_hours()),
                 account["id"])


def withdraw(link_id):
    """An invitation stops working. One that is too old leaves the list this way."""
    with session_scope() as s:
        done = s.execute(update(AccountLink).where(
            AccountLink.id == link_id, AccountLink.kind == LINK_INVITE,
            AccountLink.used_at.is_(None), AccountLink.cancelled_at.is_(None))
            .values(cancelled_at=datetime.utcnow()))
        if done.rowcount != 1:
            raise Refused("This invitation is used or withdrawn already.", 409)


def look(kind, token):
    """Whose link it is, without using it: {email, account_id}. Raises LinkGone."""
    with session_scope() as s:
        row = s.query(AccountLink).filter(_works(kind, token)).one_or_none()
        if row is None:
            raise LinkGone()
        return {"email": row.email, "account_id": row.account_id}


def _use(kind, token):
    """What takes the link inside the transaction that does what the link is for: two uses at
    the same moment end in one, and a link is not lost when the rest fails."""
    def take(session, account_id):
        done = session.execute(update(AccountLink).where(_works(kind, token)).values(
            used_at=datetime.utcnow(), account_id=account_id)
            .execution_options(synchronize_session=False))
        if done.rowcount != 1:
            raise LinkGone()
    return take


def join(store, token, name, password, company=None):
    """The account an invitation is for. The address is that of the invitation. Raises LinkGone,
    or ValueError when the address got an account in another way."""
    return store.create_account(name, look(LINK_INVITE, token)["email"], password,
                                company=company, within=_use(LINK_INVITE, token))


def new_password(store, token, password):
    """Set a new password with a reset link and end every session. Raises LinkGone."""
    account = store.set_password(look(LINK_RESET, token)["account_id"], password,
                                 sign_out=True, within=_use(LINK_RESET, token))
    if account is None:
        raise LinkGone()
    return account


def prune():
    """Forget links that stopped working long ago. A used invitation stays with its account."""
    with session_scope() as s:
        s.query(AccountLink).filter(
            AccountLink.expires_at < datetime.utcnow() - KEEP_DEAD_LINKS,
            or_(AccountLink.used_at.is_(None), AccountLink.kind != LINK_INVITE)
        ).delete(synchronize_session=False)


# ---------------------------------------------------------------------------
# What the owner sees
# ---------------------------------------------------------------------------
def _iso(at):
    return at.isoformat() + "Z" if at else None


def overview(owner_id):
    """Every account, the invitations nobody has used, and the address the links start with.
    Signing up signs in as well, so that day counts until there is a later sign-in."""
    base = config.app_base_url()
    now = datetime.utcnow()
    with session_scope() as s:
        seen = dict(s.query(AuditLog.account_id, func.max(AuditLog.created_at)).filter(
            AuditLog.action == AUDIT_LOGIN).group_by(AuditLog.account_id).all())
        accounts = [{"id": a.id, "email": a.email or "", "name": a.name or "",
                     "company": a.company or "", "joined": _iso(a.created_at),
                     "last_sign_in": _iso(seen.get(a.id) or a.created_at),
                     "blocked": a.status == ACCOUNT_SUSPENDED, "owner": a.id == owner_id}
                    for a in s.query(Account).order_by(Account.created_at, Account.id)]
        waiting = s.query(AccountLink).filter(
            AccountLink.kind == LINK_INVITE, AccountLink.used_at.is_(None),
            AccountLink.cancelled_at.is_(None), _newest(),
            ~exists().where(Account.email == AccountLink.email)).order_by(AccountLink.id.desc())
        return {"accounts": accounts,
                "invitations": [{"id": w.id, "email": w.email, "made": _iso(w.created_at),
                                 "until": _iso(w.expires_at), "expired": w.expires_at <= now}
                                for w in waiting],
                "address": base,
                "local": urlparse(base).hostname in ("127.0.0.1", "localhost", "::1")}


def record(owner, did, target, ip=None):
    """Write down what the owner did: `target` is the id of an account or "link:<number>"."""
    metrics_store.write_audit(owner["id"], AUDIT_ADMIN, ip, detail=f"{did} {target}")


def history(account_id):
    """[{at, what}] of one account, the newest first. For the owner's own account, everything
    the owner did. Downloads stay out: their notes hold file names."""
    with session_scope() as s:
        emails = dict(s.query(Account.id, Account.email).all())
        links = s.query(AccountLink.id, AccountLink.email, AccountLink.account_id).filter(
            AccountLink.kind == LINK_INVITE).all()
        about = [f"{did} {account_id}" for did in _DID] + [
            f"{did} link:{n}" for n, _email, of in links if of == account_id for did in _DID]
        joined = s.query(Account.created_at).filter(Account.id == account_id).scalar()
        rows = s.query(AuditLog.created_at, AuditLog.action, AuditLog.detail).filter(or_(
            and_(AuditLog.account_id == account_id,
                 AuditLog.action.in_([AUDIT_LOGIN, AUDIT_PASSWORD_CHANGE, AUDIT_ADMIN])),
            and_(AuditLog.action == AUDIT_ADMIN, AuditLog.detail.in_(about))
        )).order_by(AuditLog.id.desc()).limit(NEWEST).all()
    emails.update({f"link:{n}": email for n, email, _of in links})
    out = []
    for at, action, detail in rows:
        if action == AUDIT_ADMIN:
            did, _, target = (detail or "").partition(" ")
            what = _DID[did].format(emails.get(target) or "an account that is gone") if (
                did in _DID) else None      # a note of an older version
        else:
            what = _NOTES.get(detail, _OWN[action])
        if what:
            out.append({"at": _iso(at), "what": what})
    if joined and len(rows) < NEWEST:
        out.append({"at": _iso(joined), "what": "Signed up"})
    return sorted(out, key=lambda line: line["at"], reverse=True)     # an invitation comes first
