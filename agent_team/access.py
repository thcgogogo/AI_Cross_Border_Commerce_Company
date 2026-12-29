"""
access.py — who may come in, decided by the owner of the site on /owner.

  links      a one-time link to join (`invite`) or to set a new password (`reset`), which the owner
             copies to the seller or, an invitation, has mailed; and the one a seller asks for with
             忘记密码 (`forgot`), which only ever goes to the mailbox of the account (account_mail.py).
             Its secret stands after the "#" of the address (/login#invite=…), which no browser sends
             to a server, so it is in no log; the page posts it in a body. Only its hash is stored.
             Used, withdrawn, replaced, too old, of the other kind and never made all give the same
             answer (LinkGone).
  history    what the audit log knows about an account: sign-ins, password changes and what the
             owner did. The owner's actions are stored as "block cus_…" or "invite link:12", so the
             log never names an address that a deleted account took with it.

Blocking itself is `CustomerStore.set_blocked`; app._current_customer, the timed work and
delivery.py ask for it. The texts here are English, because only the owner reads them.
"""
import hashlib
import re
import secrets
import threading
from datetime import datetime, timedelta
from urllib.parse import urlparse

from sqlalchemy import and_, exists, func, or_, update
from sqlalchemy.orm import aliased

from . import config, metrics_store
from .db import session_scope
from .models import (ACCOUNT_SUSPENDED, AUDIT_ADMIN, AUDIT_LOGIN, AUDIT_PASSWORD_CHANGE,
                     LINK_FORGOT, LINK_INVITE, LINK_RESET, Account, AccountLink, AuditLog)

KEEP_DEAD_LINKS = timedelta(days=30)    # an address that never joined is not kept for ever
NEWEST = 200                            # lines of a history

# Notes of the audit log that the history tells apart. Written by app.py.
IN_SETTINGS, BY_LINK = "changed in settings", "set with a reset link"
_NOTES = {IN_SETTINGS: "Changed the password in Settings",
          BY_LINK: "Set a new password with a reset link"}
_OWN = {AUDIT_LOGIN: "Signed in", AUDIT_PASSWORD_CHANGE: "Got a new password"}
_DID = {"invite": "You invited {}", "withdraw": "You withdrew the invitation for {}",
        "block": "You blocked {}", "unblock": "You unblocked {}",
        "reset": "You made a reset link for {}", "room": "You changed the storage limit of {}"}
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_TOKEN = re.compile(r"[0-9a-f]{64}")
_PASSWORD_KINDS = (LINK_RESET, LINK_FORGOT)     # both open the page for a new password
_ASKING = threading.Lock()
A_DAY = timedelta(days=1)


class LinkGone(Exception):
    """The link does not work. Why is not said."""


class Refused(Exception):
    """The owner asked for something that cannot be done; the text says why."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class TooMany(Exception):
    """No more mails for this address today (`whole_site` False), or for anybody."""

    def __init__(self, whole_site):
        super().__init__()
        self.whole_site = whole_site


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
    """The condition for the one link that `token` opens now, on the page `kind`. A newer link of
    the owner replaces the older one. Those a seller asked for do not replace anything: anybody can
    ask for one, and would cancel the link the seller is about to open."""
    if kind not in (LINK_INVITE, LINK_RESET) or not (
            isinstance(token, str) and _TOKEN.fullmatch(token)):
        raise LinkGone()
    return and_(AccountLink.token_hash == _hash(token),
                AccountLink.kind.in_(_PASSWORD_KINDS if kind == LINK_RESET else (LINK_INVITE,)),
                AccountLink.used_at.is_(None), AccountLink.cancelled_at.is_(None),
                AccountLink.expires_at > datetime.utcnow(),
                or_(AccountLink.kind == LINK_FORGOT, _newest()))


def _make(kind, email, lasts, account_id=None):
    """A new link. The address of the page comes from APP_BASE_URL, never from the request."""
    token = secrets.token_hex(32)       # letters and digits only: a chat app cuts off a last "-"
    now = datetime.utcnow()
    with session_scope() as s:
        row = AccountLink(kind=kind, email=email, account_id=account_id, token_hash=_hash(token),
                          created_at=now, expires_at=now + lasts)
        s.add(row)
        s.flush()
        page = LINK_INVITE if kind == LINK_INVITE else LINK_RESET
        return {"id": row.id, "email": email, "until": _iso(row.expires_at),
                "link": f"{config.app_base_url()}/login#{page}={token}"}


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


def forgot(account):
    """The same, asked for on the sign-in page by somebody who may be a stranger. Every link counts
    towards the limits, also one whose mail failed. Raises TooMany."""
    with _ASKING:       # one after the other in this process; several may go over by a few
        with session_scope() as s:
            today = s.query(AccountLink.id).filter(
                AccountLink.kind == LINK_FORGOT, AccountLink.created_at > datetime.utcnow() - A_DAY)
            if today.filter(AccountLink.email == account["email"]
                            ).count() >= config.reset_mails_per_address():
                raise TooMany(whole_site=False)
            if today.count() >= config.reset_mails_per_day():
                raise TooMany(whole_site=True)
        return _make(LINK_FORGOT, account["email"],
                     timedelta(minutes=config.reset_mail_minutes()), account["id"])


def mailed(link_id):
    """The mail server took the mail with this link."""
    with session_scope() as s:
        s.get(AccountLink, link_id).mailed_at = datetime.utcnow()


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
        if kind == LINK_RESET:
            end_password_links(session, account_id)
    return take


def end_password_links(session, account_id):
    """The password is a new one: no older link may set it again."""
    session.execute(update(AccountLink).where(
        AccountLink.account_id == account_id, AccountLink.kind.in_(_PASSWORD_KINDS),
        AccountLink.used_at.is_(None), AccountLink.cancelled_at.is_(None))
        .values(cancelled_at=datetime.utcnow()).execution_options(synchronize_session=False))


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
    """Forget links that stopped working long ago. A used invitation stays with its account, and
    so does a used link that was mailed: it is what confirms the address."""
    with session_scope() as s:
        s.query(AccountLink).filter(
            AccountLink.expires_at < datetime.utcnow() - KEEP_DEAD_LINKS,
            or_(AccountLink.used_at.is_(None),
                and_(AccountLink.kind != LINK_INVITE, AccountLink.mailed_at.is_(None)))
        ).delete(synchronize_session=False)


# ---------------------------------------------------------------------------
# What the owner sees
# ---------------------------------------------------------------------------
def _iso(at):
    return at.isoformat() + "Z" if at else None


def local():
    """Whether the links open on this computer only, because APP_BASE_URL is not set."""
    return urlparse(config.app_base_url()).hostname in ("127.0.0.1", "localhost", "::1")


def overview(owner_id):
    """Every account, the invitations nobody has used, and the address the links start with.
    Signing up signs in as well, so that day counts until there is a later sign-in. An address is
    `confirmed` once a link was used that went to its mailbox and was shown to nobody."""
    now = datetime.utcnow()
    with session_scope() as s:
        seen = dict(s.query(AuditLog.account_id, func.max(AuditLog.created_at)).filter(
            AuditLog.action == AUDIT_LOGIN).group_by(AuditLog.account_id).all())
        confirmed = set(s.query(AccountLink.account_id, AccountLink.email).filter(
            AccountLink.used_at.isnot(None), AccountLink.mailed_at.isnot(None)))
        accounts = [{"id": a.id, "email": a.email or "", "name": a.name or "",
                     "company": a.company or "", "joined": _iso(a.created_at),
                     "last_sign_in": _iso(seen.get(a.id) or a.created_at),
                     "blocked": a.status == ACCOUNT_SUSPENDED, "owner": a.id == owner_id,
                     "confirmed": (a.id, a.email) in confirmed}
                    for a in s.query(Account).order_by(Account.created_at, Account.id)]
        waiting = s.query(AccountLink).filter(
            AccountLink.kind == LINK_INVITE, AccountLink.used_at.is_(None),
            AccountLink.cancelled_at.is_(None), _newest(),
            ~exists().where(Account.email == AccountLink.email)).order_by(AccountLink.id.desc())
        return {"accounts": accounts,
                "invitations": [{"id": w.id, "email": w.email, "made": _iso(w.created_at),
                                 "until": _iso(w.expires_at), "expired": w.expires_at <= now,
                                 "mailed": _iso(w.mailed_at)}
                                for w in waiting],
                "address": config.app_base_url(), "local": local()}


def record(owner, did, target, ip=None):
    """Write down what the owner did: `target` is the id of an account or "link:<number>"."""
    metrics_store.write_audit(owner["id"], AUDIT_ADMIN, ip, detail=f"{did} {target}")


def history(account_id):
    """[{at, what}] of one account, the newest first. For the owner's own account, everything
    the owner did. Downloads stay out: their notes hold file names. That somebody asked for a link
    by email is read from the links themselves, which are kept for a month."""
    with session_scope() as s:
        emails = dict(s.query(Account.id, Account.email).all())
        links = s.query(AccountLink.id, AccountLink.email, AccountLink.account_id).filter(
            AccountLink.kind == LINK_INVITE).all()
        about = [f"{did} {account_id}" for did in _DID] + [
            f"{did} link:{n}" for n, _email, of in links if of == account_id for did in _DID]
        asked = s.query(AccountLink.created_at, AccountLink.mailed_at).filter(
            AccountLink.kind == LINK_FORGOT, AccountLink.account_id == account_id).order_by(
                AccountLink.id.desc()).limit(NEWEST).all()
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
    out += [{"at": _iso(at), "what": "Somebody asked for a password link by email "
                                     f"({'sent' if sent else 'not confirmed as sent'})"}
            for at, sent in asked]
    if joined and len(rows) < NEWEST:
        out.append({"at": _iso(joined), "what": "Signed up"})
    return sorted(out, key=lambda line: line["at"], reverse=True)     # an invitation comes first
