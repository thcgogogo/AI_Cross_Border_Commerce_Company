"""
delivery.py — Push a finished report out to the customer's channels.

Two live channels:
  - email   SMTP, creds from .env (SMTP_HOST / SMTP_PORT / SMTP_USER / SMTP_PASS /
            SMTP_FROM, plus optional SMTP_STARTTLS / SMTP_SSL). Sends the branded
            PDF as an attachment with a 3-line Chinese summary in the body.
  - wechat  企业微信群机器人 webhook (per-company URL, stored in the company brain).
            POSTs a markdown card: the 核心结论 + a login-protected download link.

A 服务号 (service-account template message) channel is stubbed below with a clear
TODO and a stable interface for a later phase.

SECURITY: SMTP credentials and the webhook URL are NEVER written to logs or to the
deliveries table. Failures are recorded as the exception *type* + a Chinese reason
only — never the host, password, or URL. Download links point at a login-protected
route that re-checks report ownership server-side (see app.py).
"""

import json
import os
import smtplib
import ssl
import urllib.request
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from urllib.parse import urlparse

from . import config, crypto, fusion_tools, metrics_store, pdf_report, site_owner
from .models import DELIVERY_FAILED, DELIVERY_SENT, DELIVERY_SKIPPED

NO_SMTP, SMTP_FAILED = "SMTP 未配置", "SMTP 发送失败："     # account_mail knows these words too
WEEKLY = "经营周报"


def valid_wechat_webhook(url):
    """True only for a genuine 企业微信群机器人 endpoint: https, host exactly
    qyapi.weixin.qq.com. The save path (app.py branding) validates with this,
    and send_wechat_webhook re-checks it at SEND time — a row stored before the
    save-time check existed (or tampered directly in the DB) must not turn the
    delivery-test/scheduled-fire POST into an SSRF sink (Phase 7 A5)."""
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return False
    return parsed.scheme == "https" and parsed.hostname == "qyapi.weixin.qq.com"


# ---------------------------------------------------------------------------
# Low-level senders (each returns (ok: bool, error: str|None); never leak creds)
# ---------------------------------------------------------------------------
def email_settings_from_env():
    """Read SMTP settings from the environment, or None if SMTP_HOST is unset.
    The raw values are returned ONLY to the sender below — never logged."""
    host = (os.environ.get("SMTP_HOST") or "").strip()
    if not host:
        return None

    def _flag(name):
        return (os.environ.get(name) or "").strip().lower() in ("1", "true", "yes", "on")

    try:
        port = int((os.environ.get("SMTP_PORT") or "25").strip() or "25")
    except ValueError:
        port = 25
    return {
        "host": host,
        "port": port,
        "user": (os.environ.get("SMTP_USER") or "").strip(),
        "password": os.environ.get("SMTP_PASS") or "",
        "from_addr": (os.environ.get("SMTP_FROM")
                      or os.environ.get("SMTP_USER") or "no-reply@localhost").strip(),
        "starttls": _flag("SMTP_STARTTLS"),
        "ssl": _flag("SMTP_SSL"),
    }


def for_seller(error):
    """A failed delivery in the words of somebody who cannot set up the mail. The table keeps the
    exact reason, which is for the owner of the site."""
    text = str(error or "")
    if text == NO_SMTP:
        return f"这个站点还没有设置发邮件，{site_owner.OWNERS_TURN}"
    if text.startswith(SMTP_FAILED):
        return ("对方的邮箱不收这封邮件，请检查地址有没有写错。" if text.endswith("SMTPRecipientsRefused")
                else "邮件没有发出去，是站点的邮件服务出了问题，" + site_owner.OWNERS_TURN)
    return error


class DeliveryUncertain(str):
    """The transport may have accepted the message before its acknowledgement was lost."""


def send_email(to_addr, subject, body_text, attachment_path=None,
               settings=None, timeout=20):
    """Send one email (optionally with a PDF attachment). Returns (ok, error).
    The error is deliberately credential-free."""
    settings = settings or email_settings_from_env()
    if not settings:
        return False, NO_SMTP
    if not to_addr:
        return False, "缺少收件人邮箱"

    msg = EmailMessage()
    msg["From"] = settings["from_addr"]
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    # Without a domain, Python would put the name of this computer into the mail.
    msg["Message-ID"] = make_msgid(
        domain=parseaddr(settings["from_addr"])[1].rpartition("@")[2] or "localhost")
    msg.set_content(body_text)
    if attachment_path and os.path.isfile(attachment_path):
        try:
            with open(attachment_path, "rb") as f:
                data = f.read()
            msg.add_attachment(data, maintype="application", subtype="pdf",
                               filename=os.path.basename(attachment_path))
        except OSError:
            pass  # a missing/unreadable PDF must not block the text email

    attempted = False
    try:
        if settings.get("ssl"):
            server = smtplib.SMTP_SSL(settings["host"], settings["port"],
                                      timeout=timeout, context=ssl.create_default_context())
        else:
            server = smtplib.SMTP(settings["host"], settings["port"], timeout=timeout)
        with server:
            if settings.get("starttls"):
                server.starttls(context=ssl.create_default_context())
            if settings.get("user"):
                server.login(settings["user"], settings["password"])
            attempted = True
            server.send_message(msg)
        return True, None
    except Exception as e:  # noqa: BLE001 — report type only, never the creds/host
        reason = SMTP_FAILED + type(e).__name__
        rejected = isinstance(e, (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused,
                                  smtplib.SMTPDataError))
        return False, DeliveryUncertain(reason) if attempted and not rejected else reason


def send_wechat_webhook(webhook_url, markdown_text, timeout=15):
    """POST a markdown message to a 企业微信群机器人 webhook. Returns (ok, error).
    The webhook URL is NEVER included in the error string."""
    if not webhook_url:
        return False, "未配置企业微信群机器人 webhook"
    # The error text deliberately names no host: delivery errors must never
    # echo any part of a webhook URL (see test_delivery_test_failure_never_…).
    if not valid_wechat_webhook(webhook_url):
        return False, "企业微信 webhook 地址无效，请重新设置群机器人地址"
    payload = json.dumps(
        {"msgtype": "markdown", "markdown": {"content": markdown_text}}
    ).encode("utf-8")
    req = urllib.request.Request(
        webhook_url, data=payload, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 — config'd URL
            raw = resp.read().decode("utf-8", "replace")
        try:
            data = json.loads(raw)
        except ValueError:
            return False, DeliveryUncertain("企业微信没有返回可核实的回执")
        if not isinstance(data, dict) or "errcode" not in data:
            return False, DeliveryUncertain("企业微信没有返回可核实的回执")
        if int(data["errcode"]) == 0:
            return True, None
        return False, "企业微信返回 errcode=%s" % data.get("errcode")
    except Exception as e:  # noqa: BLE001 — type only, never the URL
        return False, DeliveryUncertain("企业微信发送失败：%s" % type(e).__name__)


def send_service_account_template(company_id, template_payload):
    """TODO(Phase 5+): 微信服务号模板消息.

    Stable interface for a later phase: given a company_id and a payload shaped
    like {"template_id": str, "url": str, "data": {field: {"value": str}}}, this
    will look up the company's 服务号 config (appid/secret + an openid mapping),
    fetch an access_token, and POST to
        https://api.weixin.qq.com/cgi-bin/message/template/send

    NOT yet implemented — returns a clear (False, reason) so callers and the
    deliveries log surface it explicitly instead of silently doing nothing.
    """
    return False, "服务号模板消息尚未实现（TODO）"


# ---------------------------------------------------------------------------
# High-level orchestration (records every attempt in the deliveries table)
# ---------------------------------------------------------------------------
def report_download_url(run_id):
    """The login-protected download URL for a run's PDF. Base from APP_BASE_URL
    (default the local dev server). The route itself re-checks ownership."""
    return "%s/api/reports/%s/download" % (config.app_base_url(), run_id)


def report_view_url(run_id):
    """The login-protected web report view (redesign B7) — the mobile-readable
    page the 企业微信/email message deep-links, next to the PDF download."""
    return "%s/reports/%s" % (config.app_base_url(), run_id)


def _summary_blurb(report_markdown, title=WEEKLY):
    blurb = pdf_report.extract_section(report_markdown or "", "核心结论", max_lines=3)
    return blurb or "本期%s已生成，详见附件。" % title


def _deliver_email(company_name, blurb, pdf_path, recipient_email, download_url,
                   view_url=None, title=WEEKLY):
    if not recipient_email:
        return False, "缺少账户邮箱"
    subject = "%s · %s" % (company_name, title)
    body = ("%s 您好：\n\n本期%s已生成。\n\n%s核心结论：\n%s\n"
            % (company_name, title, "本周" if title == WEEKLY else "", blurb))
    if view_url:
        body += "\n在线查看报告（需登录）：%s\n" % view_url
    if download_url:
        body += "\n下载 PDF：%s\n" % download_url
    body += "\n（完整报告见附件 PDF）\n— %s AI 团队" % config.product_name()
    # The PDF is encrypted at rest; hand SMTP a real plaintext temp file (no-op
    # passthrough when FERNET is unset), cleaned up on context exit.
    with crypto.materialize_plaintext(pdf_path) as plain:
        return send_email(recipient_email, subject, body, attachment_path=plain)


def _deliver_wechat(company_id, company_name, blurb, download_url, view_url=None, title=WEEKLY):
    webhook = metrics_store.get_branding(company_id).get("wechat_webhook")
    if not webhook:
        return False, "未配置企业微信群机器人 webhook"
    lines = ["### %s · %s" % (company_name, title), "",
             "**%s核心结论：**" % ("本周" if title == WEEKLY else ""), blurb]
    if view_url:
        lines += ["", "[在线查看报告（需登录）](%s)" % view_url]
    if download_url:
        lines += ["", "[下载 PDF](%s)" % download_url]
    return send_wechat_webhook(webhook, "\n".join(lines))


def _attempt(ch, send, *, job_id=None, run_id=None):
    """Send over one channel and log it. The deliveries row is written as unconfirmed
    BEFORE the transport is called, so a crash or a lost acknowledgement stays visible."""
    attempt = metrics_store.record_delivery(ch or "system", DELIVERY_FAILED,
        job_id=job_id, run_id=run_id, error=metrics_store.DELIVERY_UNCONFIRMED)
    ok, err = send(ch)
    if isinstance(err, DeliveryUncertain):
        status, err = "unknown", metrics_store.DELIVERY_UNCONFIRMED
    else:
        status = DELIVERY_SENT if ok else DELIVERY_FAILED
        metrics_store.finish_delivery(attempt, status, err)
    return json.dumps({"channel": ch, "ok": ok, "status": status, "error": err})


def _send_each_once(company_id, channels, scope, send, *, job_id=None, run_id=None, log=None):
    """`send(channel) -> (ok, error)` over each distinct channel, at most once per
    `scope` + channel: a replay returns the recorded result instead of sending again.
    Work that was running when its account was blocked ends here without sending.
    Returns a list of per-channel result dicts; never raises."""
    results = []
    for ch in dict.fromkeys((v or "").strip().lower() for v in (channels or [])):
        try:
            if metrics_store.company_is_blocked(company_id):
                result = {"channel": ch, "ok": False, "status": DELIVERY_SKIPPED,
                          "error": "这个账户已被停用，没有发送。"}
            else:
                saved = fusion_tools.execute_once(
                    (*scope, ch), 0, {"channel": ch},
                    lambda: _attempt(ch, send, job_id=job_id, run_id=run_id))
                result = json.loads(saved)
        except Exception:
            # A pending claim or a lost acknowledgement can never authorize another send.
            result = {"channel": ch, "ok": False, "status": "unknown",
                      "error": metrics_store.DELIVERY_UNCONFIRMED}
        if log:
            try:
                log("交付[%s]：%s" % (ch or "system",
                                     "成功" if result["ok"] else result["error"]))
            except Exception:
                pass
        results.append(result)
    return results


def deliver_report(*, company_id, run_id, channels, pdf_path, report_markdown,
                   company_name, recipient_email=None, job_id=None,
                   download_url=None, log=None, occurrence=None, title=WEEKLY):
    """Deliver a finished report, called `title`, over each requested channel, logging one
    deliveries row per channel. Returns a list of per-channel result dicts.
    Best-effort: a channel failure is recorded, never raised."""
    company_name = (company_name or "本公司").strip() or "本公司"
    if download_url is None:
        download_url = report_download_url(run_id)
    # The B7 deep link: the mobile-readable web report at /reports/<run_id>.
    # Only meaningful when the run row exists (history-less fires send PDF only).
    view_url = report_view_url(run_id) if run_id else None
    blurb = _summary_blurb(report_markdown, title)

    def send(ch):
        if ch == "email":
            return _deliver_email(company_name, blurb, pdf_path,
                                  recipient_email, download_url,
                                  view_url=view_url, title=title)
        if ch == "wechat":
            return _deliver_wechat(company_id, company_name, blurb,
                                   download_url, view_url=view_url, title=title)
        if ch in ("service_account", "service-account", "fwh"):
            return send_service_account_template(company_id, {})
        return False, "未知交付渠道：%s" % (ch or "(空)")

    run = metrics_store.get_run(run_id)
    if not run or run["company_id"] != company_id:
        return [{"channel": ch, "ok": False, "status": DELIVERY_FAILED,
                 "error": "未找到本账户的报告。"} for ch in (channels or [])]
    key = ("schedule", job_id, occurrence) if occurrence else ("run", run_id)
    return _send_each_once(company_id, channels, ("report_delivery", company_id, key), send,
                           job_id=job_id, run_id=run_id, log=log)


def deliver_key_notice(*, company_id, notice_id, channels, what, why, recipient_email=None,
                       job_id=None):
    """Tell a seller once that timed work found no key of theirs that works
    (model_keys.start_notice). The work stays switched on."""
    page = "%s/settings" % config.app_base_url()
    text = ("%s\n\n%s\n\n定时任务没有关掉：密钥能用以后，会照常进行。"
            "这件事只提醒这一次。\n\n到「设置」填写或更换密钥：%s" % (what, why, page))

    def send(ch):
        if ch == "email":
            return send_email(recipient_email, "请检查你的 AI 密钥", text)
        if ch == "wechat":
            return send_wechat_webhook(
                metrics_store.get_branding(company_id).get("wechat_webhook"), text)
        return False, "未知交付渠道：%s" % (ch or "(空)")

    return _send_each_once(company_id, channels, ("key_notice", company_id, notice_id), send,
                           job_id=job_id)


def deliver_digest(*, company_id, job_id, occurrence, channels, subject, text,
                   markdown, recipient_email=None):
    """Send the 今日晨报 (no run, no attachment) over each channel, at most once per
    company, `occurrence` (the scheduled fire) and channel. Logs one deliveries row per
    channel against the job. Best-effort like deliver_report."""
    def send(ch):
        if ch == "email":
            return send_email(recipient_email, subject, text)
        if ch == "wechat":
            return send_wechat_webhook(
                metrics_store.get_branding(company_id).get("wechat_webhook"), markdown)
        return False, "未知交付渠道：%s" % (ch or "(空)")

    return _send_each_once(company_id, channels, ("today_digest", company_id, occurrence), send,
                           job_id=job_id)
