"""
customers.py — website accounts: sign-up, login, password changes, sessions.

An account is a person who can sign in to this install: the owner (the first
account ever created) and anyone the owner invites, with a one-time link (access.py)
or through SIGNUP_ALLOWED_EMAILS. The signup policy itself lives in app.py; this
module only stores accounts, with one atomic guarantee it needs: create_account(...,
only_if_first=True) succeeds only while the table is empty, even when several
workers race.

Accounts live in the `accounts` SQL table. Passwords are stored ONLY as a bcrypt
hash (legacy werkzeug hashes still verify and are re-hashed on the next login).
Every public method returns a plain dict snapshot (never a live ORM row) without
the password hash, so results are safe to hand across threads and to the web
layer.
"""

import secrets
import threading

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from . import config, db, security
from .models import ACCOUNT_ACTIVE, ACCOUNT_SUSPENDED, Account

# Any constant works; it only has to be the same in every worker.
_SIGNUP_LOCK_KEY = 72_514_001


class SignupClosed(Exception):
    """create_account(only_if_first=True) found an existing account."""


class CustomerStore:
    """DB-backed account store."""

    def __init__(self):
        # Serialises account writes inside one process; the database serialises
        # them across processes (see _lock_first_signup).
        self._lock = threading.RLock()

    # ---- create ------------------------------------------------------------
    def create_account(self, name, email, password, *, company=None, phone=None,
                       only_if_first=False, within=None):
        """Create an account and return its record.

        The email is normalised (trimmed, lower-cased) and must be unique; the
        password is stored ONLY as a bcrypt hash. With only_if_first=True the
        account is created only if no account exists yet — checked in the same
        transaction as the insert, under a lock — else SignupClosed is raised.
        `within(session, account_id)` runs in that transaction too, so what it raises
        leaves no account behind.
        Raises ValueError for a missing email/password or a taken email."""
        email_norm = (email or "").strip().lower()
        if not email_norm:
            raise ValueError("请输入有效的邮箱地址。")
        if not password:
            raise ValueError("密码不能为空。")
        # Hash OUTSIDE the lock — key-stretching is deliberately slow.
        password_hash = security.hash_password(password)
        acc_id = "cus_" + secrets.token_hex(6)
        try:
            with self._lock:
                with db.session_scope() as s:
                    if only_if_first:
                        _lock_first_signup(s)
                        if s.query(Account.id).first() is not None:
                            raise SignupClosed()
                    if s.query(Account.id).filter(Account.email == email_norm).first():
                        raise ValueError("这个邮箱已经注册过，请直接登录。")
                    if within:
                        within(s, acc_id)
                    s.add(Account(
                        id=acc_id,
                        name=(name or "").strip() or "Customer",
                        email=email_norm,
                        phone=(phone or "").strip() or None,
                        company=(company or "").strip() or None,
                        password_hash=password_hash,
                        status=ACCOUNT_ACTIVE,
                    ))
        except IntegrityError:
            # A concurrent signup won the unique-email race between our check and commit.
            raise ValueError("这个邮箱已经注册过，请直接登录。")
        return self.get_by_id(acc_id)

    def count_accounts(self):
        """How many accounts exist (0 on a fresh install)."""
        with db.session_scope() as s:
            return int(s.query(Account.id).count())

    def owner_id(self):
        """The id of the owner's account: the one of OWNER_EMAIL, else the first one created.
        None when OWNER_EMAIL names no account, so a typing error shows /owner to nobody."""
        email = config.owner_email()
        with db.session_scope() as s:
            q = s.query(Account.id)
            row = (q.filter(Account.email == email).first() if email else
                   q.order_by(Account.created_at, Account.id).first())
            return row[0] if row else None

    # ---- look up -----------------------------------------------------------
    def get_by_id(self, customer_id):
        """Return the account record for an id (used to rebuild a logged-in session)."""
        if not customer_id:
            return None
        with db.session_scope() as s:
            return _account_to_record(s.get(Account, customer_id))

    def find_by_email(self, email):
        """Return the account record for an email (case-insensitive), or None."""
        norm = (email or "").strip().lower()
        if not norm:
            return None
        with db.session_scope() as s:
            acc = s.query(Account).filter(Account.email == norm).one_or_none()
            return _account_to_record(acc)

    def find_by_phone(self, phone):
        """Return the account record for a phone number, or None. Used by the SMS
        password-reset flow to resolve a verified phone to its account."""
        norm = (phone or "").strip()
        if not norm:
            return None
        with db.session_scope() as s:
            acc = s.query(Account).filter(Account.phone == norm).one_or_none()
            return _account_to_record(acc)

    # ---- passwords + sessions ---------------------------------------------
    def verify_login(self, email, password):
        """Website login — return the account for a valid email+password, else None.

        verify_password accepts both bcrypt and legacy werkzeug hashes; on a
        successful login against a legacy hash the password is re-hashed with
        bcrypt."""
        if not email or not password:
            return None
        norm = email.strip().lower()
        with db.session_scope() as s:
            acc = s.query(Account).filter(Account.email == norm).one_or_none()
            if not (acc and acc.password_hash
                    and security.verify_password(password, acc.password_hash)):
                return None
            if security.needs_rehash(acc.password_hash):
                acc.password_hash = security.hash_password(password)
            return _account_to_record(acc)

    def set_password(self, customer_id_or_email, new_password, *, sign_out=False,
                     within=None):
        """Set a new password (bcrypt-hashed) for an account, resolved by id first,
        then by email. Returns the updated record, or None if no such account.
        Raises ValueError on an empty password. `sign_out` ends every session, and
        `within(session, account_id)` runs, in the same transaction."""
        if not new_password:
            raise ValueError("密码不能为空。")
        ident = (customer_id_or_email or "").strip()
        if not ident:
            return None
        new_hash = security.hash_password(new_password)
        with self._lock:
            with db.session_scope() as s:
                acc = s.get(Account, ident)
                if acc is None:
                    acc = s.query(Account).filter(
                        Account.email == ident.lower()).one_or_none()
                if acc is None:
                    return None
                cid = acc.id
                if within:
                    within(s, cid)
                acc.password_hash = new_hash
                if sign_out:
                    acc.session_token = secrets.token_hex(16)
        return self.get_by_id(cid)

    def current_session_token(self, customer_id):
        """Return the account's session token, minting+persisting one if it has none
        yet. Stamped into the signed cookie on login so a later rotate_session_token()
        can invalidate every outstanding cookie. None if the account is unknown."""
        with self._lock:
            with db.session_scope() as s:
                acc = s.get(Account, customer_id)
                if not acc:
                    return None
                if not acc.session_token:
                    acc.session_token = secrets.token_hex(16)
                return acc.session_token

    def rotate_session_token(self, customer_id):
        """"Log out everywhere": set a fresh session token, invalidating every
        existing signed cookie for this account. Returns the new token, or None if
        the account is unknown."""
        with self._lock:
            with db.session_scope() as s:
                acc = s.get(Account, customer_id)
                if not acc:
                    return None
                acc.session_token = secrets.token_hex(16)
                return acc.session_token

    def set_blocked(self, customer_id, blocked):
        """Keep an account out, or let it in again. Blocking also ends every session, so
        that none of them comes back to life later. Returns the record, or None."""
        with self._lock:
            with db.session_scope() as s:
                acc = s.get(Account, customer_id)
                if acc is None:
                    return None
                acc.status = ACCOUNT_SUSPENDED if blocked else ACCOUNT_ACTIVE
                if blocked:
                    acc.session_token = secrets.token_hex(16)
        return self.get_by_id(customer_id)

    # ---- reads -------------------------------------------------------------
    def public_view(self, customer):
        """What the browser may see about the signed-in account."""
        if not customer:
            return None
        return {key: customer.get(key)
                for key in ("id", "name", "email", "company", "created_at")}


# ---------------------------------------------------------------------------
def _lock_first_signup(s):
    """Serialise first-account signups across workers. On Postgres: a
    transaction-scoped advisory lock (released at commit/rollback). SQLite lets only
    one writer commit at a time, and the store's in-process lock covers threads."""
    if s.get_bind().dialect.name == "postgresql":
        s.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _SIGNUP_LOCK_KEY})


def _account_to_record(acc):
    """A plain dict snapshot of an Account row. Deliberately OMITS password_hash."""
    if acc is None:
        return None
    return {
        "id": acc.id,
        "name": acc.name or "Customer",
        "email": acc.email,
        "company": acc.company,
        "phone": acc.phone,
        "status": acc.status,
        # Internal session validator (never in public_view → never sent to a client);
        # _current_customer compares it to the cookie's "sid".
        "session_token": acc.session_token,
        "created_at": acc.created_at.isoformat() if acc.created_at else None,
    }
