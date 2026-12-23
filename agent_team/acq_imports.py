"""
acq_imports.py — AI 获客: recognise, read and keep the reports a seller downloads (design
doc: "AI 获客: design of the first six features", step 2).

Two Amazon ad reports so far, told apart by their columns:

  * the search term report (SOURCE_ADS): what shoppers typed, one row per day;
  * the advertised product report (SOURCE_PRODUCTS): which products each ad group sells.
    Kept in the same table: `product_id` is the ASIN and `term` the SKU.

An upload is all or nothing: one unreadable cell stops it, with the file, the row and the
reason, and nothing is saved. Nothing is read as 0 and no date is guessed.

Files overlap and arrive in any order. A row is known by its day and its place in the
account, so uploading the same days again replaces them. Each row remembers the last day of
the file it came from (`as_of`, in `market_json`): Amazon keeps crediting orders for a week,
so a day is final only once a file reaches a week past it, and an older file never replaces
a newer one.
"""
import hashlib
import json
import re
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache

from sqlalchemy.exc import IntegrityError

from . import acq_costs, operator_items
from .acq_costs import PackError, ProductError, as_text, plain_number
from .db import session_scope
from .models import ACQ_SOURCE_ADS as SOURCE_ADS
from .models import ACQ_SOURCE_PRODUCTS as SOURCE_PRODUCTS
from .models import AcqSearchTerm

AMAZON = "amazon"
MAX_ROWS = 100_000
KIND_LABELS = {SOURCE_ADS: "搜索词报告", SOURCE_PRODUCTS: "推广的商品报告"}
LABELS = {"date": "日期", "campaign": "广告活动", "ad_group": "广告组", "term": "搜索词",
          "product_id": "ASIN", "clicks": "点击量", "spend": "花费", "orders": "订单数",
          "impressions": "展示量", "sales": "销售额", "date_from": "开始日期",
          "date_to": "结束日期", "country": "国家", "currency": "币种", "targeting": "投放",
          "match_type": "匹配类型", "sku": "SKU"}
# What a verdict cannot do without. The rest is used when the file has it.
NEEDED = {SOURCE_ADS: ("campaign", "ad_group", "term", "clicks", "spend", "orders"),
          SOURCE_PRODUCTS: ("campaign", "ad_group", "product_id")}
COUNTS = ("impressions", "clicks", "orders")
AMOUNTS = ("spend", "sales")
SIZES = {"campaign": 255, "ad_group": 255, "targeting": 255, "term": 512}
RULES = ("chance", "min_orders", "credit_days", "judge_days", "quiet_days", "stale_days",
         "average_clicks", "max_step_pct", "whole_currencies")
_CHUNK = 500


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def ads_pack():
    pack = acq_costs.need(acq_costs.load_yaml("amazon_ads"), "amazon_ads",
                          ("columns", "match_types", "total_words", "code_pattern", "rules"))
    unknown = set(pack["columns"]) - set(LABELS)
    if unknown:
        raise PackError(f"amazon_ads.yaml: unknown columns {sorted(unknown)}")
    acq_costs.need(pack["columns"], "amazon_ads", LABELS)
    acq_costs.need(pack["rules"], "amazon_ads", RULES)
    return pack


def validate_pack():
    pack = ads_pack()
    _column_index(pack)
    try:
        re.compile(pack["code_pattern"])
    except re.error as e:
        raise PackError(f"amazon_ads.yaml: code_pattern: {e}") from e


def _column(value, currencies=()):
    """(comparable name, currency it states). Brackets holding a symbol or a currency are
    dropped; "(halo)" stays, because it makes another column."""
    found = []

    def bracket(match):
        inner = match[1].strip()
        if inner.upper() in currencies:
            found.append(inner.upper())
            return ""
        return inner if any(c.isalnum() for c in inner) else ""

    text = re.sub(r"[（(\[【](.*?)[）)\]】]", bracket, as_text(value))
    return re.sub(r"[\s_\-.#]", "", text).lower(), (found or [None])[0]


def _column_index(pack):
    index = {}
    for field, names in pack["columns"].items():
        for name in names:
            if index.setdefault(_column(name)[0], field) != field:
                raise PackError(f"amazon_ads.yaml: '{name}' names two columns")
    return index


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------
_WRITTEN = ("%b %d, %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y", "%d-%b-%Y", "%Y%m%d")


def read_dates(texts):
    """{text: date} for every date a file holds. "03/04/2026" can be two days, so the whole
    file decides which part is the month; raises ProductError when it cannot."""
    out, parts = {}, {}
    for text in set(texts):
        try:
            iso = re.match(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})(?!\d)", text)
            slashed = re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})", text)
            if iso:
                out[text] = date(*map(int, iso.groups()))
            elif slashed:
                parts[text] = tuple(map(int, slashed.groups()))
            else:
                out[text] = next(d for d in map(lambda f: _strptime(text, f), _WRITTEN) if d)
        except (ValueError, StopIteration):
            raise ProductError(f"日期看不懂：{text[:40] or '（空）'}") from None
    if parts:
        day_first = any(a > 12 for a, _b, _y in parts.values())
        month_first = any(b > 12 for _a, b, _y in parts.values())
        if day_first == month_first:
            raise ProductError(f"日期分不清月和日：{next(iter(parts))}。"
                               "请把日期列改成 2026-12-31 这样的格式。")
        for text, (a, b, year) in parts.items():
            try:
                out[text] = date(year, b, a) if day_first else date(year, a, b)
            except ValueError:
                raise ProductError(f"日期看不懂：{text}") from None
    return out


def _strptime(text, form):
    try:
        return datetime.strptime(text, form).date()
    except ValueError:
        return None


def _columns(header, pack, currencies):
    """({position: field}, currency named in a header) or raises ProductError."""
    index, found, currency = _column_index(pack), {}, None
    for at, cell in enumerate(header):
        name, stated = _column(cell, currencies)
        field = index.get(name)
        if field is None:
            continue
        if field in found.values():
            raise ProductError(f"有两列都是「{LABELS[field]}」，请只留一列。")
        found[at] = field
        if field in AMOUNTS:
            currency = currency or stated
    return found, currency


def _kind(fields):
    """Which report has these columns; raises ProductError naming what is missing."""
    if "term" not in fields and "product_id" not in fields:
        raise ProductError("认不出这份文件。请上传 Amazon 广告的「搜索词报告」或「推广的商品报告」。")
    kind = SOURCE_ADS if "term" in fields else SOURCE_PRODUCTS
    missing = [LABELS[f] for f in NEEDED[kind] if f not in fields]
    if not {"date"} & fields and not {"date_from", "date_to"} <= fields:
        missing.append(LABELS["date"])
    if missing:
        raise ProductError(f"{KIND_LABELS[kind]}缺少这些列：{'、'.join(missing)}")
    return kind


def read_report(raw, filename, currency=""):
    """One report as {kind, digest, date_from, date_to, rows}. `currency` is what the seller
    says the amounts are in, used only when the file does not say it."""
    pack, currencies = ads_pack(), acq_costs.sheet_pack()["currencies"]
    lines = acq_costs.read_rows(raw, filename, MAX_ROWS)
    if len(lines) > MAX_ROWS + 1:
        raise ProductError(f"一份报告最多 {MAX_ROWS} 行，请把日期分成几段下载。")
    if not lines:
        raise ProductError("这份文件是空的。")
    columns, stated = _columns(lines[0], pack, currencies)
    kind = _kind(set(columns.values()))
    currency = stated or as_text(currency).upper()
    totals = {str(w).lower() for w in pack["total_words"]}
    data = []
    for at, cells in enumerate(lines[1:], start=2):
        first = next((as_text(c) for c in cells if as_text(c)), "")
        if first and first.lower() not in totals:
            data.append((at, {f: as_text(cells[i]) if i < len(cells) else ""
                              for i, f in columns.items()}))
    if not data:
        raise ProductError("这份报告里没有数据。请换一个日期范围再下载。")

    dated = ("date",) if "date" in data[0][1] else ("date_from", "date_to")
    problems = [f"第 {at} 行：日期是空的" for at, row in data if not all(row[f] for f in dated)]
    if problems:
        raise ProductError(problems)
    days, rows = read_dates(row[f] for _at, row in data for f in dated), {}
    asin = re.compile(acq_costs.platform_packs()[AMAZON]["id_pattern"])
    for at, row in data:
        try:
            _add_row(rows, kind, row, [days[row[f]] for f in dated], currency, currencies,
                     pack["match_types"], asin)
        except ProductError as e:
            problems += [f"第 {at} 行：{m}" for m in e.messages]
    if problems:
        raise ProductError(problems)
    date_to = max(r["date_to"] for r in rows.values())
    if date_to > operator_items.business_today() + timedelta(days=1):
        raise ProductError(f"报告里有还没到的日期：{date_to.isoformat()}。请检查日期列。")
    return {"kind": kind, "digest": hashlib.sha256(raw).hexdigest(),
            "date_from": min(r["date_from"] for r in rows.values()), "date_to": date_to,
            "rows": rows}


def _add_row(rows, kind, row, days, currency, currencies, match_types, asin):
    """Read one line into `rows`. Lines that differ only in a column we do not use (a
    portfolio, a placement) are added together."""
    problems, start, end = [], days[0], days[-1]
    if kind == SOURCE_ADS and start != end:
        raise ProductError("这一行是好几天的合计。下载搜索词报告时，请把时间单位选成「每天」。")
    if end < start:
        problems.append("结束日期早于开始日期")
    out = {"date_from": start, "date_to": end}
    for field in ("campaign", "ad_group"):
        out[field] = row[field][:SIZES[field]]
        if not out[field]:
            problems.append(f"{LABELS[field]}是空的")
    out["country"] = row.get("country", "")[:64]
    out["targeting"] = row.get("targeting", "")[:SIZES["targeting"]]
    out["match_type"] = _match(row.get("match_type"), out["targeting"], match_types)
    code = re.sub(r"\s", "", row.get("product_id", "")).upper()
    if code and not asin.fullmatch(code):
        problems.append(f"ASIN 的格式不对：{code[:40]}")
    out["product_id"] = code or None
    if kind == SOURCE_ADS:
        out["term"] = re.sub(r"\s+", " ", row["term"]).lower()[:SIZES["term"]]
        if not out["term"]:
            problems.append("搜索词是空的")
        out["currency"] = row.get("currency", "").upper() or currency
        if not out["currency"]:
            raise ProductError("文件里没有币种。请在上传前选好「报告币种」。")
        if out["currency"] not in currencies:
            problems.append(f"不支持的币种：{out['currency'][:8]}")
    else:
        out["term"], out["currency"] = row.get("sku", "")[:128], ""
        if not code:
            problems.append("ASIN 是空的")
    for field in COUNTS + AMOUNTS:
        number = plain_number(row[field]) if row.get(field) else None
        if number is None and (row.get(field) or field in NEEDED[kind]):
            problems.append(f"{LABELS[field]}不是数字：{row[field][:40] or '（空）'}")
        elif number is not None and (number < 0 or number >= 10 ** 9 or (
                field in COUNTS and number != number.to_integral_value())):
            problems.append(f"{LABELS[field]}不对：{row[field][:40]}")
        out[field] = number
    if problems:
        raise ProductError(problems)
    identity = [kind, start.isoformat(),
                end.isoformat(), *(out[f] for f in ("country", "currency", "campaign",
                                                    "ad_group", "targeting", "match_type",
                                                    "term", "product_id"))]
    key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    if key not in rows:
        rows[key] = out
        return
    for field in COUNTS + AMOUNTS:
        if out[field] is not None:
            rows[key][field] = (rows[key][field] or 0) + out[field]


def _match(value, targeting, match_types):
    """exact | phrase | broad | auto | product, the file's own word when it is another one,
    "" when the file has no such column."""
    if value is None:
        return ""
    # The new report leaves the cell blank for automatic and product targets.
    text = value.lower()
    match = next((key for key, names in match_types.items() if text in map(str, names)),
                 text[:32]) if text else "auto"
    if match == "auto" and re.match(r"(asin|category)", targeting.lower()):
        return "product"
    return match


# ---------------------------------------------------------------------------
# Keeping
# ---------------------------------------------------------------------------
@lru_cache(maxsize=4096)
def facts(market_json):
    """(country, last day of the row's file) from `market_json`: few distinct values."""
    data = json.loads(market_json)
    return data["country"], date.fromisoformat(data["as_of"])


def import_reports(company_id, files, currency=""):
    """Save reports given as [(name, bytes)]. Returns what each one held."""
    problems, reports = [], []
    for name, raw in files:
        try:
            reports.append((name, read_report(raw, name, currency)))
        except ProductError as e:
            problems += [f"{name}：{m}" if len(files) > 1 else m for m in e.messages]
    if problems:
        more = len(problems) - acq_costs.MAX_ERRORS
        raise ProductError(problems[:acq_costs.MAX_ERRORS]
                           + ([f"还有 {more} 处问题没有列出。"] if more > 0 else []))
    try:
        with session_scope() as session:
            for _name, report in sorted(reports, key=lambda r: r[1]["date_to"]):
                _store(session, company_id, report)
    except IntegrityError as e:
        raise ProductError("另一份报告正在保存，请稍后再上传。", 409) from e
    return [{"name": name, "kind": r["kind"], "label": KIND_LABELS[r["kind"]],
             "rows": len(r["rows"]), "date_from": r["date_from"].isoformat(),
             "date_to": r["date_to"].isoformat()}
            for name, r in reports]


def _store(session, company_id, report):
    T, rows, as_of = AcqSearchTerm, report["rows"], report["date_to"]
    replaced, newer = [], set()
    for pk, key, market in session.query(T.id, T.row_key, T.market_json).filter(
            T.company_id == company_id, T.platform == AMAZON, T.source == report["kind"],
            T.date_from >= report["date_from"], T.date_from <= as_of):
        if key in rows:
            if facts(market)[1] > as_of:
                newer.add(key)
            else:
                replaced.append(pk)
    for at in range(0, len(replaced), _CHUNK):
        session.query(T).filter(T.id.in_(replaced[at:at + _CHUNK])).delete(
            synchronize_session=False)
    new = []
    for key, row in rows.items():
        if key in newer:
            continue
        values = {f: row[f] for f in ("date_from", "date_to", "campaign", "ad_group",
                                      "targeting", "match_type", "term", "product_id",
                                      "currency")}
        values.update({f: None if row[f] is None else int(row[f]) for f in COUNTS})
        values.update({f: None if row[f] is None else Decimal(row[f]).quantize(
            Decimal("0.01"), ROUND_HALF_UP) for f in AMOUNTS})
        new.append({**values, "company_id": company_id, "platform": AMAZON,
                    "source": report["kind"], "row_key": key, "digest": report["digest"],
                    "market_json": json.dumps({"country": row["country"],
                                               "as_of": as_of.isoformat()})})
    if new:
        session.execute(T.__table__.insert(), new)


def clear_reports(company_id):
    """Forget every ad report of this company (an upload of the wrong shop, say). What the
    seller marked as done stays."""
    with session_scope() as session:
        return session.query(AcqSearchTerm).filter(
            AcqSearchTerm.company_id == company_id, AcqSearchTerm.platform == AMAZON,
            AcqSearchTerm.source.in_((SOURCE_ADS, SOURCE_PRODUCTS))).delete(
                synchronize_session=False)
