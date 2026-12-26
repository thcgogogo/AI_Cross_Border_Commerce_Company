"""
acq_imports.py — AI 获客: recognise, read and keep the reports a seller downloads (design
doc: "AI 获客: design of the first six features", steps 2, 3 and 5).

Four Amazon reports, told apart by their columns, and TikTok Shop's affiliate order file
(ORDERS, at the end). Two of Amazon's are about ads:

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

An affiliate order changes after it is placed: it settles, or it is refunded. The files do
not say when they were made, so the line that is further along wins, whatever order the files
arrive in: a final status beats an open one, and more refunds beat fewer. The buyer's columns
are never read.
"""
import hashlib
import json
import re
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from itertools import zip_longest

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from . import acq_costs, operator_items
from .acq_costs import PackError, ProductError, as_text, plain_number
from .db import session_scope
from .models import ACQ_SOURCE_ADS as SOURCE_ADS
from .models import ACQ_SOURCE_PRODUCTS as SOURCE_PRODUCTS
from .models import ACQ_SOURCE_QUERIES as SOURCE_QUERIES
from .models import AcqCreatorOrder, AcqSearchTerm, AcqTraffic

AMAZON, TIKTOK = "amazon", "tiktok"
MAX_ROWS = 100_000
KIND_LABELS = {SOURCE_ADS: "搜索词报告", SOURCE_PRODUCTS: "推广的商品报告"}
LABELS = {"date": "日期", "campaign": "广告活动", "ad_group": "广告组", "term": "搜索词",
          "product_id": "ASIN", "clicks": "点击量", "spend": "花费", "orders": "订单数",
          "impressions": "展示量", "sales": "销售额", "date_from": "开始日期",
          "date_to": "结束日期", "country": "国家", "currency": "币种", "targeting": "投放",
          "match_type": "匹配类型", "sku": "SKU", "date_range": "日期范围"}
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
ORDERS, ORDERS_LABEL = "orders", "联盟订单"
ORDER_COLUMNS = {
    "order_id": "订单 ID", "product_id": "商品 ID", "sku_id": "SKU ID", "creator": "达人用户名",
    "content_type": "内容类型", "content_id": "内容 ID", "ordered_on": "下单时间",
    "delivered": "送达时间", "quantity": "数量", "refunded": "退款数量", "returned": "退货数量",
    "all_refunded": "全部退货或退款", "price": "价格", "base": "预估计佣金额",
    "final_base": "实际计佣金额", "commission_pct": "佣金比例", "commission": "实际佣金",
    "ads_commission": "实际广告佣金", "partner_commission": "实际联盟伙伴佣金",
    "partner_ads_commission": "实际联盟伙伴广告佣金", "status": "结算状态",
    "order_status": "订单状态", "currency": "币种"}
# A verdict needs one column of each group; the first one names the group when none is there.
ORDER_NEEDED = (("order_id",), ("product_id",), ("sku_id",), ("creator",), ("ordered_on",),
                ("quantity",), ("price", "base"), ("commission_pct", "commission"),
                ("status", "order_status"), ("refunded", "returned", "all_refunded", "delivered"))
PAID = ("commission", "ads_commission", "partner_commission", "partner_ads_commission")
ORDER_RULES = ("chance", "min_orders", "judge_days", "stale_days", "share_days", "lost_samples",
               "min_commission_pct", "rate_wait_days", "follow_days", "min_change_pct")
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


def orders_pack():
    """The affiliate order file's settings, its words in lower case. An order status that says
    cancelled counts as failed too."""
    name = "tiktok_orders"
    pack = acq_costs.need(acq_costs.load_yaml(name), name, (
        "columns", "statuses", "cancelled", "yes_words", "blank_words", "total_words",
        "dotted_currencies", "rules"))
    unknown = set(pack["columns"]) - set(ORDER_COLUMNS)
    if unknown:
        raise PackError(f"{name}.yaml: unknown columns {sorted(unknown)}")
    acq_costs.need(pack["columns"], name, ORDER_COLUMNS)
    acq_costs.need(pack["statuses"], name, ("settled", "failed", "pending", "unpaid"))
    acq_costs.need(pack["rules"], name, ORDER_RULES)

    def words(values):
        if not all(isinstance(w, str) for w in values):     # YAML reads a bare yes as True
            raise PackError(f"{name}.yaml: put quotes around {values}")
        return {w.lower() for w in values}

    for key in ("cancelled", "yes_words", "blank_words", "total_words"):
        pack[key] = words(pack[key])
    pack["statuses"] = {k: words(v) for k, v in pack["statuses"].items()}
    pack["statuses"]["failed"] |= pack["cancelled"]
    if sum(map(len, pack["statuses"].values())) > len(set().union(*pack["statuses"].values())):
        raise PackError(f"{name}.yaml: a status word is listed twice")
    return pack


def validate_packs():
    pack = ads_pack()
    _column_index(pack["columns"], "amazon_ads")
    _column_index(orders_pack()["columns"], "tiktok_orders")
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
    return re.sub(r"[\s_\-‐‑‒–—−.#:：\"“”‘’']", "", text).lower(), (found or [None])[0]


def _column_index(columns, file):
    index = {}
    for field, names in columns.items():
        for name in names:
            if index.setdefault(_column(name)[0], field) != field:
                raise PackError(f"{file}.yaml: '{name}' names two columns")
    return index


def recognise(lines):
    """Which report the first lines of a file belong to, or None. Its reader decides whether
    everything it needs is there."""
    kind = _period_kind(lines)[0]
    if kind or not lines:
        return kind
    names = {_column(c)[0] for c in lines[0]}
    order, creator = ({_column(n)[0] for n in orders_pack()["columns"][f]}
                      for f in ("order_id", "creator"))
    if names & order and names & creator:
        return ORDERS
    index = _column_index(ads_pack()["columns"], "amazon_ads")
    fields = {index.get(n) for n in names}
    if fields & {"campaign", "ad_group"} and fields & {"term", "product_id"}:
        return SOURCE_ADS if "term" in fields else SOURCE_PRODUCTS
    return None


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
    if not {"date", "date_range"} & fields and not {"date_from", "date_to"} <= fields:
        missing.append(LABELS["date"])
    if missing:
        raise ProductError(f"{KIND_LABELS[kind]}缺少这些列：{'、'.join(missing)}")
    return kind


def _unwrap(cell):
    """Amazon's new report writes a long number as ="123", so that Excel keeps every digit."""
    text = as_text(cell)
    return text[2:-1].strip() if text.startswith('="') and text.endswith('"') else text


def _split_ranges(data, kind):
    """Give every line of a new report the two ends of its "Date range"
    ("Aug 25, 2026 - Sep 12, 2026"). A search term needs one day, a product any days."""
    for _at, row in data:
        ends = re.split(r"\s+[-–—]\s+", row["date_range"])
        row["date_from"], row["date_to"] = ends[0], ends[-1]
        months = any(re.fullmatch(r"[A-Za-z]{3,9}\.? \d{4}", end) for end in ends)
        if months or (kind == SOURCE_ADS and ends[0] != ends[-1]):
            raise ProductError(f"这份{KIND_LABELS[kind]}没有每天的数据。请在 Amazon 广告的新版报告里"
                               "加上「Date」这一列，去掉「Date range」，再下载一次。")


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
            data.append((at, {f: _unwrap(cells[i]) if i < len(cells) else ""
                              for i, f in columns.items()}))
    if not data:
        raise ProductError("这份报告里没有数据。请换一个日期范围再下载。")

    fields = set(columns.values())
    if "date" not in fields and not {"date_from", "date_to"} <= fields:
        _split_ranges(data, kind)
    dated = ("date",) if "date" in fields else ("date_from", "date_to")
    problems = [f"第 {at} 行：日期是空的" for at, row in data if not all(row[f] for f in dated)]
    if problems:
        raise ProductError(problems)
    days, rows = read_dates(row[f] for _at, row in data for f in dated), {}
    asin, missing = re.compile(acq_costs.platform_packs()[AMAZON]["id_pattern"]), set()
    for at, row in data:
        try:
            _add_row(rows, kind, row, [days[row[f]] for f in dated], currency, currencies,
                     pack["match_types"], asin)
        except ProductError as e:
            problems += [f"第 {at} 行：{m}" for m in e.messages]
            missing.add(e.missing)
    if problems:
        raise ProductError(problems, missing=missing.pop() if len(missing) == 1 else "")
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
            raise ProductError("文件里没有币种。请在上传前选好「报告币种」。", missing="currency")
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
    """(country, last day of the row's file, last day its figures are complete to) from
    `market_json`: few distinct values. A file has no line for a day without clicks, so once
    the ads stop only the day it was saved says how far it reaches."""
    data = json.loads(market_json)
    as_of, saved = date.fromisoformat(data["as_of"]), data.get("saved_on")
    return data["country"], as_of, max(
        as_of, date.fromisoformat(saved) - timedelta(days=1)) if saved else as_of


def import_reports(company_id, files, currency="", saved_on=()):
    """Save reports given as [(name, bytes)]. `saved_on` are the days the files were saved on
    the seller's computer, in the same order, None when unknown. Returns what each one held."""
    problems, reports = [], []
    for (name, raw), saved in zip_longest(files, saved_on):
        try:
            reports.append((name, {**read_report(raw, name, currency), "saved_on": saved}))
        except ProductError as e:
            problems += [f"{name}：{m}" if len(files) > 1 else m for m in e.messages]
    if problems:
        more = len(problems) - acq_costs.MAX_ERRORS
        raise ProductError(problems[:acq_costs.MAX_ERRORS]
                           + ([f"还有 {more} 处问题没有列出。"] if more > 0 else []))
    try:
        with session_scope() as session:
            save_reports(session, company_id, [r for _name, r in reports])
    except IntegrityError as e:
        raise ProductError("另一份报告正在保存，请稍后再上传。", 409) from e
    return [{"name": name, "kind": r["kind"], "label": KIND_LABELS[r["kind"]],
             "rows": len(r["rows"]), "date_from": r["date_from"].isoformat(),
             "date_to": r["date_to"].isoformat()}
            for name, r in reports]


def save_reports(session, company_id, reports):
    """Store ad reports as `read_report` gives them, each with the day it was saved
    (`saved_on`). `kept` tells of each how many of its rows were not already there, newer."""
    for report in sorted(reports, key=lambda r: r["date_to"]):
        report["kept"] = _store(session, company_id, report)


def _store(session, company_id, report):
    T, rows, as_of = AcqSearchTerm, report["rows"], report["date_to"]
    about = {"as_of": as_of.isoformat(),
             **({"saved_on": report["saved_on"].isoformat()} if report["saved_on"] else {})}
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
                    "market_json": json.dumps({"country": row["country"], **about})})
    if new:
        session.execute(T.__table__.insert(), new)
    return len(new)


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
    and `product_id` are what the seller entered, None and "" when they were not asked yet."""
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
    if period is None:
        raise ProductError("请填写报告的开始日期和结束日期。", missing="period")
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
        raise ProductError("文件里没有写是哪个商品。请先在「商品」里选好，再上传。",
                           missing="product")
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
    if period is None:
        return None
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
    try:
        with session_scope() as session:
            save_period_reports(session, company_id, reports)
    except IntegrityError as e:
        raise ProductError("另一份报告正在保存，请稍后再上传。", 409) from e
    return [{"kind": r["kind"], "label": PERIOD_LABELS[r["kind"]], "rows": len(r["rows"]),
             "product_id": r["product_id"], "date_from": r["date_from"].isoformat(),
             "date_to": r["date_to"].isoformat()} for r in reports]


def save_period_reports(session, company_id, reports):
    """Store traffic and search query reports as `read_period_report` gives them."""
    places = [(r["kind"], r["product_id"], r["date_from"], r["date_to"]) for r in reports]
    if len(set(places)) < len(places):
        raise ProductError("同一段日期有两份一样的报告。每段日期请分开上传。")
    for report in reports:
        (_store_traffic if report["kind"] == TRAFFIC else _store_queries)(
            session, company_id, report)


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


# ---------------------------------------------------------------------------
# TikTok Shop: the affiliate orders
# ---------------------------------------------------------------------------
_DAY = re.compile(r"\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}(?=\D|$)")     # a date with a time behind it


def _order_columns(header, columns, currencies):
    """({position: field}, currency named in a header). When a file has two names of one
    field, the first one in the settings counts."""
    names = [_column(c, currencies) for c in header]
    found = {}
    for field, options in columns.items():
        for option in options:
            places = [at for at, (n, _c) in enumerate(names) if n == _column(option)[0]]
            if len(places) > 1:
                raise ProductError(f"有两列都是「{option}」，请只留一列。")
            if places:
                found[places[0]] = field
                break
    return found, next((c for at, (_n, c) in enumerate(names) if c and at in found), None)


def read_creator_orders(raw, filename, currency=""):
    """One affiliate order file as {digest, rows, unpaid}: `rows` maps (order, SKU) to the
    line, and `unpaid` counts the orders left out because the buyer has not paid. `currency`
    is what the seller says the amounts are in, used only when the file does not say it."""
    pack, currencies = orders_pack(), acq_costs.sheet_pack()["currencies"]
    lines = acq_costs.read_rows(raw, filename, MAX_ROWS)
    if len(lines) > MAX_ROWS + 1:
        raise ProductError(f"一份文件最多 {MAX_ROWS} 行，请把日期分成几段下载。")
    if not lines:
        raise ProductError("这份文件是空的。")
    columns, stated = _order_columns(lines[0], pack["columns"], currencies)
    fields = set(columns.values())
    if not {"order_id", "creator"} <= fields:
        raise ProductError("认不出这份文件。请上传 TikTok Shop 联盟中心导出的「联盟订单」。")
    missing = [ORDER_COLUMNS[group[0]] for group in ORDER_NEEDED if not fields & set(group)]
    if missing:
        raise ProductError(f"{ORDERS_LABEL}缺少这些列：{'、'.join(missing)}")
    data = []
    for at, cells in enumerate(lines[1:], start=2):
        first = next((as_text(c) for c in cells if as_text(c)), "")
        if not first or first.lower() in pack["total_words"]:
            continue
        row = {f: as_text(cells[i]) if i < len(cells) else "" for i, f in columns.items()}
        row = {f: "" if v.lower() in pack["blank_words"] else v for f, v in row.items()}
        if at == 2 and not re.search(r"\d", row["order_id"]):
            continue                    # Seller Center explains its columns in a second line
        data.append((at, row))
    if not data:
        raise ProductError("这份文件里没有订单。请换一个日期范围再下载。")
    _check_ids([row["order_id"] for _at, row in data])
    shares = [plain_number(r.get("commission_pct", "")) for _at, r in data]
    if any(n is not None and 0 < n < 1 for n in shares):
        raise ProductError("看不出佣金比例是 0.15% 还是 15%。请直接上传 TikTok 下载的原文件。")
    problems = [f"第 {at} 行：下单时间是空的" for at, r in data if not r["ordered_on"]]
    if problems:
        raise ProductError(problems)

    def day_of(text):
        found = _DAY.match(text)
        return found[0] if found else text

    days, rows, seen, unpaid = read_dates(day_of(r["ordered_on"]) for _at, r in data), {}, {}, set()
    missing = set()
    for at, row in data:
        try:
            line = _order_line(row, fields, pack, stated or as_text(currency).upper(), currencies)
        except ProductError as e:
            problems += [f"第 {at} 行：{m}" for m in e.messages]
            missing.add(e.missing)
            continue
        if line is None:
            unpaid.add(row["order_id"])
            continue
        line["ordered_on"] = days[day_of(row["ordered_on"])]
        key = (line["order_id"], line["sku"])
        if rows.setdefault(key, line) != line:
            problems.append(f"第 {at} 行：和第 {seen[key]} 行是同一个订单的同一个 SKU，但内容不一样")
            missing.add("")
        seen.setdefault(key, at)
    if problems:
        raise ProductError(problems, missing=missing.pop() if len(missing) == 1 else "")
    late = max((r["ordered_on"] for r in rows.values()), default=None)
    if late and late > operator_items.business_today() + timedelta(days=1):
        raise ProductError(f"文件里有还没到的日期：{late.isoformat()}。请检查下单时间。")
    return {"digest": hashlib.sha256(raw).hexdigest(), "rows": rows, "unpaid": len(unpaid)}


def _check_ids(orders):
    """Refuse a file Excel has saved again: it keeps 15 digits of an 18-digit ID, so
    different orders become one. A real ID ends in 000 now and then, so one alone may pass."""
    rounded = {o for o in orders if re.fullmatch(r"\d(\.\d+)?E\+?\d+", o.upper())
               or (len(o) > 17 and o.isdigit() and not o[15:].strip("0"))}
    if len(rounded) * 10 > len(set(orders)):
        raise ProductError(f"订单 ID 被 Excel 改成了近似值（{min(rounded)[:24]}）。"
                           "请直接上传 TikTok 下载的原文件，不要先用 Excel 打开保存。")


def _order_line(row, fields, pack, currency, currencies):
    """One line as it is stored, or None when the buyer has not paid yet."""
    problems, statuses = [], pack["statuses"]
    word, placed = row.get("status") or row.get("order_status", ""), row.get("order_status", "")
    if word.lower() in statuses["unpaid"] or placed.lower() in statuses["unpaid"]:
        return None
    cancelled = placed.lower() in pack["cancelled"]
    if cancelled and word.lower() not in statuses["settled"]:
        word = placed
    settled, failed = word.lower() in statuses["settled"], word.lower() in statuses["failed"]
    out = {"settlement_status": word[:32] or None,
           "creator": re.sub(r"\s", "", row["creator"]).lstrip("@").lower()[:128],
           "content_type": row.get("content_type", "")[:32] or None,
           "content_id": row.get("content_id", "")[:64] or None}
    if not out["creator"]:
        problems.append("达人用户名是空的")
    for field, column, size in (("order_id", "order_id", 64), ("sku", "sku_id", 128),
                                ("product_id", "product_id", 64)):
        out[field] = re.sub(r"\s", "", row[column]).lstrip("'")
        if not out[field] or len(out[field]) > size or re.search(r"\dE\+?\d", out[field].upper()):
            problems.append(f"{ORDER_COLUMNS[column]}不对：{out[field][:40] or '（空）'}")
    out["currency"] = row.get("currency", "").upper() or currency
    if not out["currency"]:
        raise ProductError("文件里没有币种。请在上传前选好「文件币种」。", missing="currency")
    if out["currency"] not in currencies:
        problems.append(f"不支持的币种：{out['currency'][:8]}")

    def number(field, whole=False):
        text = row.get(field, "")
        if not text:
            return None
        found = plain_number(text.rstrip("%％ ") if field == "commission_pct" else text)
        if found is not None and out["currency"] in pack["dotted_currencies"] and re.search(
                r"(?<!\d)\d{1,3}(\.\d{3})+$", text):
            problems.append(f"{ORDER_COLUMNS[field]}看不出是多少：{text[:40]}。小数点和千分位分不清")
        elif found is None or found < 0 or found >= 10 ** 11 or (
                whole and found != found.to_integral_value()) or (
                field == "commission_pct" and found > 100):
            problems.append(f"{ORDER_COLUMNS[field]}不对：{text[:40]}")
        else:
            return found
        return Decimal(0)

    units = int(number("quantity", whole=True) or 0)
    if not units and not problems:
        problems.append("数量是空的或者是 0")
    back = int(max(number("refunded", whole=True) or 0, number("returned", whole=True) or 0))
    if row.get("all_refunded", "").lower() in pack["yes_words"]:
        back = units
    delivered = row.get("delivered", "")
    if failed and (cancelled or ("delivered" in fields and not delivered)):
        back = 0                        # cancelled before it arrived: nothing was lost
    elif failed and not fields & {"refunded", "returned", "all_refunded"}:
        back = units                    # it arrived, and still earned no commission
    if back > units:
        problems.append(f"退款数量比数量还多：{back}")
    price, base, final = number("price"), number("base"), number("final_base")
    if base and units:
        price = base / units
    if settled and final and units > back:
        price = final / (units - back)          # a part of the price may have been refunded
    if price is None:
        problems.append("价格是空的")
    paid = [number(f) for f in PAID] if settled or failed else []     # 0 until it settles
    paid = [p for p in paid if p is not None]
    rate = number("commission_pct")
    if not any(paid) and rate and units > back:
        paid = []                       # a rate but nothing paid yet: go by the rate
    if settled and units > back and not paid and rate is None:
        problems.append("佣金是空的")
    if problems:
        raise ProductError(problems)
    return {**out, "quantity": units, "refunded_quantity": back,
            "price": price.quantize(acq_costs.CENT, ROUND_HALF_UP),
            "commission_pct": rate and rate.quantize(Decimal("0.001"), ROUND_HALF_UP),
            "commission_amount": sum(paid).quantize(acq_costs.CENT, ROUND_HALF_UP)
            if paid else None}


def _progress(line, statuses):
    """How far along a line is: a later file can only move an order on."""
    word = (line["settlement_status"] or "").lower()
    return (word in statuses["settled"] or word in statuses["failed"],
            line["refunded_quantity"], line["commission_amount"] is not None)


def import_creator_orders(company_id, files, currency=""):
    """Save affiliate order files given as [(name, bytes)]. Returns what they held."""
    problems, found = [], []
    for name, raw in files:
        try:
            found.append(read_creator_orders(raw, name, currency))
        except ProductError as e:
            problems += [f"{name}：{m}" if len(files) > 1 else m for m in e.messages]
    if problems:
        more = len(problems) - acq_costs.MAX_ERRORS
        raise ProductError(problems[:acq_costs.MAX_ERRORS]
                           + ([f"还有 {more} 处问题没有列出。"] if more > 0 else []))
    try:
        with session_scope() as session:
            out = save_creator_orders(session, company_id, found)
    except IntegrityError as e:
        raise ProductError("另一份文件正在保存，请稍后再上传。", 409) from e
    return {k: v for k, v in out.items() if k != "kept"}


def save_creator_orders(session, company_id, files):
    """Store affiliate orders as `read_creator_orders` gives them, one entry per file. Returns
    what they held together; `kept` counts the lines that were not already there, further
    along."""
    statuses, rows = orders_pack()["statuses"], {}
    for found in files:
        for key, row in found["rows"].items():
            if key not in rows or _progress(row, statuses) >= _progress(rows[key], statuses):
                rows[key] = {**row, "digest": found["digest"]}
    if not rows:
        raise ProductError("文件里的订单都还没有付款，等付款后再上传。")
    kept, days = _store_orders(session, company_id, rows, statuses), [
        r["ordered_on"] for r in rows.values()]
    return {"orders": len({order for order, _sku in rows}), "kept": kept,
            "unpaid": sum(f["unpaid"] for f in files),
            "creators": len({r["creator"] for r in rows.values()}),
            "date_from": min(days).isoformat(), "date_to": max(days).isoformat()}


def _store_orders(session, company_id, rows, statuses):
    T, orders, replaced, newer = AcqCreatorOrder, sorted({o for o, _s in rows}), [], set()
    for at in range(0, len(orders), _CHUNK):
        for have in session.query(
                T.id, T.order_id, T.sku, T.settlement_status, T.refunded_quantity,
                T.commission_amount).filter(
                T.company_id == company_id, T.platform == TIKTOK,
                T.order_id.in_(orders[at:at + _CHUNK])):
            key, have = (have.order_id, have.sku), have._mapping
            if key not in rows:
                continue
            if _progress(have, statuses) > _progress(rows[key], statuses):
                newer.add(key)
            else:
                replaced.append(have["id"])
    for at in range(0, len(replaced), _CHUNK):
        session.query(T).filter(T.id.in_(replaced[at:at + _CHUNK])).delete(
            synchronize_session=False)
    new = [{**row, "company_id": company_id, "platform": TIKTOK}
           for key, row in rows.items() if key not in newer]
    if new:
        session.execute(T.__table__.insert(), new)
    return len(new)


def clear_creator_orders(company_id):
    """Forget every affiliate order of this company. Samples and answers stay."""
    with session_scope() as session:
        return session.query(AcqCreatorOrder).filter_by(
            company_id=company_id, platform=TIKTOK).delete(synchronize_session=False)
