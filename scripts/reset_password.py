#!/usr/bin/env python3
"""
reset_password.py — set a new password for an account, on the server.

For a self-hosted install without SMS (the default), this is how a forgotten
password is reset: run it on the machine that holds the database. It asks for the
new password twice (at least 8 characters), stores only its bcrypt hash, logs the
account out of every browser, writes an audit-log row and, when email is set up,
tells the account by email.

Usage:
    python scripts/reset_password.py you@example.com
    docker compose exec app python scripts/reset_password.py you@example.com

It uses the same database as the app (DATABASE_URL, else COMPANY_BRAIN_DB, else
data/company_brain.db), read from the environment and .env.
"""
import argparse
import getpass
import os
import sys

# Make the project root importable no matter where this is launched from.
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from agent_team import config  # noqa: E402

MIN_PASSWORD_LENGTH = 8


def main(argv=None, prompt=getpass.getpass):
    parser = argparse.ArgumentParser(
        description="Set a new password for an account (asks for it twice).")
    parser.add_argument("email", help="the account's email address")
    args = parser.parse_args(argv)

    config.load_env()  # honour DATABASE_URL / COMPANY_BRAIN_DB from .env
    from agent_team import access, account_mail, db, metrics_store
    from agent_team.customers import CustomerStore
    from agent_team.models import AUDIT_PASSWORD_CHANGE

    db.init_db()
    store = CustomerStore()
    account = store.find_by_email(args.email)
    if not account:
        print(f"No account uses the email {args.email.strip()!r}.", file=sys.stderr)
        return 1

    password = prompt("New password: ")
    if len(password) < MIN_PASSWORD_LENGTH:
        print(f"The password must be at least {MIN_PASSWORD_LENGTH} characters.",
              file=sys.stderr)
        return 1
    if prompt("Repeat the new password: ") != password:
        print("The two entries do not match; nothing was changed.", file=sys.stderr)
        return 1

    store.set_password(account["id"], password, within=access.end_password_links)
    store.rotate_session_token(account["id"])   # log out every existing session
    metrics_store.write_audit(account["id"], AUDIT_PASSWORD_CHANGE,
                              detail="password reset with scripts/reset_password.py")
    print(f"Password changed for {account['email']}. "
          f"Every browser signed in to this account has been logged out.")
    if account_mail.on():
        done = account_mail.password_changed(account)
        print("The account was told by email." if done["sent"]
              else f"The account was not told by email. {done['why']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
