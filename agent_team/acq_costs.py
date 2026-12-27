"""
acq_costs.py — AI 获客: 产品成本表 and the 获客上限 (design doc: "AI 获客: design of the
first six features", step 1).

One number sits under every 获客 feature: the most a seller can spend to win one order and
still keep the profit they chose. Python computes it here; no model is called.

    kept    = price x (1 - refund rate) - every other cost
    limit   = kept - profit to keep            (per order; also as a % of the price)

A refunded order is counted as a full loss of its costs, because the goods often cannot be
resold. A product with a cost missing gets no limit: the page says what is missing instead
of guessing. Ceilings are rounded down and return targets up, so a rounded figure is never
less careful than the exact one.

佣金 + 广告上限 (TikTok Shop) splits that same limit. GMV Max counts every order of an
advertised product, creator and organic orders included, while commission is paid on creator
orders only, so over all orders:

    ad cost %        = limit % - creator share of sales x commission %
    return target    = 1 / ad cost %

The sheet is filled in by hand or from an .xlsx / .csv file. A file is all or nothing: one
unreadable row stops it, with the row and the reason, and nothing is saved. Platform and
column names live in acquisition_packs/*.yaml.
"""
import csv
import io
import os
import re
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal

import yaml
from sqlalchemy.exc import IntegrityError

from .db import session_scope
from .models import AcqProduct

PACKS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "acquisition_packs")
PLATFORMS = ("amazon", "tiktok")
TIKTOK = "tiktok"

LABELS = {
    "platform": "平台", "product_id": "商品 ID", "sku": "SKU", "name": "商品名称",
    "currency": "币种", "price": "售价", "product_cost": "商品成本",
    "shipping_cost": "运费和履约", "fee_pct": "平台费率", "keep_profit": "每单想留的利润",
    "refund_pct": "退款率", "stock": "库存", "commission_pct": "达人佣金",
    "creator_share_pct": "达人订单占比",
}
MONEY_FIELDS = ("price", "product_cost", "shipping_cost", "keep_profit")
PCT_FIELDS = ("fee_pct", "refund_pct")
NUMBER_FIELDS = MONEY_FIELDS + PCT_FIELDS + ("stock",)
# Without every one of these there is no limit. The refund rate is optional.
NEEDED = ("price", "product_cost", "shipping_cost", "fee_pct", "keep_profit")
COST_FIELDS = ("product_cost", "shipping_cost", "fee_pct")     # what goes out of date
TIKTOK_FIELDS = ("commission_pct", "creator_share_pct")
COLUMNS = ("platform", "product_id", "sku", "name", "currency") + NUMBER_FIELDS

STATE_OK = "ok"
STATE_MISSING = "missing"      # a cost is not filled in
STATE_LOSS = "loss"            # loses money before any ad or commission
STATE_NO_ROOM = "no_room"      # earns something, but less than the profit to keep
STATE_NO_ADS = "no_ads"        # commission alone uses up the limit

MAX_ROWS = 5000
MAX_ERRORS = 20
_MAX_MONEY = Decimal("1000000000")
_HUNDRED = Decimal(100)
CENT = Decimal("0.01")
_EXCEL_DIGITS = 15             # Excel keeps 15 digits of a number and zeroes the rest


class PackError(Exception):
    """An acquisition pack is missing or malformed. Raised at boot."""


class ProductError(ValueError):
    """Something the seller can fix. `messages` are shown to them as they are. `missing` says
    what the file itself does not say and the seller can: currency, period or product."""

    def __init__(self, messages, status=400, missing=""):
        self.messages = [messages] if isinstance(messages, str) else list(messages)
        self.status, self.missing = status, missing
        super().__init__("\n".join(self.messages))


# ---------------------------------------------------------------------------
# Settings files
# ---------------------------------------------------------------------------
# The safe reader in C where PyYAML has it (its wheels do): the same result in a seventh of the
# time, and these files are read on every request.
_READER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def load_yaml(name):
    path = os.path.join(PACKS_DIR, name + ".yaml")
    try:
        with open(path, encoding="utf-8") as fh:
            data = yaml.load(fh, Loader=_READER)
    except (OSError, yaml.YAMLError) as e:
        raise PackError(f"{path}: {e}") from e
    if not isinstance(data, dict):
        raise PackError(f"{path}: not a mapping")
    return data


def need(data, name, keys):
    for key in keys:
        if not data.get(key):
            raise PackError(f"{name}.yaml: missing '{key}'")
    return data


def platform_packs():
    """{key: pack} in display order. Read fresh on every call, like the other packs."""
    packs = {key: need(load_yaml(key), key, ("label", "order", "names", "id_label",
                                             "id_pattern", "id_hint"))
             for key in PLATFORMS}
    return dict(sorted(packs.items(), key=lambda kv: kv[1]["order"]))


def sheet_pack():
    pack = need(load_yaml("cost_sheet"), "cost_sheet",
                ("stale_days", "currencies", "columns", "signs", "whole_currencies"))
    unknown = set(pack["columns"]) - set(LABELS)
    if unknown:
        raise PackError(f"cost_sheet.yaml: unknown columns {sorted(unknown)}")
    need(pack["columns"], "cost_sheet", COLUMNS)
    return pack


def validate_all_packs():
    """Called at boot, so a broken file stops the start instead of a seller's page."""
    for key, pack in platform_packs().items():
        try:
            re.compile(pack["id_pattern"])
        except re.error as e:
            raise PackError(f"{key}.yaml: id_pattern: {e}") from e
    _header_index(sheet_pack())


# ---------------------------------------------------------------------------
# Reading what the seller typed
# ---------------------------------------------------------------------------
def as_text(value):
    return "" if value is None else str(value).strip()


def plain_number(text):
    """"$1,234.50" as a Decimal. None when it is not a number, or can be read two ways:
    "6,50" is 6.50 to some and 650 to others."""
    cleaned = re.sub(r"^[A-Za-z]{1,3}(?=[$€£¥￥])|[\s$€£¥￥]", "", text).replace("，", ",")
    if re.fullmatch(r"-?\d{1,3}(,\d{3})+(\.\d+)?", cleaned):
        cleaned = cleaned.replace(",", "")
    return Decimal(cleaned) if re.fullmatch(r"-?(\d+(\.\d*)?|\.\d+)", cleaned) else None


def _number(field, value, problems, label=None):
    """A cell or form value as a Decimal, or None when it is blank. Anything unreadable or
    out of range is added to `problems`: it is never read as 0."""
    text, label = as_text(value), label or LABELS[field]
    if text == "":
        return None
    pct = field in PCT_FIELDS + TIKTOK_FIELDS
    number = None if isinstance(value, bool) else plain_number(
        text.rstrip("%％ ") if pct else text)
    if number is None:
        problems.append(f"{label}不是数字：{text[:40]}")
        return None
    if number < 0:
        problems.append(f"{label}不能是负数")
    elif pct and number > _HUNDRED:
        problems.append(f"{label}不能超过 100%")
    elif field == "fee_pct" and 0 < number < 1:
        problems.append(f"平台费率写的是 {text[:12].rstrip('%％')}%，如果想写 15%，请填 15")
    elif number >= _MAX_MONEY:
        problems.append(f"{label}太大了，请检查")
    elif field == "stock" and number != number.to_integral_value():
        problems.append("库存要填整数")
    else:
        if field == "stock":
            return int(number)
        number = number.quantize(Decimal("0.001") if pct else CENT, ROUND_HALF_UP)
        if field != "price" or number > 0:
            return number
        problems.append(f"{label}要大于 0")
    return None


def _platform_key(value, packs):
    name = re.sub(r"\s", "", as_text(value)).lower()
    for key, pack in packs.items():
        if name in {key, *(re.sub(r"\s", "", str(n)).lower() for n in
                           [pack["label"], *pack["names"]])}:
            return key
    return None


def _id_text(value):
    """An ID without spaces, or the apostrophe some exports use to keep it as text."""
    return re.sub(r"\s", "", as_text(value)).lstrip("'").upper()


def _product_id(value, pack, problems, from_file):
    text = _id_text(value)
    if not text:
        label = pack["id_label"]
        problems.append(f"请填写{' ' if label.isascii() else ''}{label}")
    elif re.fullmatch(r"\d(\.\d+)?E\+?\d+", text) or (
            from_file and text.isdigit() and len(text) > _EXCEL_DIGITS + 2
            and not text[_EXCEL_DIGITS:].strip("0")):
        # Excel already lost the last digits; saving this would point at another product.
        problems.append(f"{pack['id_label']} 被 Excel 改成了近似值（{text[:24]}）。"
                        "请把这一列设为「文本」，再重新粘贴原来的 ID")
    elif not re.fullmatch(pack["id_pattern"], text):
        problems.append(f"{pack['id_label']} 的格式不对：{text[:40]}。{pack['id_hint']}")
    else:
        return text
    return None


def clean(data, packs, sheet, *, from_file=False, saved=None):
    """The seller's input as column values. In a file a blank cell keeps the value of the
    `saved` product; in the form it clears it. Raises ProductError listing everything that
    is wrong."""
    problems = []
    platform = _platform_key(data.get("platform"), packs)
    if platform is None:
        raise ProductError("平台只能是 " + " 或 ".join(p["label"] for p in packs.values()))
    out = {"platform": platform,
           "product_id": _product_id(data.get("product_id"), packs[platform], problems,
                                     from_file),
           "sku": as_text(data.get("sku")), "name": as_text(data.get("name")),
           "currency": as_text(data.get("currency")).upper()}
    for field, size in (("sku", 128), ("name", 255)):
        if len(out[field]) > size:
            problems.append(f"{LABELS[field]}太长了，最多 {size} 个字符")
    for field in NUMBER_FIELDS:
        out[field] = _number(field, data.get(field), problems)
    if saved:
        for field in ("name", "currency") + NUMBER_FIELDS:
            if as_text(data.get(field)) == "":
                out[field] = saved[field]
    if not out["currency"]:
        problems.append("请填写币种")
    elif out["currency"] not in sheet["currencies"]:
        problems.append(f"不支持的币种：{out['currency'][:8]}")
    if problems:
        raise ProductError(problems)
    return out


# ---------------------------------------------------------------------------
# The limit
# ---------------------------------------------------------------------------
def other_costs(product, price):
    """What one item sold at this price costs besides ads and commission."""
    return (Decimal(product["product_cost"]) + Decimal(product["shipping_cost"])
            + price * Decimal(product["fee_pct"]) / _HUNDRED)


def _exact(product):
    """(state, figures) with exact Decimals. `product` maps field -> Decimal or None."""
    missing = [f for f in NEEDED if product.get(f) is None]
    if missing:
        return STATE_MISSING, {"missing": missing}
    price = Decimal(product["price"])
    other = other_costs(product, price)
    kept = price * (1 - Decimal(product.get("refund_pct") or 0) / _HUNDRED) - other
    spend = kept - Decimal(product["keep_profit"])
    state = STATE_LOSS if kept <= 0 else STATE_NO_ROOM if spend < CENT else STATE_OK
    return state, {"price": price, "other": other, "kept": kept, "spend": spend,
                   "limit": spend / price, "break_even": kept / price}


def per_order(product):
    """What the ad verdicts are judged by, exact and per order: (state, earned before ads,
    the most to spend on winning it)."""
    state, x = _exact(product)
    return state, x.get("kept"), x.get("spend")


def even_price(product, step=CENT):
    """The lowest price, a multiple of `step`, at which an order without ads or commission loses
    nothing, with the costs, the fee and the refund rate of now. None when a cost is missing, or
    when fee and refunds take the whole price."""
    if any(product.get(f) is None for f in NEEDED if f not in ("price", "keep_profit")):
        return None
    left = 1 - (Decimal(product.get("refund_pct") or 0) + Decimal(product["fee_pct"])) / _HUNDRED
    if left <= 0:
        return None
    step = Decimal(step)
    return (other_costs(product, Decimal(0)) / left / step).to_integral_value(ROUND_CEILING) * step


def _down(value, step="0.1"):
    return float(value.quantize(Decimal(step), ROUND_FLOOR))


def _up(value, step="0.01"):
    return float(value.quantize(Decimal(step), ROUND_CEILING))


def _money(value):
    return float(value.quantize(CENT, ROUND_HALF_UP))


def money_text(value, currency, sheet):
    """An amount inside a sentence, written as the page writes amounts."""
    step = Decimal(1) if currency in sheet["whole_currencies"] else CENT
    sign = sheet["signs"].get(currency, currency + " ")
    return f"{'-' if value < 0 else ''}{sign}{abs(value).quantize(step, ROUND_HALF_UP):,}"


def limit(product):
    """The 获客上限 of one product, ready for a page."""
    state, x = _exact(product)
    if state == STATE_MISSING:
        return {"state": state, "missing": [LABELS[f] for f in x["missing"]]}
    out = {"state": state, "other_costs": _money(x["other"]), "kept": _money(x["kept"])}
    if state != STATE_LOSS:
        out["break_even_pct"] = _down(x["break_even"] * _HUNDRED)
    if state == STATE_OK:
        out.update(spend=_down(x["spend"], "0.01"), limit_pct=_down(x["limit"] * _HUNDRED))
    return out


def ad_share(product, commission_pct, creator_share_pct):
    """What is left for ads, as an exact fraction of all the product's sales, once creators
    are paid. None when the product has no limit."""
    state, x = _exact(product)
    if state != STATE_OK:
        return None
    return x["limit"] - Decimal(creator_share_pct) * Decimal(commission_pct) / _HUNDRED ** 2


def tiktok(product):
    """佣金 + 广告上限 of one product, from its saved commission and creator share."""
    state, x = _exact(product)
    if state != STATE_OK:
        return {"state": state}
    out = {"state": STATE_OK, "max_commission_pct": _down(x["limit"] * _HUNDRED),
           "combined_target": _up(1 / x["limit"])}
    commission, share = (product.get(f) for f in TIKTOK_FIELDS)
    if commission is None or share is None:
        return out
    left = ad_share(product, commission, share)
    creators = x["price"] * (x["limit"] - left)       # commission per order, over all orders
    out.update(
        commission_over=Decimal(commission) > x["limit"] * _HUNDRED,
        # Setting the ad target from the limit alone pays the commission out of the profit.
        kept_if_ignored=_money(x["kept"] - x["spend"] - creators))
    if left < Decimal("0.001"):         # under 0.1% of sales buys no ads worth running
        out["state"] = STATE_NO_ADS
    else:
        out.update(ad_pct=_down(left * _HUNDRED), target=_up(1 / left))
    return out


# ---------------------------------------------------------------------------
# The sheet
# ---------------------------------------------------------------------------
def _row(p):
    return {"id": p.id, "costs_at": p.costs_at,
            **{f: getattr(p, f) for f in COLUMNS + TIKTOK_FIELDS}}


def _public(row, stale_days, now=None):
    out = {k: (float(v) if isinstance(v, Decimal) else v) for k, v in row.items()}
    age = ((now or datetime.utcnow()) - row["costs_at"]).days
    out.update(costs_at=row["costs_at"].isoformat(), costs_age_days=max(age, 0),
               costs_stale=age > stale_days, limit=limit(row))
    if row["platform"] == TIKTOK:
        out["tiktok"] = tiktok(row)
    return out


def _find(session, company_id, product_pk):
    return (session.query(AcqProduct)
            .filter_by(company_id=company_id, id=product_pk).one_or_none())


def list_products(company_id):
    stale = sheet_pack()["stale_days"]
    with session_scope() as session:
        rows = [_row(p) for p in session.query(AcqProduct).filter_by(company_id=company_id)
                .order_by(AcqProduct.name, AcqProduct.id)]
    return [_public(r, stale) for r in rows]


def listed_ids(session, company_id, platform):
    """The product IDs of one platform that are in the sheet."""
    return {p for (p,) in session.query(AcqProduct.product_id).filter_by(
        company_id=company_id, platform=platform)}


def cost_rows(company_id, platform):
    """One platform's products with their exact figures per order, for the ad verdicts."""
    stale, now = sheet_pack()["stale_days"], datetime.utcnow()
    with session_scope() as session:
        rows = [_row(p) for p in session.query(AcqProduct)
                .filter_by(company_id=company_id, platform=platform).order_by(AcqProduct.id)]
    for row in rows:
        age = max((now - row["costs_at"]).days, 0)
        row.update(order=per_order(row), costs_age_days=age, costs_stale=age > stale)
    return rows


def payload(company_id):
    """The cost sheet and every computed limit."""
    sheet = sheet_pack()
    return {
        "platforms": [{"key": k, "label": p["label"], "id_label": p["id_label"],
                       "id_hint": p["id_hint"]} for k, p in platform_packs().items()],
        "currencies": sheet["currencies"], "stale_days": sheet["stale_days"],
        "products": list_products(company_id),
    }


def save_product(company_id, data, product_pk=None, costs_at=None):
    """Add a product, or change one of this company's. Saving also confirms the costs are
    current, unless `costs_at` says when they were. Returns the product, or None when it is
    not this company's."""
    sheet, now = sheet_pack(), datetime.utcnow()
    values = clean(data, platform_packs(), sheet)
    try:
        with session_scope() as session:
            if product_pk is None:
                p = AcqProduct(company_id=company_id, created_at=now)
                session.add(p)
            else:
                p = _find(session, company_id, product_pk)
                if p is None:
                    return None
            for field, value in values.items():
                setattr(p, field, value)
            p.costs_at, p.updated_at = costs_at or now, now
            session.flush()
            row = _row(p)
    except IntegrityError as e:
        raise ProductError("这个商品已经在成本表里了，请直接编辑它。", 409) from e
    return _public(row, sheet["stale_days"])


def delete_product(company_id, product_pk):
    with session_scope() as session:
        p = _find(session, company_id, product_pk)
        if p is None:
            return False
        session.delete(p)
    return True


def save_tiktok(company_id, product_pk, data):
    """Remember a TikTok product's commission and creator share, and return it with the new
    figures. Does not touch the costs' date. None when it is not this company's."""
    problems = []
    values = {f: _number(f, data.get(f), problems) for f in TIKTOK_FIELDS}
    problems += [f"请填写{LABELS[f]}" for f in TIKTOK_FIELDS if as_text(data.get(f)) == ""]
    if problems:
        raise ProductError(problems)
    with session_scope() as session:
        p = _find(session, company_id, product_pk)
        if p is None or p.platform != TIKTOK:
            return None
        for field, value in values.items():
            setattr(p, field, value)
        p.updated_at = datetime.utcnow()
        session.flush()
        row = _row(p)
    return _public(row, sheet_pack()["stale_days"])


# ---------------------------------------------------------------------------
# From a file
# ---------------------------------------------------------------------------
def _header(value):
    text = re.sub(r"[（(\[【].*?[）)\]】]", "", as_text(value))
    return re.sub(r"[\s_\-]", "", text).lower()


def _header_index(sheet):
    index = {}
    for field, names in sheet["columns"].items():
        for name in names:
            if index.setdefault(_header(name), field) != field:
                raise PackError(f"cost_sheet.yaml: '{name}' names two columns")
    return index


def _cell(cell):
    """An .xlsx cell as the seller sees it: a cell formatted as a percentage holds 0.15 but
    reads 15%, and a long number keeps only the digits Excel kept."""
    value = cell.value
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return as_text(value)
    number = Decimal(repr(value))
    if "%" in (cell.number_format or ""):
        return f"{(number * _HUNDRED).normalize():f}%"
    return f"{number:f}".removesuffix(".0")


def read_rows(raw, filename, max_rows=MAX_ROWS):
    """The file as lists of text cells, one list per line; one line more than `max_rows`
    when it is longer than that."""
    ext = os.path.splitext(filename or "")[1].lower()
    if ext == ".xlsx":
        from openpyxl import load_workbook
        try:
            book = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
            rows = []
            for line in book.worksheets[0].iter_rows():
                rows.append([_cell(c) for c in line])
                if len(rows) > max_rows + 1:
                    break
            return rows
        except Exception as e:  # noqa: BLE001 — any damaged workbook reads the same to a seller
            raise ProductError("这个 Excel 文件打不开，请另存为 .xlsx 后再试。") from e
    if ext == ".csv":
        for encoding in ("utf-8-sig", "gb18030"):     # Excel in Chinese saves CSV as GBK
            try:
                return list(csv.reader(io.StringIO(raw.decode(encoding), newline="")))
            except UnicodeDecodeError:
                continue
            except csv.Error as e:
                raise ProductError("这个 CSV 文件读不出来，请另存为 .xlsx 后再试。") from e
        raise ProductError("这个 CSV 文件的编码无法识别，请另存为 .xlsx 后再试。")
    raise ProductError("请上传 .xlsx 或 .csv 文件。")


def recognise(lines):
    """Whether these first lines of a file are a cost sheet: a product ID with its platform, or
    with two more of our columns."""
    index = _header_index(sheet_pack())
    fields = {index.get(_header(c)) for c in lines[0]} - {None} if lines else set()
    return "product_id" in fields and ("platform" in fields or len(fields) > 2)


def import_products(company_id, raw, filename):
    """Add or update products from a file. Returns {added, updated, ignored_columns}."""
    with session_scope() as session:
        out = save_products(session, company_id, raw, filename)
    return {k: out[k] for k in ("added", "updated", "ignored_columns")}


def _plain(value):
    return "空" if value in (None, "") else f"{value:f}" if isinstance(value, Decimal) else str(value)


def save_products(session, company_id, raw, filename):
    """Add or update products from a file, matched by platform, product ID and SKU. Blank
    cells keep what is saved. Returns {added, updated, ignored_columns, changes}: `changes`
    says of every saved value that is not the same any more what it was and is."""
    rows = read_rows(raw, filename)
    if not rows or not any(as_text(c) for c in rows[0]):
        raise ProductError("第一行要写列名。可以先下载模板。")
    if len(rows) > MAX_ROWS + 1:
        raise ProductError(f"一次最多导入 {MAX_ROWS} 个商品，请分成几个文件。")

    sheet, packs, now = sheet_pack(), platform_packs(), datetime.utcnow()
    index = _header_index(sheet)
    columns, ignored, problems = {}, [], []
    for at, name in enumerate(rows[0]):
        field = index.get(_header(name))
        if field is None:
            if as_text(name):
                ignored.append(as_text(name)[:40])
        elif field in columns.values():
            problems.append(f"有两列都是「{LABELS[field]}」，请只留一列。")
        else:
            columns[at] = field
    problems += [f"缺少「{LABELS[f]}」列。" for f in ("platform", "product_id")
                 if f not in columns.values()]
    if problems:
        raise ProductError(problems)

    saved = {(p.platform, p.product_id, p.sku): p for p in
             session.query(AcqProduct).filter_by(company_id=company_id)}
    seen, added, updated, changes = {}, 0, 0, []
    for line, cells in enumerate(rows[1:], start=2):
        data = {f: cells[at] for at, f in columns.items() if at < len(cells)}
        if not any(as_text(v) for v in data.values()):
            continue
        key = (_platform_key(data.get("platform"), packs),
               _id_text(data.get("product_id")), as_text(data.get("sku")))
        p = saved.get(key)
        try:
            values = clean(data, packs, sheet, from_file=True, saved=_row(p) if p else None)
        except ProductError as e:
            problems += [f"第 {line} 行：{m}" for m in e.messages]
            continue
        if key in seen:
            problems.append(f"第 {line} 行：和第 {seen[key]} 行是同一个商品。")
            continue
        seen[key] = line
        if p is None:
            p = AcqProduct(company_id=company_id, created_at=now)
            session.add(p)
            added += 1
        else:
            updated += 1
            name = p.name or p.product_id
            changes += [f"{name}：{LABELS[f]} {_plain(getattr(p, f))} → {_plain(v)}"
                        for f, v in values.items() if f in LABELS and getattr(p, f) != v]
        for field, value in values.items():
            setattr(p, field, value)
        p.updated_at = now
        if p.costs_at is None or any(as_text(data.get(f)) for f in COST_FIELDS):
            p.costs_at = now             # a file of stock alone confirms no cost
    if problems:              # raising rolls the whole file back
        more = len(problems) - MAX_ERRORS
        raise ProductError(problems[:MAX_ERRORS]
                           + ([f"还有 {more} 处问题没有列出。"] if more > 0 else []))
    if not seen:
        raise ProductError("文件里没有商品。请从第二行开始，每行填一个商品。")
    return {"added": added, "updated": updated, "ignored_columns": ignored, "changes": changes}


def template_xlsx():
    """An empty sheet to fill in. The ID and SKU columns are text, so Excel keeps every
    digit of a TikTok product ID."""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter
    book = Workbook()
    page = book.active
    page.title = "产品成本表"
    names = sheet_pack()["columns"]
    for at, field in enumerate(COLUMNS, start=1):
        page.cell(row=1, column=at, value=names[field][0]).font = Font(bold=True)
        page.column_dimensions[get_column_letter(at)].width = 24 if field in (
            "product_id", "sku", "name") else 16
        if field in ("product_id", "sku"):
            for row in range(2, 502):
                page.cell(row=row, column=at).number_format = "@"
    page.freeze_panes = "A2"
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()
