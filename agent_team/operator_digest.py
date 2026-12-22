"""
operator_digest.py — 今日晨报, the morning digest of /today: daily operator, step 4 (design
doc: "Daily operator: lasting items and the morning page", "Build order").

Once a day it sends the seller what the morning page would show them: the cash line, the
top ranked items, what the data changed since the last digest, what needs a look, and
which sources are out of date. Python writes every word from `operator_today.build`; no
model is called, and as on the page no amount or count is added across sources.

The digest is an ordinary 定时任务 row (engine_kind = JOB_KIND), at most one per account and
off until the seller turns it on. That gives it a time, channels, pause and delete, the
delivery log and the scheduler's locks without a table of its own. It goes only to the
seller's own account email and 企业微信 group. A morning with nothing to act on, no change
and nothing to look at sends nothing.
"""

import re

from . import config, delivery, metrics_store, operator_today
from .models import (DELIVERY_SENT, ITEM_OPEN, ITEM_OUT_OF_WINDOW, RUN_FAILED, RUN_SUCCEEDED,
                     SOURCE_LATEST_UPLOAD)

JOB_KIND = "today_digest"
JOB_NAME = "今日晨报"
# After the 08:00 现金位置 cadence, so the cash line is that morning's.
DEFAULT_TIME = "08:30"
CHANNELS = ("email", "wechat")
STATUS_NOTHING = "skipped_nothing_new"

# 企业微信's limit for one markdown message.
WECHAT_MAX_BYTES = 4096
_TEXT_MAX = 40
_CHANGES = (("new", "新出现"), ("worse", "金额增加"), ("reopened", "重新出现"),
            ("resolved", "已由数据确认解决"))


# ---------------------------------------------------------------------------
# Wording
# ---------------------------------------------------------------------------
def _clean(value, limit=_TEXT_MAX):
    """Text that came from an uploaded file or the profile, safe on one line of an email
    or a 企业微信 markdown message: no line breaks, links, mentions or formatting marks."""
    text = re.sub(r"[\[\]<>*`#]", " ", str(value or ""))
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _money(amount, currency="CNY"):
    if amount is None:
        return "—"
    cur = _clean(currency or "CNY", 8).upper()
    return f"¥{amount:,.2f}" if cur in ("CNY", "RMB") else f"{cur} {amount:,.2f}"


def _due(item):
    if not item.get("deadline"):
        return ""
    if item.get("past_deadline"):
        late = "已逾期" if item["source_kind"] == "ar" else "已过截止日"
        return f"{late}（{item['deadline']}）"
    return f"{item['deadline_label']} {item['deadline']}"


def _item_line(item):
    parts = [f"{item['source_label']} {_money(item.get('amount_now'), item.get('currency'))}",
             _clean(item.get("cause")), _due(item),
             f"参考号 {_clean(item['ref'])}" if item.get("ref") else "",
             "数据较旧" if item.get("stale") else ""]
    return " · ".join(p for p in parts if p)


def _per_source(items):
    """"对账 2 项、应收 1 项": a count per source, never a total across them."""
    labels = [it["source_label"] for it in items]
    return "、".join(f"{label} {labels.count(label)} 项"
                    for label in operator_today.SOURCE_LABELS.values() if label in labels)


def _sections(data):
    """[(title, [line])] for the parts of the page that have something to say."""
    out = []
    cash = data.get("cash")
    if cash:
        lines = [f"可动用 {_money(cash.get('available_now'))}"
                 + (f"（数据截至 {cash['as_of']}）" if cash.get("as_of") else "")
                 + ("，数据较旧" if cash.get("stale") else "")]
        if cash.get("crunch_date"):
            lines.append(f"最早现金紧张：{cash['crunch_date']}，"
                         f"缺口 {_money(cash.get('shortfall'))}")
        out.append(("现金", lines))
    if data["act_on"]:
        out.append(("先处理这几件", [f"{it['rank']}. {_item_line(it)}" for it in data["act_on"]]
                    + [f"退税收汇：{note}" for note in dict.fromkeys(
                        it["deadline_note"] for it in data["act_on"] if it["deadline_note"])]))
    changes = []
    for change, label in _CHANGES:
        items = [c["item"] for c in data["since_last"] if c["change"] == change]
        if items:
            changes.append(f"{label}：{_per_source(items)}")
    if changes:
        out.append(("自上次晨报以来", changes))
    look = [f"{b['source_label']}：一次上传想关闭 {len(b['items'])} 项，已暂缓，等你确认"
            for b in data["needs_look"]["held"]]
    if data["needs_look"]["out_of_window"]:
        look.append("早于最近文件覆盖范围，请自行判断："
                    + _per_source(data["needs_look"]["out_of_window"]))
    if look:
        out.append(("需要你看一眼", look))
    rest = [it for g in data["everything_else"] for it in g["items"]
            if it["state"] in (ITEM_OPEN, ITEM_OUT_OF_WINDOW)]
    if rest:
        out.append(("其他待处理", [_per_source(rest)]))
    old = [f"{s['source_label']}（最近上传 {s['latest_upload']}）"
           for s in data["sources"] if s["stale"]]
    if old:
        out.append(("数据较旧，请上传最新文件", ["、".join(old)]))
    return out


def worth_sending(data):
    """Something to act on, a change, something to look at, or a cash crunch ahead."""
    look = data["needs_look"]
    return bool(data["act_on"] or data["since_last"] or look["held"] or look["out_of_window"]
                or (data.get("cash") or {}).get("crunch_date"))


def compose(data, *, company_name="", url=""):
    """{subject, text, markdown} for one operator_today.build result."""
    name = _clean(company_name) or "本公司"
    sections = _sections(data)
    text = [f"{name} 您好：", "", f"{data['today']} 的今日晨报。"]
    for title, lines in sections:
        text += ["", f"【{title}】", *lines]
    text += ["", f"打开今日页处理（需登录）：{url}", "",
             f"— {config.product_name()}",
             "这封邮件由你开启的「今日晨报」自动发送，可在今日页或「定时与送达」关闭。"]

    body = [f"### {name} · 今日晨报 {data['today']}"]
    for title, lines in sections:
        body += ["", f"**{title}**", *lines]
    footer = ["", f"[打开今日页处理（需登录）]({url})"]
    while len("\n".join(body + footer).encode("utf-8")) > WECHAT_MAX_BYTES and len(body) > 1:
        body.pop()
    return {"subject": f"{name} · 今日晨报 {data['today']}",
            "text": "\n".join(text) + "\n", "markdown": "\n".join(body + footer)}


# ---------------------------------------------------------------------------
# The seller's setting (one 定时任务 row)
# ---------------------------------------------------------------------------
def get_job(company_id):
    """The account's digest job, or None when it was never turned on."""
    return next((j for j in metrics_store.list_scheduled_jobs(company_id)
                 if j["engine_kind"] == JOB_KIND), None)


def job_time(job):
    """"HH:MM" of a daily digest job; None when its cron is anything else."""
    m = re.fullmatch(r"(\d{1,2}) (\d{1,2}) \* \* \*", (job or {}).get("cron_expr") or "")
    return f"{int(m[2]):02d}:{int(m[1]):02d}" if m else None


def parse_time(value):
    """(hour, minute) from "HH:MM", or None."""
    m = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)", value if isinstance(value, str) else "")
    return (int(m[1]), int(m[2])) if m else None


def save_job(company_id, *, enabled, time, channels):
    """Create or update the account's digest job; returns it."""
    hour, minute = parse_time(time)
    fields = {"cron_expr": f"{minute} {hour} * * *", "delivery_channels": list(channels),
              "active": bool(enabled)}
    job = get_job(company_id)
    if job:
        metrics_store.update_scheduled_job(company_id, job["id"], **fields)
    else:
        metrics_store.create_scheduled_job(company_id, JOB_NAME, engine_kind=JOB_KIND,
                                           source_mode=SOURCE_LATEST_UPLOAD, **fields)
    return get_job(company_id)


# ---------------------------------------------------------------------------
# One fire
# ---------------------------------------------------------------------------
def _last_sent_at(job_id):
    """When a digest last reached the seller, so a failed or empty morning's changes are
    carried into the next one. None (= the page's default window) before the first."""
    return next((d["created_at"] for d in metrics_store.list_deliveries(job_id=job_id)
                 if d["status"] == DELIVERY_SENT), None)


def send(job, *, recipient_email=None):
    """Build and send one digest for `job` (a metrics_store job dict). Returns the status
    for the job row: succeeded when at least one channel took it, failed when none did,
    STATUS_NOTHING when there was nothing worth sending."""
    company_id = job["company_id"]
    data = operator_today.build(company_id, since=_last_sent_at(job["id"]))
    if not worth_sending(data):
        return STATUS_NOTHING
    message = compose(data, company_name=job.get("company_name"),
                      url=f"{config.app_base_url()}/today")
    results = delivery.deliver_digest(
        company_id=company_id, job_id=job["id"],
        occurrence=job.get("occurrence") or data["today"],
        channels=job.get("delivery_channels") or [], recipient_email=recipient_email,
        **message)
    return RUN_SUCCEEDED if any(r["ok"] for r in results) else RUN_FAILED
