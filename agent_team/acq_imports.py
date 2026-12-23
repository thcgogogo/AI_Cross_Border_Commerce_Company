"""
acq_imports.py — AI 获客: recognise, read and keep the reports a seller downloads (design
doc: "AI 获客: design of the first six features", steps 2 and 3).

Four Amazon reports so far, told apart by their columns. Two about ads:

  * the search term report (SOURCE_ADS): what shoppers typed, one row per day;
  * the advertised product report (SOURCE_PRODUCTS): which products each ad group sells.
    Kept in the same table: `product_id` is the ASIN and `term` the SKU.

And two about a product's page, whose period the seller enters, because the files may not
carry it:

  * the traffic report by child item (TRAFFIC): visits, units and the buy button share;
  * the search query report (SOURCE_QUERIES): one product's impressions, clicks and
    purchases for each search, next to everyone's.

An upload is all or nothing: one unreadable cell stops it, with the file, the row and the
reason, and nothing is saved. Nothing is read as 0 and no date is guessed.

Ad files overlap and arrive in any order. A row is known by its day and its place in the
account, so uploading the same days again replaces them. Each row remembers the last day of
the file it came from (`as_of`, in `market_json`): Amazon keeps crediting orders for a week,
so a day is final only once a file reaches a week past it, and an older file never replaces
a newer one. The other two reports hold totals of a period, so the same period again
replaces the whole report.
"""
import hashlib
import json
import re
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from . import acq_costs, operator_items
from .acq_costs import PackError, ProductError, as_text, plain_number
from .db import session_scope
from .models import ACQ_SOURCE_ADS as SOURCE_ADS
from .models import ACQ_SOURCE_PRODUCTS as SOURCE_PRODUCTS
from .models import ACQ_SOURCE_QUERIES as SOURCE_QUERIES
from .models import AcqSearchTerm, AcqTraffic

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
         "average_clicks", "max_step_pct", "follow_days", "stopped_pct", "whole_currencies")
TRAFFIC = "traffic"
PERIOD_LABELS = {TRAFFIC: "流量报告", SOURCE_QUERIES: "搜索查询报告"}
PERIOD_COLUMNS = {
    TRAFFIC: {"product_id": "（子）ASIN", "parent_id": "（父）ASIN", "sessions": "访客（Sessions）",
              "page_views": "页面浏览量", "buy_button_pct": "购买按钮百分比",
              "units": "已订购商品数量", "sales": "已订购商品销售额"},
    SOURCE_QUERIES: {"term": "搜索查询", "all_impressions": "总展示量", "impressions": "ASIN 展示量",
                     "all_clicks": "总点击量", "clicks": "ASIN 点击量", "all_orders": "总购买量",
                     "orders": "ASIN 购买量", "brand": "品牌展示量", "date": "报告日期"}}
PERIOD_NEEDED = {TRAFFIC: ("product_id", "sessions", "units", "buy_button_pct"),
                 SOURCE_QUERIES: ("term", "all_impressions", "impressions", "all_clicks",
                                  "clicks", "all_orders", "orders")}
PERIOD_RULES = ("chance", "min_change_pct", "buy_button_pct", "share_gap_pct", "period_days",
                "shortest_days", "longest_days", "longest_query_days", "gap_days", "lag_days",
                "stale_days")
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


def traffic_pack():
    pack = acq_costs.need(acq_costs.load_yaml("amazon_traffic"), "amazon_traffic",
                          ("columns", "total_words", "rules"))
    acq_costs.need(pack["columns"], "amazon_traffic", PERIOD_COLUMNS)
    for kind, labels in PERIOD_COLUMNS.items():
        unknown = set(pack["columns"][kind]) - set(labels)
        if unknown:
            raise PackError(f"amazon_traffic.yaml: unknown columns {sorted(unknown)}")
        acq_costs.need(pack["columns"][kind], "amazon_traffic", labels)
    acq_costs.need(pack["rules"], "amazon_traffic", PERIOD_RULES)
    return pack


def validate_packs():
    pack = ads_pack()
    _column_index(pack["columns"], "amazon_ads")
    for columns in traffic_pack()["columns"].values():
        _column_index(columns, "amazon_traffic")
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
    return re.sub(r"[\s_\-.#:：\"“”‘’']", "", text).lower(), (found or [None])[0]


def _column_index(columns, file):
    index = {}
    for field, names in columns.items():
        for name in names:
            if index.setdefault(_column(name)[0], field) != field:
                raise PackError(f"{file}.yaml: '{name}' names two columns")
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


def _columns(header, index, labels, currencies=()):
    """({position: field}, currency named in a header) or raises ProductError."""
    found, currency = {}, None
    for at, cell in enumerate(header):
        name, stated = _column(cell, currencies)
        field = index.get(name)
        if field is None:
            continue
        if field in found.values():
            raise ProductError(f"有两列都是「{labels[field]}」，请只留一列。")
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
    other = _period_kind(lines)[0]
    if other:
        raise ProductError(f"这是{PERIOD_LABELS[other]}，请在「流失诊断」里上传。")
    columns, stated = _columns(lines[0], _column_index(pack["columns"], "amazon_ads"), LABELS,
                               currencies)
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


# ---------------------------------------------------------------------------
# Reports about a product's page: totals of the period the seller enters
# ---------------------------------------------------------------------------
def _period_kind(lines):
    """(kind, header position) of a traffic or search query report, or (None, 0). The search
    query report starts with a line about itself, so the header may come later."""
    columns = traffic_pack()["columns"]
    for at, cells in enumerate(lines[:5]):
        names = {_column(c)[0] for c in cells}
        for kind, field in ((SOURCE_QUERIES, "term"), (TRAFFIC, "sessions")):
            if names & {_column(n)[0] for n in columns[kind][field]}:
                return kind, at
    return None, 0


def read_period(date_from, date_to):
    """The two dates of the upload form, as dates."""
    try:
        start, end = (date.fromisoformat(as_text(d)) for d in (date_from, date_to))
    except ValueError:
        raise ProductError("请填写报告的开始日期和结束日期。") from None
    if end < start:
        raise ProductError("结束日期早于开始日期。")
    return start, end


def _check_period(kind, start, end, rules):
    longest = rules["longest_days" if kind == TRAFFIC else "longest_query_days"]
    if not rules["shortest_days"] <= (end - start).days + 1 <= longest:
        raise ProductError(f"{PERIOD_LABELS[kind]}要包含 {rules['shortest_days']} 到 {longest} 天，"
                           f"现在是 {(end - start).days + 1} 天。")
    if end >= operator_items.business_today():
        raise ProductError("报告的结束日期还没过完，请选昨天或更早的日期。")


def read_period_report(raw, filename, period, product_id=""):
    """One report as {kind, digest, date_from, date_to, product_id, currency, rows}. `period`
    and `product_id` are what the seller entered."""
    pack, lines = traffic_pack(), acq_costs.read_rows(raw, filename, MAX_ROWS)
    if len(lines) > MAX_ROWS + 1:
        raise ProductError(f"一份报告最多 {MAX_ROWS} 行。")
    kind, at = _period_kind(lines)
    if kind is None:
        ads = {_column(n)[0] for n in ads_pack()["columns"]["campaign"]}
        if lines and ads & {_column(c)[0] for c in lines[0]}:
            raise ProductError("这是广告报告，请在下面的「广告词清理」里上传。")
        raise ProductError("认不出这份文件。请上传「按子商品」的流量报告，或搜索查询报告。")
    labels = PERIOD_COLUMNS[kind]
    columns, _ = _columns(lines[at], _column_index(pack["columns"][kind], "amazon_traffic"),
                          labels)
    fields = set(columns.values())
    if kind == TRAFFIC and "product_id" not in fields and "parent_id" in fields:
        raise ProductError("这份是按父商品的报告。请下载「按子商品」的那一份。")
    if kind == SOURCE_QUERIES and "impressions" not in fields and "brand" in fields:
        raise ProductError("这份是品牌视图。请选「ASIN 视图」再下载。")
    missing = [labels[f] for f in PERIOD_NEEDED[kind] if f not in fields]
    if missing:
        raise ProductError(f"{PERIOD_LABELS[kind]}缺少这些列：{'、'.join(missing)}")
    totals, data = {str(w).lower() for w in pack["total_words"]}, []
    for line, cells in enumerate(lines[at + 1:], start=at + 2):
        first = next((as_text(c) for c in cells if as_text(c)), "")
        if first and first.lower() not in totals:
            data.append((line, {f: as_text(cells[i]) if i < len(cells) else ""
                                for i, f in columns.items()}))
    if not data:
        raise ProductError("这份报告里没有数据。请换一个日期范围再下载。")
    report = {"kind": kind, "digest": hashlib.sha256(raw).hexdigest(), "product_id": "",
              "currency": None}
    if kind == TRAFFIC:
        report["rows"], report["currency"] = _traffic_rows(data, labels)
    else:
        about = " ".join(as_text(c) for cells in lines[:at] for c in cells)
        report["product_id"] = _about_product(about, product_id)
        period = _about_period(about, data, period)
        report["rows"] = _query_rows(data, labels)
    _check_period(kind, *period, pack["rules"])
    return {**report, "date_from": period[0], "date_to": period[1]}


def _about_product(about, chosen):
    """Which product a search query report is about: what the file says, or the seller."""
    stated = set(re.findall(r"\bB0[A-Z0-9]{8}\b", about))
    chosen = as_text(chosen).upper()
    if len(stated) > 1:
        raise ProductError("这份报告里有好几个 ASIN。请每次只选一个商品下载。")
    if stated and chosen and chosen not in stated:
        raise ProductError(f"文件里写的是 {next(iter(stated))}，不是你选的 {chosen}。")
    code = next(iter(stated), chosen)
    if not code:
        raise ProductError("文件里没有写是哪个商品。请先在「商品」里选好，再上传。")
    if not re.fullmatch(acq_costs.platform_packs()[AMAZON]["id_pattern"], code):
        raise ProductError(f"ASIN 的格式不对：{code[:40]}")
    return code


def _about_period(about, data, period):
    """The period a search query report states, or the one the seller entered when it states
    none. A reporting date outside it means the wrong dates were entered."""
    stated = re.findall(r"\d{4}-\d{2}-\d{2}", about)
    if len(stated) == 2:
        try:
            return tuple(sorted(map(date.fromisoformat, stated)))
        except ValueError:
            pass
    try:
        days = read_dates(r["date"] for _line, r in data if r.get("date")).values()
    except ProductError:            # "03/04/2026" can be two days: nothing to check against
        days = ()
    outside = [d for d in days if not period[0] <= d <= period[1]]
    if outside:
        raise ProductError(f"文件里的报告日期是 {outside[0].isoformat()}，"
                           "不在你填的日期范围里。请检查日期。")
    return period


def _whole(row, field, labels, problems, needed=True):
    """A count, or None when the cell is blank and may be."""
    text = row.get(field, "")
    number = plain_number(text) if text else None
    if number is None and (text or needed):
        problems.append(f"{labels[field]}不是数字：{text[:40] or '（空）'}")
    elif number is not None and (number < 0 or number >= 10 ** 9
                                 or number != number.to_integral_value()):
        problems.append(f"{labels[field]}不对：{text[:40]}")
    else:
        return None if number is None else int(number)
    return 0


def _traffic_rows(data, labels):
    """({ASIN: figures}, the currency sign of the sales column)."""
    rows, problems, signs = {}, [], set()
    asin = re.compile(acq_costs.platform_packs()[AMAZON]["id_pattern"])
    shares = [plain_number(r["buy_button_pct"]) for _line, r in data
              if r["buy_button_pct"] and not r["buy_button_pct"].endswith(("%", "％"))]
    if any(shares) and max(s or 0 for s in shares) <= 1:
        raise ProductError("看不出购买按钮百分比是 1% 还是 100%。请直接上传 Amazon 下载的原文件。")
    for line, row in data:
        found, code = [], re.sub(r"\s", "", row["product_id"]).upper()
        if not asin.fullmatch(code):
            found.append(f"ASIN 的格式不对：{code[:40] or '（空）'}")
        elif code in rows:
            found.append(f"{code} 出现了两次。请下载「按子商品」的报告，不要按 SKU 分开")
        out = {f: _whole(row, f, labels, found, f != "page_views")
               for f in ("sessions", "units", "page_views")}
        share = row["buy_button_pct"]
        out["buy_button_pct"] = plain_number(share.rstrip("%％ ")) if share else None
        if share and (out["buy_button_pct"] is None or not 0 <= out["buy_button_pct"] <= 100):
            found.append(f"{labels['buy_button_pct']}不对：{share[:40]}")
        sales = row.get("sales", "")
        out["sales"] = plain_number(sales) if sales else None
        if sales and (out["sales"] is None or abs(out["sales"]) >= 10 ** 9):
            found.append(f"{labels['sales']}不是数字：{sales[:40]}")
        sign = re.match(r"-?\s*([A-Za-z]{0,3}[$€£¥￥])", sales)
        if sign:
            signs.add(sign[1].upper().replace("￥", "¥"))
        rows[code] = out
        problems += [f"第 {line} 行：{m}" for m in found]
    if len(signs) > 1:
        problems.append(f"销售额里有不同的币种：{'、'.join(sorted(signs))}")
    if problems:
        raise ProductError(problems)
    return rows, next(iter(signs), None)


def _query_rows(data, labels):
    rows, problems = {}, []
    for line, row in data:
        found, term = [], re.sub(r"\s+", " ", row["term"]).lower()[:SIZES["term"]]
        if not term or term in rows:
            found.append(f"「{term}」出现了两次" if term else "搜索查询是空的")
        rows[term] = {f: _whole(row, f, labels, found) for f in
                      PERIOD_NEEDED[SOURCE_QUERIES] if f != "term"}
        for own in ("impressions", "clicks", "orders"):
            if not found and rows[term][own] > rows[term]["all_" + own]:
                found.append(f"{labels[own]}比{labels['all_' + own]}还多")
        problems += [f"第 {line} 行：{m}" for m in found]
    if problems:
        raise ProductError(problems)
    return rows


def import_period_reports(company_id, files, date_from, date_to, product_id=""):
    """Save traffic and search query reports, given as [(name, bytes)], for one period.
    Returns what each one held."""
    period, problems, reports = read_period(date_from, date_to), [], []
    for name, raw in files:
        try:
            reports.append(read_period_report(raw, name, period, product_id))
        except ProductError as e:
            problems += [f"{name}：{m}" if len(files) > 1 else m for m in e.messages]
    if problems:
        more = len(problems) - acq_costs.MAX_ERRORS
        raise ProductError(problems[:acq_costs.MAX_ERRORS]
                           + ([f"还有 {more} 处问题没有列出。"] if more > 0 else []))
    places = [(r["kind"], r["product_id"], r["date_from"], r["date_to"]) for r in reports]
    if len(set(places)) < len(places):
        raise ProductError("同一段日期有两份一样的报告。每段日期请分开上传。")
    try:
        with session_scope() as session:
            for report in reports:
                (_store_traffic if report["kind"] == TRAFFIC else _store_queries)(
                    session, company_id, report)
    except IntegrityError as e:
        raise ProductError("另一份报告正在保存，请稍后再上传。", 409) from e
    return [{"kind": r["kind"], "label": PERIOD_LABELS[r["kind"]], "rows": len(r["rows"]),
             "product_id": r["product_id"], "date_from": r["date_from"].isoformat(),
             "date_to": r["date_to"].isoformat()} for r in reports]


def _used_before(session, T, mine, report):
    """The seller picks the dates, so the same file for other days is a slip."""
    used = session.query(T.date_from, T.date_to).filter(
        *mine, T.digest == report["digest"],
        (T.date_from != report["date_from"]) | (T.date_to != report["date_to"])).first()
    if used:
        raise ProductError(f"这份文件已经按 {used[0].isoformat()} 到 {used[1].isoformat()} 上传过。"
                           "如果那次选错了日期，请先删除它。")


def _store_traffic(session, company_id, report):
    T = AcqTraffic
    mine = (T.company_id == company_id, T.platform == AMAZON)
    _used_before(session, T, mine, report)
    same = (T.date_from == report["date_from"], T.date_to == report["date_to"])
    session.query(T).filter(*mine, *same).delete(synchronize_session=False)
    other = session.query(T.currency).filter(
        *mine, T.currency.isnot(None), T.currency != report["currency"]).first()
    if report["currency"] and other:
        raise ProductError(f"这份报告的销售额是 {report['currency']}，之前上传的是 {other[0]}。"
                           "流失诊断一次只看一个站点，请上传同一个站点的报告。")
    session.execute(T.__table__.insert(), [
        {**row, "company_id": company_id, "platform": AMAZON, "product_id": code, "sku": "",
         "date_from": report["date_from"], "date_to": report["date_to"],
         "currency": report["currency"], "digest": report["digest"]}
        for code, row in report["rows"].items()])


def _store_queries(session, company_id, report):
    T, code = AcqSearchTerm, report["product_id"]
    mine = (T.company_id == company_id, T.platform == AMAZON, T.source == SOURCE_QUERIES)
    _used_before(session, T, mine, report)
    session.query(T).filter(*mine, T.product_id == code, T.date_from == report["date_from"],
                            T.date_to == report["date_to"]).delete(synchronize_session=False)
    period = [report["date_from"].isoformat(), report["date_to"].isoformat()]
    session.execute(T.__table__.insert(), [
        {"company_id": company_id, "platform": AMAZON, "source": SOURCE_QUERIES, "term": term,
         "row_key": hashlib.sha256(json.dumps(
             [SOURCE_QUERIES, *period, code, term]).encode()).hexdigest(),
         "date_from": report["date_from"], "date_to": report["date_to"], "product_id": code,
         "digest": report["digest"], "market_json": json.dumps(
             {f: row[f] for f in ("all_impressions", "all_clicks", "all_orders")}),
         **{f: row[f] for f in COUNTS}}
        for term, row in report["rows"].items()])


def period_reports(company_id):
    """The stored reports of both kinds, newest first: [{kind, product_id, from, to, rows}]."""
    out = []
    with session_scope() as session:
        for T, kind, code in ((AcqTraffic, TRAFFIC, None),
                              (AcqSearchTerm, SOURCE_QUERIES, AcqSearchTerm.product_id)):
            keys = [T.date_from, T.date_to] + ([code] if code is not None else [])
            found = session.query(func.count(T.id), *keys).filter(
                T.company_id == company_id, T.platform == AMAZON)
            if code is not None:
                found = found.filter(T.source == SOURCE_QUERIES)
            out += [{"kind": kind, "from": start, "to": end, "rows": n,
                     "product_id": rest[0] if rest else ""}
                    for n, start, end, *rest in found.group_by(*keys)]
    return sorted(out, key=lambda r: (r["to"], r["from"], r["product_id"]), reverse=True)


def delete_period_report(company_id, kind, date_from, date_to, product_id=""):
    """Forget one stored report. Returns the rows deleted."""
    start, end = read_period(date_from, date_to)
    if kind not in PERIOD_LABELS:
        raise ProductError("请选择要删除的报告。")
    T = AcqTraffic if kind == TRAFFIC else AcqSearchTerm
    with session_scope() as session:
        rows = session.query(T).filter(T.company_id == company_id, T.platform == AMAZON,
                                       T.date_from == start, T.date_to == end)
        if kind == SOURCE_QUERIES:
            rows = rows.filter(T.source == SOURCE_QUERIES, T.product_id == as_text(product_id))
        return rows.delete(synchronize_session=False)
