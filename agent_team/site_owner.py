"""
site_owner.py — the account that runs this site, and messages about what only it can change.

A seller on somebody else's site has no .env and no terminal, so a message that names a setting
or a command is of no use to them. Such a message is written twice: whoever runs the site
(`runs_it`) reads the exact setting, a seller reads what they can do themselves, or that the owner
has to do it. The pages have the same rule (`ownerOr` in frontend/js/errors.js). tests/test_plain_words.py looks for
messages that forget it.
"""
import re

from . import config, metrics_store
from .customers import CustomerStore

# What gives a text away that was written for the person who runs the server.
SERVER_WORDS = re.compile(
    r"\.env\b|(?-i:\b[A-Z][A-Z0-9]*_(?:[A-Z0-9_]+\b|\*))|\bSMTP\b|\bFERNET\b|\bffmpeg\b|\bpython3?\b|\bpip\b"
    r"|\bbrew\b|\bapt-get\b|\bdocker\b|memory_store|scripts/|环境变量|重启|重新启动|终端|命令行", re.I)
OWNERS_TURN = "要由站点所有者处理。"


def is_owner_email(email):
    owner = CustomerStore().get_by_id(CustomerStore().owner_id())
    email = (email or "").strip().lower()
    return bool(owner and email) and (owner["email"] or "").strip().lower() == email


def is_owner(company_id):
    return is_owner_email(metrics_store.get_company_account_email(company_id))


def runs_it(company_id):
    """Whether whoever has this account can change the server: the owner always, and everybody
    where the app runs on their own computer (no APP_ENV=production)."""
    return not config.is_production() or is_owner(company_id)


def said(company_id, *, owner, seller):
    """The message for whoever this account belongs to."""
    return owner if runs_it(company_id) else seller
