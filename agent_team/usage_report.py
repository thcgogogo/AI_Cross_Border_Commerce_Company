"""
usage_report.py — 使用记录 as the owner of the site reads them on /owner (docs/usage-records.md).

Added up from the records on every request; nothing here is stored. All words are English,
because only the owner reads them. An account that has not answered the notice, or that switched
recording off and has no records left, shows its email, name, company and sign-up day and nothing
else: "not recorded" is never shown as zero use. Figures of what is known only in part say so
(`unpriced` calls of a model without a catalogue price, None in the sales).
"""
import csv
import io
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import case, func

from . import config, usage
from .db import session_scope
from .models import (USAGE_ACTION, USAGE_ERROR, USAGE_PAGE, USAGE_RUN, Account, Company, SalesTotal,
                     UsageChoice, UsageEvent, UsageModelCall)
from .operator_items import business_today

PERIODS = (7, 30, 90, 364)              # the last one in whole weeks
RECORDED, OFF, NOT_ASKED = "recorded", "off", "not asked"
_NEWEST_ERRORS, _NEWEST_STEPS = 100, 200
_SIGN_INS = ("sign_in", "sign_up")
E, M = UsageEvent, UsageModelCall
# Something went wrong inside the app. A refusal (a wrong file, a missing field) is told apart.
_FAILED = ~E.ok & (E.status.is_(None) | (E.status >= 500))
_REFUSED = ~E.ok & (E.status < 500)
_BY_HAND = E.kind != USAGE_RUN              # what a person did: runs also start on a schedule


def _count(condition):
    return func.coalesce(func.sum(case((condition, 1), else_=0)), 0)


def visits(times, gap, last):
    """(visits, minutes) of one account from the ordered times of its steps. A pause longer than
    `gap` ends a visit, and the last step of each visit counts for `last`."""
    count, spent, before = 0, timedelta(), None
    for at in times:
        if before is None or at - before > gap:
            count, spent = count + 1, spent + last
        else:
            spent += at - before
        before = at
    return count, round(spent.total_seconds() / 60)


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------
def _name(kind, name):
    """What a recorded step is called on the page. A function of the app keeps its own name."""
    rules = usage.pack()
    if kind == USAGE_ACTION and name in usage.actions():
        return usage.actions()[name][1]
    return {USAGE_PAGE: rules["pages"], USAGE_RUN: rules["work"]}.get(kind, {}).get(name, name)


def _model(name):
    if name == usage.SEVERAL:
        return "Several models together"
    return (config.get_model(name) or {}).get("label", name)


def _provider(name):
    return (config.PROVIDERS.get(name) or {}).get("label", name) if name else ""


def _file_kind(name):
    return usage.pack()["file_kinds"].get(name, name.upper())


# ---------------------------------------------------------------------------
# The accounts
# ---------------------------------------------------------------------------
def _accounts(session):
    """{company id: account} of everybody who can sign in, in the order they signed up, and the
    accounts that have not used anything yet under None ids."""
    newest = session.query(func.max(UsageChoice.id)).group_by(UsageChoice.company_id)
    choices = {c.company_id: c for c in
               session.query(UsageChoice).filter(UsageChoice.id.in_(newest))}
    out = []
    for account, company in (session.query(Account, Company).outerjoin(
            Company, Company.account_email == Account.email)
            .order_by(Account.created_at, Account.id)):
        choice = choices.get(company.id) if company else None
        current = choice is not None and choice.notice == usage.pack()["notice"]
        out.append({"id": company.id if company else None, "email": account.email or "",
                    "name": account.name or "", "company": account.company or "",
                    "joined": account.created_at.date().isoformat(),
                    "state": NOT_ASKED if not current else RECORDED if choice.recording else OFF})
    return out


def _use(session, mine_e, mine_m):
    """{company id: figures} of the period."""
    rules, out = usage.pack(), {}
    for cid, last, days, actions, files, failed, refused in session.query(
            E.company_id, func.max(case((_BY_HAND, E.created_at))),
            func.count(func.distinct(case((_BY_HAND, E.day)))), _count(E.kind == USAGE_ACTION),
            func.coalesce(func.sum(E.files), 0), _count(_FAILED), _count(_REFUSED)
            ).filter(*mine_e).group_by(E.company_id):
        out[cid] = {"last_seen": _iso(last), "active_days": days, "actions": actions,
                    "files": files, "failed": failed, "refused": refused}
    for cid, last in session.query(E.company_id, func.max(E.created_at)).filter(
            *mine_e, E.kind == USAGE_ACTION, E.name.in_(_SIGN_INS)).group_by(E.company_id):
        out[cid]["last_sign_in"] = _iso(last)
    times = {}
    for cid, at in session.query(E.company_id, E.created_at).filter(
            *mine_e, _BY_HAND).order_by(E.created_at):
        times.setdefault(cid, []).append(at)
    for cid, of in times.items():
        out[cid]["visits"], out[cid]["minutes"] = visits(
            of, timedelta(minutes=rules["visit_gap_minutes"]),
            timedelta(minutes=rules["last_step_minutes"]))
    for cid, calls, own, site, unpriced in session.query(
            M.company_id, func.count(), *_costs()).filter(*mine_m).group_by(M.company_id):
        out.setdefault(cid, {}).update(calls=calls, cost_own=_money(own), cost_site=_money(site),
                                       unpriced=unpriced)
    return out


def _costs():
    """¥ on sellers' own keys, ¥ on the keys of the site, calls without a known price."""
    return (func.sum(case((M.own_key, M.cost_cny))), func.sum(case((~M.own_key, M.cost_cny))),
            _count(M.cost_cny.is_(None)))


def _iso(at):
    return at.isoformat() + "Z" if at else None


def _money(amount, places="0.01"):
    """A string with two places, so that no browser rounds it. An amount too small to show in
    them keeps four."""
    amount = Decimal(str(amount or 0))
    if amount and abs(amount) < Decimal(places):
        places = "0.0001"
    return str(amount.quantize(Decimal(places)))


_EMPTY = {"last_seen": None, "last_sign_in": None, "active_days": 0, "visits": 0, "minutes": 0,
          "actions": 0, "files": 0, "failed": 0, "refused": 0, "calls": 0, "cost_own": "0.00",
          "cost_site": "0.00", "unpriced": 0}


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------
def overview(days=30, company_id=None):
    """Everything /owner shows for the last `days`, of all accounts or of one. None when there
    is no such account."""
    days = days if days in PERIODS else 30
    today = business_today()
    first = today - timedelta(days=days - 1)
    with session_scope() as session:
        accounts = _accounts(session)
        if company_id is not None:
            accounts = [a for a in accounts if a["id"] == company_id]
            if not accounts:
                return None
        one = lambda table: ((table.day >= first,) if company_id is None
                             else (table.day >= first, table.company_id == company_id))
        mine_e, mine_m = one(E), one(M)
        use = _use(session, mine_e, mine_m)
        for a in accounts:
            # What was recorded before the switch went off stays until it is deleted or too old.
            seen = a["state"] == RECORDED or a["id"] in use
            a["use"] = {**_EMPTY, **use.get(a["id"], {})} if seen else None
        names = {a["id"]: a["email"] for a in accounts if a["id"]}
        out = {
            "days": days, "periods": PERIODS, "from": first.isoformat(), "to": today.isoformat(),
            "account": accounts[0] if company_id is not None else None,
            "accounts": accounts, "keep_days": config.usage_keep_days(),
            "available": config.usage_records(), "contact": bool(config.site_contact()),
            "spans": _spans(session, mine_e, first, days),
            "features": _features(session, mine_e), "pages": _pages(session, mine_e),
            "runs": _runs(session, mine_e), "file_kinds": _file_kinds(session, mine_e),
            "models": _models(session, mine_m), "work": _work(session, mine_m),
            "problems": _problems(session, mine_e), "newest_errors": _newest(session, mine_e, names),
            "sales": _sales(session, names),
            "steps": _steps(session, mine_e) if company_id is not None else [],
        }
        own, site, unpriced = session.query(*_costs()).filter(*mine_m).one()
        used = [a["use"] for a in accounts if a["use"]]
        out["totals"] = {
            "accounts": len(accounts),
            "recorded": sum(a["state"] == RECORDED for a in accounts),
            "active": sum(bool(u["active_days"]) for u in used),
            **{k: sum(u[k] for u in used) for k in ("actions", "files", "failed", "refused",
                                                    "calls", "minutes")},
            "cost_own": _money(own), "cost_site": _money(site), "unpriced": unpriced}
    return out


def _spans(session, mine, first, days):
    """One entry for each day, or for each week of a period too long for one bar a day; also
    where nothing happened. An account counts once in each."""
    length = 7 if days > PERIODS[-2] else 1
    out = [{"from": (first + timedelta(days=n)).isoformat(),
            "to": (first + timedelta(days=n + length - 1)).isoformat(),
            "active": set(), "actions": 0, "failed": 0} for n in range(0, days, length)]
    for day, cid, by_hand, actions, failed in session.query(
            E.day, E.company_id, _count(_BY_HAND), _count(E.kind == USAGE_ACTION), _count(_FAILED)
            ).filter(*mine).group_by(E.day, E.company_id):
        at = (day - first).days // length
        if at >= len(out):              # recorded after midnight, while this was being read
            continue
        if by_hand:
            out[at]["active"].add(cid)
        out[at]["actions"] += actions
        out[at]["failed"] += failed
    return [{**span, "active": len(span["active"])} for span in out]


def _by_name(session, mine, kind):
    return {name: {"count": count, "accounts": accounts, "failed": failed, "refused": refused,
                   "last": day.isoformat()}
            for name, count, accounts, failed, refused, day in session.query(
                E.name, func.count(), func.count(func.distinct(E.company_id)), _count(_FAILED),
                _count(_REFUSED), func.max(E.day)).filter(*mine, E.kind == kind).group_by(E.name)}


def _features(session, mine):
    """Every action there is, also those nobody used, in the order of usage.yaml."""
    found, none = _by_name(session, mine, USAGE_ACTION), {
        "count": 0, "accounts": 0, "failed": 0, "refused": 0, "last": None}
    return [{"key": key, "area": area, "name": name, **found.get(key, none)}
            for key, (area, name) in usage.actions().items()]


def _ranked(found, kind):
    return sorted(({"key": key, "name": _name(kind, key), **row} for key, row in found.items()),
                  key=lambda r: (-r["count"], r["name"]))


def _pages(session, mine):
    return _ranked(_by_name(session, mine, USAGE_PAGE), USAGE_PAGE)


def _runs(session, mine):
    return _ranked(_by_name(session, mine, USAGE_RUN), USAGE_RUN)


def _file_kinds(session, mine):
    """How many uploads held a kind of file. One upload can hold several."""
    counts = {}
    for kinds, count in session.query(E.file_kinds, func.count()).filter(
            *mine, E.file_kinds.isnot(None)).group_by(E.file_kinds):
        for kind in kinds.split(","):
            counts[kind] = counts.get(kind, 0) + count
    return sorted(({"name": _file_kind(k), "count": n} for k, n in counts.items()),
                  key=lambda r: (-r["count"], r["name"]))


def _models(session, mine):
    return [{"model": _model(model), "provider": _provider(provider), "own_key": own,
             "calls": calls, "accounts": accounts, "input_tokens": given, "output_tokens": got,
             "cost": _money(cost), "unpriced": unpriced}
            for model, provider, own, calls, accounts, given, got, cost, unpriced in session.query(
                M.model, M.provider, M.own_key, func.count(),
                func.count(func.distinct(M.company_id)), func.sum(M.input_tokens),
                func.sum(M.output_tokens), func.sum(M.cost_cny), _count(M.cost_cny.is_(None)))
            .filter(*mine).group_by(M.model, M.provider, M.own_key)
            .order_by(func.count().desc(), M.model, M.own_key)]


def _work(session, mine):
    """What the models were used for."""
    found = {}
    for work, calls, cost, unpriced in session.query(
            M.work, func.count(), func.sum(M.cost_cny), _count(M.cost_cny.is_(None))
            ).filter(*mine).group_by(M.work):
        row = found.setdefault(_name(USAGE_RUN, work), [0, Decimal(0), 0])
        row[0], row[1], row[2] = row[0] + calls, row[1] + (cost or 0), row[2] + unpriced
    return sorted(({"name": name, "calls": calls, "cost": _money(cost), "unpriced": unpriced}
                   for name, (calls, cost, unpriced) in found.items()),
                  key=lambda r: (-r["calls"], r["name"]))


_WHERE = {USAGE_ACTION: "Action", USAGE_RUN: "Background work", USAGE_ERROR: "Another request"}


def _problems(session, mine):
    """What went wrong, the same kinds of problems together."""
    return [{"where": _WHERE.get(kind, kind), "name": _name(kind, name), "reason": reason or "",
             "status": status, "count": count, "accounts": accounts, "last": day.isoformat()}
            for kind, name, reason, status, count, accounts, day in session.query(
                E.kind, E.name, E.reason, E.status, func.count(),
                func.count(func.distinct(E.company_id)), func.max(E.day))
            .filter(*mine, ~E.ok).group_by(E.kind, E.name, E.reason, E.status)
            .order_by(func.max(E.day).desc(), func.count().desc(), E.name)]


def _newest(session, mine, names):
    return [{"at": _iso(e.created_at), "email": names.get(e.company_id, ""),
             "where": _WHERE.get(e.kind, e.kind), "name": _name(e.kind, e.name),
             "reason": e.reason or "", "status": e.status}
            for e in session.query(E).filter(*mine, _FAILED).order_by(E.id.desc())
            .limit(_NEWEST_ERRORS)]


def _steps(session, mine):
    """The newest steps of one account."""
    return [{"at": _iso(e.created_at), "kind": e.kind, "name": _name(e.kind, e.name), "ok": e.ok,
             "reason": e.reason or "", "took_ms": e.took_ms, "files": e.files,
             "file_kinds": [_file_kind(k) for k in (e.file_kinds or "").split(",") if k]}
            for e in session.query(E).filter(*mine).order_by(E.id.desc()).limit(_NEWEST_STEPS)]


def _sales(session, names):
    """All totals that are kept, newest first: a period of the page would cut months in two."""
    rules, out = usage.pack(), []
    for r in session.query(SalesTotal).filter(SalesTotal.company_id.in_(names)).order_by(
            SalesTotal.date_to.desc(), SalesTotal.source, SalesTotal.platform):
        out.append({
            "account": r.company_id, "email": names[r.company_id],
            "source": rules["sources"].get(r.source, [r.source])[0],
            "about": rules["sources"].get(r.source, ["", ""])[1],
            "platform": rules["platforms"].get(r.platform, r.platform), "currency": r.currency,
            "month": r.month.strftime("%Y-%m") if r.month else None,
            "from": r.date_from.isoformat(), "to": r.date_to.isoformat(),
            "sales": None if r.sales is None else str(r.sales), "orders": r.orders,
            "units": r.units, "refunds": None if r.refunds is None else str(r.refunds)})
    return out


# ---------------------------------------------------------------------------
# Downloads
# ---------------------------------------------------------------------------
def _csv_accounts(data):
    use = ("last_seen", "last_sign_in", "active_days", "visits", "minutes", "actions", "files",
           "failed", "refused", "calls", "cost_own", "cost_site", "unpriced")
    yield ["Email", "Name", "Company", "Joined", "Recording", "Last seen (UTC)",
           "Last sign-in (UTC)", "Active days", "Visits", "Minutes (estimate)", "Actions", "Files",
           "Failed", "Refused", "AI calls", "AI cost on own key (CNY)",
           "AI cost on site key (CNY)", "AI calls without a known price"]
    for a in data["accounts"]:
        yield [a["email"], a["name"], a["company"], a["joined"], a["state"],
               *((a["use"] or {}).get(k) for k in use)]


def _csv_features(data):
    yield ["Area", "Action", "Times", "Accounts", "Failed", "Refused", "Last day"]
    for r in data["features"]:
        yield [r["area"], r["name"], r["count"], r["accounts"], r["failed"], r["refused"], r["last"]]


def _csv_models(data):
    yield ["Model", "Provider", "Paid by", "Calls", "Accounts", "Input tokens", "Output tokens",
           "Cost (CNY)", "Calls without a known price"]
    for r in data["models"]:
        yield [r["model"], r["provider"], "seller's key" if r["own_key"] else "site's key",
               r["calls"], r["accounts"], r["input_tokens"], r["output_tokens"], r["cost"],
               r["unpriced"]]


def _csv_errors(data):
    yield ["Where", "What", "Reason", "Status", "Times", "Accounts", "Last day"]
    for r in data["problems"]:
        yield [r["where"], r["name"], r["reason"], r["status"], r["count"], r["accounts"], r["last"]]


def _csv_sales(data):
    yield ["Email", "Source", "What it leaves out", "Platform", "Currency", "Month", "From", "To",
           "Sales", "Orders", "Units", "Refunds"]
    for r in data["sales"]:
        yield [r["email"], r["source"], r["about"], r["platform"], r["currency"], r["month"],
               r["from"], r["to"], r["sales"], r["orders"], r["units"], r["refunds"]]


TABLES = {"accounts": _csv_accounts, "features": _csv_features, "models": _csv_models,
          "errors": _csv_errors, "sales": _csv_sales}


def _cell(value):
    """A cell as a spreadsheet may open it. A text that starts like a formula, which a seller
    could choose as a name, gets a ' in front."""
    if value is None:
        return ""
    text = str(value)
    is_text = isinstance(value, str) and not text.replace(".", "", 1).lstrip("-").isdigit()
    return "'" + text if is_text and text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def download(table, days=30):
    """One table of the page as a CSV file (bytes)."""
    out = io.StringIO()
    csv.writer(out).writerows([_cell(v) for v in row] for row in TABLES[table](overview(days)))
    return ("\ufeff" + out.getvalue()).encode()
