"""
operator_today.py — The morning page (/today): daily operator, step 3 (design doc:
"Daily operator: lasting items and the morning page", "Ranking and the morning page").

Python assembles the whole page from the lasting items (`operator_items`) and the latest
现金位置 run; no model is called. The page has five parts:

  - cash line: available now, the next crunch and its shortfall, and the date of the data;
  - act on these: up to TOP_N open items, ranked by tier, money at stake, then age. An
    item older than the files reach comes back here when its deadline is near;
  - since last time: new, worse, reopened and resolved items since the seller last looked;
  - needs a look: closures held for the seller, and items older than the files reach;
  - everything else, grouped by source.

Each action calls the existing worklist classify function, so learned rules keep working
and the old worklist pages stay in step. Nothing here sends a message or moves money:
催收 reaches 'sent' only through the human /api/ar/dunning/<id>/send route, which this
page only links to. Amounts are never added across sources.
"""

from datetime import datetime, timedelta, timezone

from . import cash_templates, metrics_store, operator_items
from .models import (ITEM_CLOSED_BY_DATA, ITEM_DECIDED, ITEM_HELD, ITEM_OPEN,
                     ITEM_OUT_OF_WINDOW, ITEM_SNOOZED)

TOP_N = 5
SNOOZE_DAYS = (3, 7)
# With no earlier visit, "since last time" covers this many days; never more than the cap.
DEFAULT_SINCE_DAYS = 7
MAX_SINCE_DAYS = 31

SOURCE_LABELS = {
    "cash": "现金位置", "settlement": "对账", "ar": "应收", "threeflow": "三流合一",
    "rebate": "退税", "invoice": "发票审核", "vatexempt": "无票免税",
}
SOURCE_ORDER = tuple(SOURCE_LABELS)

# What a source's deadline is, on the page and in the 晨报 ("截止" for the others).
DEADLINE_LABELS = {"ar": "到期日", "rebate": "收汇截止"}
# What a 退税 deadline means, shown once it is near and once it has passed.
_REBATE_NOTES = (
    "截止日前仍未收汇，已退的税款要缴回。合同约定更晚收汇、或符合「视同收汇」的除外，请与会计确认。",
    "已过收汇截止日，已退的税款要缴回；收汇后，可在报关出口之日起 36 个月内再申报。"
    "合同约定更晚收汇、或符合「视同收汇」的除外，请与会计确认。")

# The seller's choices per source: (action key, worklist label, button text). The label is
# exactly what the old worklist page's classify sends, so learned rules keep working.
ACTIONS = {
    "settlement": (("investigate", "挂账", "待查（挂账）"),
                   ("expected", "已核对", "正常，已核对"),
                   ("refund", "这是退款", "这是退款")),
    "ar": (("paid", "已收款", "已收款"),
           ("dispute", "争议", "有争议")),
    "cash": (),
}
for _kind in operator_items.CROSSBORDER_KINDS:
    ACTIONS[_kind] = (("checked", "已核实", "已核实"),)

# Worklist classify functions by table (operator_items.latest_row_ref = "<table>:<id>").
_CLASSIFY = {
    "settlement_exceptions": metrics_store.classify_settlement_exception,
    "ar_flags": metrics_store.classify_ar_flag,
    "crossborder_flags": metrics_store.classify_crossborder_flag,
}
_TABLES = {"settlement": "settlement_exceptions", "ar": "ar_flags"}
_TABLES.update({k: "crossborder_flags" for k in operator_items.CROSSBORDER_KINDS})

# Where each source's own page lives (the 跨境财务 hub's sub-tabs).
_TABS = {"settlement": "recon", "ar": "ar", "cash": "cash"}
_LINK_TEXT = {"settlement": "查看对账明细", "ar": "查看应收与催收草稿", "cash": "打开现金计划"}


class UnknownAction(ValueError):
    """The action is not one this item's source offers."""


def parse_since(value, *, now=None):
    """The start of "since last time" as naive UTC. `value` is an ISO time from the
    browser (its previous visit); missing or unreadable means DEFAULT_SINCE_DAYS ago, and
    it is never earlier than MAX_SINCE_DAYS ago or later than now."""
    now = now or datetime.utcnow()
    since = None
    if value:
        try:
            since = datetime.fromisoformat(str(value).strip())
        except ValueError:
            since = None
    if since is not None and since.tzinfo is not None:
        since = since.astimezone(timezone.utc).replace(tzinfo=None)
    if since is None:
        since = now - timedelta(days=DEFAULT_SINCE_DAYS)
    return min(max(since, now - timedelta(days=MAX_SINCE_DAYS)), now)


def _link(item):
    kind = item["source_kind"]
    tab = _TABS.get(kind, kind)
    run_id = item.get("last_seen_run_id")
    href = f"/cross-border/{tab}" + (f"/{run_id}" if run_id and kind != "cash" else "")
    return {"href": href, "label": _LINK_TEXT.get(kind, "查看是哪几笔")}


def _view(item, freshness, today):
    """An item as the page shows it: its facts plus label, staleness, what its deadline is
    and whether it has passed, actions and link."""
    kind = item["source_kind"]
    deadline = item.get("deadline")
    past = bool(deadline and deadline < today.isoformat())
    due = operator_items.due_now(item, today)
    return dict(item,
                source_label=SOURCE_LABELS.get(kind, kind),
                stale=bool((freshness.get(kind) or {}).get("stale")),
                past_deadline=past, due=due,
                deadline_label=DEADLINE_LABELS.get(kind, "截止"),
                deadline_note=_REBATE_NOTES[past] if kind == "rebate" and due else "",
                actions=[{"key": k, "label": text} for k, _, text in ACTIONS.get(kind, ())],
                link=_link(item))


def _fx_to_cny(company_id, cash_report):
    """USD→CNY at the rate the 现金位置 engine used (latest run, else the seller's setting,
    else the template default). For ordering only; the page shows original currencies."""
    rate = ((cash_report or {}).get("summary") or {}).get("fx_rate")
    if not rate:
        settings = metrics_store.get_cash_settings(company_id) or {}
        rate = (settings.get("assumptions") or {}).get("fx_rate")
    try:
        rate = float(rate or cash_templates.DEFAULT_FX_RATE)
    except (TypeError, ValueError):
        rate = float(cash_templates.DEFAULT_FX_RATE)
    return {"USD": rate, "CNY": 1.0, "RMB": 1.0}


def _cash_line(cash_report, freshness):
    if not cash_report:
        return None
    position = cash_report.get("position") or {}
    crunch = cash_report.get("crunch") or {}
    return {
        "run_id": cash_report.get("run_id"),
        "available_now": position.get("available_now"),
        "as_of": position.get("as_of")
        or (cash_report.get("data_completeness") or {}).get("as_of"),
        "crunch_date": crunch.get("date") or None,
        "shortfall": crunch.get("shortfall") if crunch.get("date") else None,
        "created_at": cash_report.get("created_at"),
        "stale": bool((freshness.get("cash") or {}).get("stale")),
        "link": "/cross-border/cash",
    }


def _source_order(kind):
    return SOURCE_ORDER.index(kind) if kind in SOURCE_ORDER else len(SOURCE_ORDER)


def build(company_id, *, since=None, today=None, now=None):
    """The whole morning page as one dict. Wakes snoozed items that are due first."""
    today, now = today or operator_items.business_today(), now or datetime.utcnow()
    since_at = parse_since(since, now=now)
    operator_items.wake_due(company_id, today=today, now=now)

    freshness = operator_items.source_freshness(company_id, today=today)
    reports = metrics_store.list_cash_reports(company_id, limit=1)
    cash_report = reports[0] if reports else None
    fx = _fx_to_cny(company_id, cash_report)

    items = operator_items.list_items(company_id)
    views = {it["id"]: _view(it, freshness, today) for it in items}
    by_state = {}
    for v in views.values():
        by_state.setdefault(v["state"], []).append(v)

    # No later file will speak about an item older than the files reach, so its deadline does.
    beyond = by_state.get(ITEM_OUT_OF_WINDOW, [])
    ranked = operator_items.rank_items(
        by_state.get(ITEM_OPEN, []) + [v for v in beyond if v["due"]],
        today=today, fx_to_cny=fx)
    act_on, rest = ranked[:TOP_N], ranked[TOP_N:]

    since_last = [dict(c, item=views[c["item_id"]])
                  for c in operator_items.changes_since(company_id, since_at)
                  if c["item_id"] in views]

    held = []
    for b in operator_items.held_batches(company_id):
        held.append(dict(b, source_label=SOURCE_LABELS.get(b["source_kind"], b["source_kind"]),
                         items=[views[i] for i in b["item_ids"] if i in views]))

    groups = {}
    for v in rest + by_state.get(ITEM_SNOOZED, []) + by_state.get(ITEM_DECIDED, []):
        groups.setdefault(v["source_kind"], []).append(v)
    everything_else = [{"source_kind": k, "source_label": SOURCE_LABELS.get(k, k),
                        "items": groups[k]}
                       for k in sorted(groups, key=_source_order)]

    unclosed = [v for v in views.values() if v["state"] in
                (ITEM_OPEN, ITEM_SNOOZED, ITEM_DECIDED, ITEM_HELD, ITEM_OUT_OF_WINDOW)]
    counts = operator_items.counts_by_source(unclosed)
    sources = sorted(set(freshness) | set(counts), key=_source_order)
    return {
        "today": today.isoformat(),
        "since": since_at.replace(tzinfo=timezone.utc).isoformat(),
        "cash": _cash_line(cash_report, freshness),
        "act_on": act_on,
        "since_last": since_last,
        "needs_look": {"held": held,
                       "out_of_window": [v for v in beyond if not v["due"]]},
        "everything_else": everything_else,
        "sources": [{"source_kind": k, "source_label": SOURCE_LABELS.get(k, k),
                     "open_count": counts.get(k, 0),
                     "latest_upload": (freshness.get(k) or {}).get("latest_upload"),
                     "stale": bool((freshness.get(k) or {}).get("stale"))}
                    for k in sources],
        "snooze_days": list(SNOOZE_DAYS),
        "has_data": bool(items or cash_report or freshness),
    }


def act(company_id, item_id, action, *, now=None):
    """Apply one of the item's actions: classify its newest worklist row with the same
    label the old worklist page uses (so its learned rule is written), then record the
    decision on the item. None when the item is missing, another company's or closed.
    Raises UnknownAction when the item's source does not offer `action`."""
    item = operator_items.get_item(company_id, item_id)
    if item is None or item["state"] == ITEM_CLOSED_BY_DATA:
        return None
    kind = item["source_kind"]
    label = next((lab for k, lab, _ in ACTIONS.get(kind, ()) if k == action), None)
    if label is None:
        raise UnknownAction(action)
    worklist_updated = False
    table, _, row_id = (item.get("latest_row_ref") or "").partition(":")
    if table == _TABLES.get(kind) and row_id.isdigit():
        worklist_updated = bool(_CLASSIFY[table](company_id, int(row_id), label))
    decided = operator_items.decide(company_id, item_id, label, now=now)
    if decided is None:
        return None
    return {"item": decided, "worklist_updated": worklist_updated}
