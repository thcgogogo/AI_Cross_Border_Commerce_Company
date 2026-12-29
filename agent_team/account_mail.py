"""
account_mail.py — the mails about an account: a link for a new password, an invitation, a note
that the password changed, a note that the owner answered (support.py), and to the owner a test and
the word that something needs them (owner_watch.py).

  - Without SMTP_HOST nothing is sent, and everything works with the links the owner copies.
  - What became of a mail is a row of `deliveries`, written before the mail server is called, so a
    crash stays visible. The row holds no address and no link; the owner reads it on /owner.
  - 忘记密码 is asked by strangers too. The answer is given first (app.forgot_password); then
    `forgotten` looks whether there is anybody to write to. An unknown address, a blocked account and
    a reached limit leave no trace that the visitor could see.
  - The mails are Chinese, plain text and without names: a name is whatever somebody typed. They
    name no other way to reach the owner either, because mail services in China refuse texts with
    WeChat, QQ and the like, and SITE_CONTACT may well be one of those.
"""
import json
import logging
import re
import threading
from datetime import datetime, timedelta

from . import access, config, delivery, metrics_store
from .db import session_scope
from .models import ACCOUNT_SUSPENDED, DELIVERY_SENT, DELIVERY_SKIPPED, Delivery

log = logging.getLogger("tangent")

# What a row of `deliveries` is about. "email" is a report or 今日晨报, sent by delivery.py.
RESET, INVITATION, NOTICE, TEST = "mail_reset", "mail_invite", "mail_notice", "mail_test"
ANSWER, ALERT = "mail_answer", "mail_alert"
KINDS = {RESET: "Password link", INVITATION: "Invitation", NOTICE: "Password notice",
         TEST: "Test email", ANSWER: "Note about your answer", ALERT: "Warning to you",
         "email": "Report or morning summary"}
TIMEOUT = 10                            # seconds: the owner waits for two of the four
SHOWN, SHOWN_FOR = 5, timedelta(days=7)

# One ordinary address. The mail header would read a comma or a bracket as something else.
_ADDRESS = re.compile(r"[\w.!#$%&'*+/=?^`{|}~-]+@[a-z0-9-]+(\.[a-z0-9-]+)+", re.ASCII | re.IGNORECASE)
_CLASS = re.compile(r"\w+$", re.ASCII)

NOT_SET_UP = "Email is not set up on this site (SMTP_HOST in the .env file)."
UNCERTAIN = "It is not certain whether the email went out."
ONE_ADDRESS = "Not sent: the same address asked too often within 24 hours (RESET_MAILS_PER_ADDRESS)."
WHOLE_SITE = "Not sent: the site reached its limit of password links for 24 hours (RESET_MAILS_PER_DAY)."
_NO_ANSWER = ("The mail server did not answer. Check SMTP_HOST and SMTP_PORT, and whether SMTP_SSL "
              "fits the port.")
_NOT_SECURE = "No secure connection. Check SMTP_PORT together with SMTP_SSL and SMTP_STARTTLS."
_REASONS = {
    "SMTPAuthenticationError": "The mail server refused the user name or password (SMTP_USER, SMTP_PASS).",
    "SMTPSenderRefused": "The mail server refused the sender's address (SMTP_FROM).",
    "SMTPRecipientsRefused": "The mail server refused the address the email should go to.",
    "SMTPDataError": "The mail server refused the email. Its text or a limit of "
                     "your mail service may be the reason.",
    "SMTPNotSupportedError": "The mail server does not offer what the settings ask for "
                             "(SMTP_STARTTLS, SMTP_USER).",
    "SMTPServerDisconnected": _NO_ANSWER, "SMTPConnectError": _NO_ANSWER, "TimeoutError": _NO_ANSWER,
    "ConnectionRefusedError": _NO_ANSWER, "ConnectionResetError": _NO_ANSWER, "OSError": _NO_ANSWER,
    "gaierror": "There is no mail server with the name in SMTP_HOST.",
    "SSLError": _NOT_SECURE, "SSLCertVerificationError": _NOT_SECURE,
    "BadAddress": "This is not an ordinary email address.",
}

_CLOSING = "\n\n{site}\n这封邮件由系统自动发送，请不要回复。\n"
_TEXTS = {
    RESET: ("{site}：设置新密码", """尊敬的用户，你好：

有人在 {site} 的登录页申请为你的账户设置新密码。请在 {minutes} 分钟内打开下面的链接，设置新密码。链接只能用一次：

{link}

保存以后，这个账户会在所有设备上退出登录，请用新密码重新登录。

如果不是你申请的，不用理会这封邮件，你的密码不会改变。请不要把链接转给别人。"""),
    INVITATION: ("{site}：邀请你创建账户", """你好：

{site} 的站点所有者邀请你使用这个站点。请打开下面的链接创建账户。链接 {days} 天内有效，只能用一次：

{link}

如果你不认识邀请你的人，不用理会这封邮件。请不要把链接转给别人。"""),
    NOTICE: ("{site}：密码已修改", """尊敬的用户，你好：

你在 {site} 的账户刚刚换了新密码，其他设备已经退出登录。

如果是你本人修改的，什么都不用做。

如果不是你，{help}"""),
    ANSWER: ("{site}：你的留言有回复了", """尊敬的用户，你好：

站点所有者回复了你在 {site} 的留言。请打开下面的页面，登录后查看：

{link}

为了保护你的内容，邮件里不写回复的文字。"""),
}
_HELP_BY_MAIL = "请马上打开登录页，点「忘记密码？」，重新设置一个新密码，并告诉站点所有者。"
_HELP_BY_OWNER = "请马上联系站点所有者。"


# ---------------------------------------------------------------------------
# Is there a mail server
# ---------------------------------------------------------------------------
def on():
    """Whether this install can send mail."""
    return delivery.email_settings_from_env() is not None


def resets():
    """Whether a seller can get a link for a new password by email. Not on a server without
    APP_BASE_URL: its links would open on the server itself and nowhere else."""
    return on() and not (config.is_production() and access.local())


# ---------------------------------------------------------------------------
# Sending
# ---------------------------------------------------------------------------
def _why(error):
    """What a failure means, in English. delivery.send_email ends its text with the class of the
    error and never quotes the mail server, which may repeat the address or the link."""
    if error in (ONE_ADDRESS, WHOLE_SITE):
        return error
    if error == metrics_store.DELIVERY_UNCONFIRMED:
        return UNCERTAIN
    name = _CLASS.search(error or "")
    return _REASONS.get(name[0] if name else "", "The email could not be sent"
                        f"{f' ({name[0]})' if name else ''}.")


def not_the_server(error):
    """Whether a failure says nothing about the mail server: the address was wrong, or email was
    not set up at that time."""
    return bool(re.search(r"(BadAddress|SMTPRecipientsRefused|缺少收件人邮箱|SMTP 未配置)$", error or ""))


def _send(kind, to, subject, text):
    """Hand one mail to the mail server: {sent, why}. `why` is None once the server took it."""
    def hand_over(_kind):
        if not _ADDRESS.fullmatch(to or ""):
            return False, "BadAddress"
        try:
            return delivery.send_email(to, subject, text, timeout=TIMEOUT)
        except Exception as e:  # noqa: BLE001 — a setting that makes no sense, such as SMTP_FROM
            return False, type(e).__name__
    done = json.loads(delivery._attempt(kind, hand_over))
    return {"sent": done["ok"], "why": None if done["ok"] else _why(done["error"])}


def _write(kind, to, **more):
    subject, text = _TEXTS[kind]
    site = " ".join(config.product_name().split())      # no line break in a subject
    return _send(kind, to, subject.format(site=site), (text + _CLOSING).format(site=site, **more))


def later(act, *args):
    """Do it in the background, after the answer. `args` are plain values: no request and no
    database session goes along, and a fault ends here, noted by its class alone."""
    def go():
        try:
            act(*args)
        except Exception as e:  # noqa: BLE001
            log.warning("an account mail failed: %s", type(e).__name__)
    threading.Thread(target=go, daemon=True).start()


def forgotten(store, email):
    """忘记密码: send a link to the account of this address, if there is one that may sign in. The
    mail goes to the address on file, never to what was typed."""
    account = store.find_by_email(email)
    if account is None or account["status"] == ACCOUNT_SUSPENDED:
        return
    try:
        made = access.forgot(account)
    except access.TooMany as e:
        _note_once(WHOLE_SITE if e.whole_site else ONE_ADDRESS)
        return
    if _write(RESET, account["email"], link=made["link"],
              minutes=config.reset_mail_minutes())["sent"]:
        access.mailed(made["id"])


def _note_once(reason):
    """Tell the owner that a limit was reached, once a day, however often somebody tries."""
    with session_scope() as s:
        if s.query(Delivery.id).filter(Delivery.channel == RESET, Delivery.error == reason,
                                       Delivery.created_at > datetime.utcnow() - access.A_DAY).first():
            return
    metrics_store.record_delivery(RESET, DELIVERY_SKIPPED, error=reason)


def invitation(made):
    """Send an invitation of access.invite: {sent, why}."""
    done = _write(INVITATION, made["email"], link=made["link"], days=config.invite_days())
    if done["sent"]:
        access.mailed(made["id"])
    return done


def password_changed(account):
    """Tell the account that its password is a new one: {sent, why}. Nothing goes to a blocked
    account, like everywhere else."""
    if account["status"] == ACCOUNT_SUSPENDED:
        return {"sent": False, "why": "The account is blocked."}
    return _write(NOTICE, account["email"], help=_HELP_BY_MAIL if resets() else _HELP_BY_OWNER)


def answered(account):
    """Tell a seller that there is an answer in the app: {sent, why}. What it says stays there."""
    if account["status"] == ACCOUNT_SUSPENDED:
        return {"sent": False, "why": "The account is blocked."}
    return _write(ANSWER, account["email"], link=f"{config.app_base_url()}/settings#messages")


def test(owner):
    """A test for the owner, who reads English: {sent, why}."""
    site = " ".join(config.product_name().split())
    return _send(TEST, owner["email"], f"Test email from {site}",
                 f"This is a test. {site} can send email.\n\nIt was sent because you pressed "
                 "“Send a test email” on the owner page. Please do not reply.\n")


# ---------------------------------------------------------------------------
# What the owner sees
# ---------------------------------------------------------------------------
def standing():
    """{on, resets, last, failed}: whether mail is set up, the last one, and what was not sent in
    the last days. `last` leaves out what a limit stopped, because no mail server was asked."""
    if not on():
        return {"on": False, "resets": False, "last": None, "failed": []}

    def line(row):
        return {"what": KINDS[row.channel], "at": access._iso(row.created_at),
                "why": None if row.status == DELIVERY_SENT else _why(row.error)}
    with session_scope() as s:
        rows = s.query(Delivery).filter(Delivery.channel.in_(KINDS)).order_by(Delivery.id.desc())
        last = rows.filter(Delivery.status != DELIVERY_SKIPPED).first()
        failed = rows.filter(Delivery.status != DELIVERY_SENT,
                             Delivery.created_at > datetime.utcnow() - SHOWN_FOR).limit(SHOWN).all()
        return {"on": True, "resets": resets(), "last": line(last) if last else None,
                "failed": [line(row) for row in failed]}
