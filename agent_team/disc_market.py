"""
disc_market.py — 发现新品: read and keep what Amazon counts for one niche (step 5 of the feature).

The seller opens the niche that is most like the idea in Product Opportunity Explorer, uploads
its two files (Products and Search Terms) and types in the two launch numbers that Amazon shows
only on screen. Nothing is fetched from Amazon.

Reading is strict and an upload is all or nothing. One idea has one niche: files of another
niche replace everything, so they must come together, and the two numbers have to be typed in
again. An older file of the same niche never replaces a newer one. The lines are kept in
`disc_market_rows`, the niche and the numbers in `disc_candidates.market_json`:

    {niche, launched, succeeded, on}

disc_market_engine works out the answer again on every request. Rules, column names and sources
are in acquisition_packs/amazon_niche.yaml; the column names are provisional.
"""
import hashlib
import re
from datetime import date, datetime, timedelta

from . import acq_costs, operator_items
from . import disc_market_engine as engine
from .acq_costs import PackError, ProductError, as_text, plain_number
from .acq_imports import _column, _column_index, read_dates
from .models import DiscMarketRow

PACK = "amazon_niche"
PRODUCT, TERM = "product", "term"
FILES = {PRODUCT: "Products", TERM: "Search Terms"}
LABELS = {"launched": "上架的新品数", "succeeded": "成功的新品数"}
RULES = ("file_days", "floor_pct", "chance", "top", "new_days", "min_new", "batch_days",
         "long_batch_days", "stale_days")
FIELDS = {PRODUCT: ("name", "product_id", "brand", "launched_on", "clicks", "click_share_pct",
                    "price"), TERM: ("name", "searches", "conversion_pct")}
MAX_ROWS = 5_000
_MAX_COUNT = 2_000_000_000


def pack():
    out = acq_costs.need(acq_costs.load_yaml(PACK), PACK, (
        "link", "niche_line", "updated_line", "columns", "rules"))
    acq_costs.need(out["rules"], PACK, RULES)
    for kind, fields in FIELDS.items():
        acq_costs.need(acq_costs.need(out["columns"], PACK, (kind,))[kind], PACK, fields)
    return out


def validate_pack():
    """Called at boot, so a broken file stops the start instead of a seller's page."""
    rules = pack()
    if not str(rules["link"]).startswith("https://sellercentral.amazon.com/"):
        raise PackError(f"{PACK}.yaml: the link must open Seller Central")
    if not 0 < rules["rules"]["floor_pct"] < 100:
        raise PackError(f"{PACK}.yaml: floor_pct is a percentage")
    for kind in FILES:
        _column_index(rules["columns"][kind], PACK)


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------
def _header(lines, rules, currencies):
    """(position, kind, {column: field}, currency) of the line that names the columns."""
    best = (0, None, {}, None)
    for at, cells in enumerate(lines[:10]):
        for kind in FILES:
            index, found, currency = _column_index(rules["columns"][kind], PACK), {}, None
            for i, cell in enumerate(cells):
                name, stated = _column(cell, currencies)
                if name in index:
                    found[i] = index[name]
                    currency = stated if index[name] == "price" else currency
            if len(found) > len(best[2]):
                best = (at, kind, found, currency)
    at, kind, found, currency = best
    if len(found) < 2:
        raise ProductError("认不出这份文件。请先把 Seller Central 的语言换成 English，再到 Product "
                           "Opportunity Explorer 的 Products 和 Search Terms 两页下载。")
    names = rules["columns"][kind]
    missing = [names[f][0] for f in FIELDS[kind] if f not in found.values()]
    if missing:
        raise ProductError(f"{FILES[kind]} 文件缺少这些列：{'、'.join(missing)}")
    if len(set(found.values())) < len(found):
        raise ProductError(f"{FILES[kind]} 文件里有重复的列，请重新下载，不要改动内容。")
    return at, kind, found, currency


def recognise(lines):
    """Whether these first lines of a file are one of the two niche files."""
    try:
        return bool(_header(lines, pack(), acq_costs.sheet_pack()["currencies"])[1])
    except ProductError:
        return False


def _above(lines, start, what):
    """What a line above the header says after `start`."""
    for cells in lines:
        text = ",".join(str(c or "") for c in cells).strip(" ,")   # its commas split the cells
        if text.lower().startswith(start.lower()) and text[len(start):].strip():
            return re.sub(r"\s+", " ", text[len(start):]).strip()
    raise ProductError(f"文件开头没有写{what}。请直接上传 Amazon 给的文件，不要改动内容。")


def _updated(text, today):
    """The day Amazon counted. "10.1.2026" is 10 January; with slashes the month comes first,
    as on Amazon's English page, unless that day does not exist or has not come yet."""
    parts = re.fullmatch(r"(\d{1,2})([./])(\d{1,2})[./](\d{4})", text)
    if not parts:
        day = read_dates([text])[text]
    else:
        a, b, year = int(parts[1]), int(parts[3]), int(parts[4])
        found = []
        for month, dom in ([(b, a)] if parts[2] == "." else [(a, b), (b, a)]):
            try:
                found.append(date(year, month, dom))
            except ValueError:
                continue
        if not found:
            raise ProductError(f"日期看不懂：{text}")
        day = next((d for d in found if d <= today + timedelta(days=1)), found[0])
    if day > today + timedelta(days=1):
        raise ProductError(f"文件的日期还没到：{day.isoformat()}。请重新下载，不要改动内容。")
    return day


def _count(text, label):
    if not text:
        return None
    number = plain_number(text)
    if number is None or number < 0 or number != number.to_integral_value() or number > _MAX_COUNT:
        raise ProductError(f"{label}看不懂：{text[:20]}")
    return int(number)


def _percent(text, label):
    """A share as a percentage. Amazon writes 4.12% as 0.0412."""
    if not text:
        return None
    number = plain_number(text.rstrip("%％ "))
    if number is not None and text[-1] not in "%％":
        number *= 100
    if number is None or not 0 <= number <= 100:
        raise ProductError(f"{label}看不懂：{text[:20]}")
    return round(number, 3)


def _product(row, names, asin):
    row["product_id"] = row["product_id"].upper()
    if not asin.fullmatch(row["product_id"]):
        raise ProductError(f"ASIN 不对：{row['product_id'][:20] or '（空）'}")
    price = plain_number(row["price"]) if row["price"] else None
    if row["price"] and (price is None or not 0 <= price < 10 ** 9):
        raise ProductError(f"{names['price'][0]}看不懂：{row['price'][:20]}")
    out = {"row_key": row["product_id"], "name": row["name"][:512] or row["product_id"],
           "product_id": row["product_id"], "brand": row["brand"][:255] or None,
           "launched_on": row["launched_on"] or None, "price": round(price, 2) if price else None,
           "clicks": _count(row["clicks"], names["clicks"][0]),
           "click_share_pct": _percent(row["click_share_pct"], names["click_share_pct"][0])}
    if out["click_share_pct"] is None:
        raise ProductError(f"{names['click_share_pct'][0]}是空的")
    return out


def _term(row, names):
    word = re.sub(r"\s+", " ", row["name"]).lower()
    if not word:
        raise ProductError(f"{names['name'][0]}是空的")
    return {"row_key": hashlib.sha256(word.encode()).hexdigest(), "name": word[:512],
            "searches": _count(row["searches"], names["searches"][0]),
            "conversion_pct": _percent(row["conversion_pct"], names["conversion_pct"][0])}


def read_file(raw, filename, currency, today):
    """One file as {kind, niche, as_of, digest, rows}."""
    rules, lines = pack(), acq_costs.read_rows(raw, filename, MAX_ROWS)
    if len(lines) > MAX_ROWS:
        raise ProductError(f"一份文件最多 {MAX_ROWS} 行。请只上传一个细分市场的文件。")
    at, kind, columns, stated = _header(lines, rules, acq_costs.sheet_pack()["currencies"])
    if kind == PRODUCT and stated != currency:
        raise ProductError(f"这份文件的价格是 {stated}，不是 {currency}。请在美国站下载。" if stated else
                           "看不出这份文件的价格是哪种货币。请直接上传 Amazon 给的文件，不要改动内容。")
    out = {"kind": kind, "digest": hashlib.sha256(raw).hexdigest(),
           "niche": _above(lines[:at], rules["niche_line"], "是哪个细分市场")[:255],
           "as_of": _updated(_above(lines[:at], rules["updated_line"], "更新日期"), today)}
    data = [(n, {f: as_text(cells[i]) if i < len(cells) else "" for i, f in columns.items()})
            for n, cells in enumerate(lines[at + 1:], start=at + 2) if any(as_text(c) for c in cells)]
    if not data:
        raise ProductError("这份文件里没有数据。")
    names, rows, problems = rules["columns"][kind], {}, []
    asin = re.compile(acq_costs.platform_packs()["amazon"]["id_pattern"])
    days = read_dates({row["launched_on"] for _n, row in data if row["launched_on"]}
                      ) if kind == PRODUCT else {}
    for n, row in data:
        try:
            if kind == PRODUCT:
                row["launched_on"] = days.get(row["launched_on"])
                one = _product(row, names, asin)
            else:
                one = _term(row, names)
            if one["row_key"] in rows:
                raise ProductError(f"「{(one.get('product_id') or one['name'])[:60]}」出现了两次")
            rows[one["row_key"]] = one
        except ProductError as e:
            problems += [f"第 {n} 行：{m}" for m in e.messages]
    if problems:
        raise ProductError(problems)
    if kind == PRODUCT and sum(r["click_share_pct"] for r in rows.values()) > 101:   # rounding
        raise ProductError("点击份额加起来超过 100%。请重新下载，不要改动内容。")
    return {**out, "rows": list(rows.values())}


def read_files(files, currency):
    """Files given as [(name, bytes)], as {kind: file}. Raises ProductError listing everything
    wrong."""
    today, problems, read = operator_items.business_today(), [], {}
    for name, raw in files:
        try:
            one = read_file(raw, name, currency, today)
            if one["kind"] in read:
                raise ProductError(f"有两份 {FILES[one['kind']]} 文件，请只上传一份。")
            read[one["kind"]] = one
        except ProductError as e:
            problems += [f"{name}：{m}" if len(files) > 1 else m for m in e.messages]
    if not problems and len({one["niche"].lower() for one in read.values()}) > 1:
        problems.append("两份文件不是同一个细分市场：" + "，".join(
            f"{FILES[k]} 是「{one['niche'][:60]}」" for k, one in read.items()) + "。")
    if problems:
        raise ProductError(problems)
    return read


# ---------------------------------------------------------------------------
# Keeping
# ---------------------------------------------------------------------------
def _mine(session, d):
    return session.query(DiscMarketRow).filter_by(company_id=d.company_id, candidate_id=d.id)


def keep(session, d, saved, read):
    """Store the files for candidate `d`. Returns what to keep in its market_json."""
    niche = next(iter(read.values()))["niche"]
    days = dict(_mine(session, d).with_entities(DiscMarketRow.kind, DiscMarketRow.as_of).distinct())
    if days and niche.lower() != saved["niche"].lower():
        if set(days) - set(read):
            raise ProductError(f"已经保存的是细分市场「{saved['niche'][:60]}」，这份是「{niche[:60]}」。"
                               "要换一个细分市场，请把 Products 和 Search Terms 两份文件一起上传。")
        saved = {}                                   # the two numbers were for the other niche
        days = {}
        clear(session, d)
    for kind, one in read.items():
        if kind in days and one["as_of"] < days[kind]:
            raise ProductError(f"已经有更新的 {FILES[kind]} 文件（{days[kind].isoformat()}），"
                               "这份比较旧，没有保存。")
    now = datetime.utcnow()
    for kind, one in read.items():
        _mine(session, d).filter_by(kind=kind).delete(synchronize_session=False)
        session.bulk_insert_mappings(DiscMarketRow, [
            {**row, "company_id": d.company_id, "candidate_id": d.id, "kind": kind,
             "currency": d.currency if kind == PRODUCT else None, "as_of": one["as_of"],
             "digest": one["digest"], "created_at": now} for row in one["rows"]])
    return {**saved, "niche": niche}


def clear(session, d):
    """Forget the files of one candidate."""
    _mine(session, d).delete(synchronize_session=False)


def numbers(saved, data):
    """`saved` with the two launch numbers the seller read on Amazon's page, or without them
    when both are empty."""
    problems, found = [], {}
    for field, label in LABELS.items():
        try:
            found[field] = _count(as_text(data.get(field)), label)
        except ProductError:
            problems.append(f"{label}要填整数")
    if not problems and (found["launched"] is None) != (found["succeeded"] is None):
        problems.append("两个数要一起填，或者都不填")
    elif not problems and (found["succeeded"] or 0) > (found["launched"] or 0):
        problems.append("成功的新品数不能比上架的新品数还多")
    if problems:
        raise ProductError(problems)
    kept = {k: v for k, v in saved.items() if k not in (*LABELS, "on")}
    if found["launched"] is None:
        return kept
    return {**kept, **found, "on": operator_items.business_today().isoformat()}


def load(session, company_id, candidate_id=None):
    """The stored lines as {candidate: {kind: [line]}}."""
    rows, out = session.query(DiscMarketRow).filter_by(company_id=company_id), {}
    if candidate_id is not None:
        rows = rows.filter_by(candidate_id=candidate_id)
    for r in rows.order_by(DiscMarketRow.id):
        out.setdefault(r.candidate_id, {}).setdefault(r.kind, []).append({
            f: getattr(r, f) for f in ("launched_on", "searches", "clicks", "click_share_pct",
                                       "conversion_pct", "price", "as_of")})
    return out


def view(saved, lines, first_batch):
    """Amazon 市场检查 of one idea: the answer of the engine, the niche and the files behind it."""
    rules, today = pack(), operator_items.business_today()
    days = {kind: rows[0]["as_of"] for kind, rows in lines.items()}
    out = engine.judge(lines.get(PRODUCT, []), lines.get(TERM, []), days.get(PRODUCT),
                       saved.get("launched"), saved.get("succeeded"), first_batch, rules["rules"])
    return {**out, "link": rules["link"], "niche": saved.get("niche"),
            "floor_pct": rules["rules"]["floor_pct"],
            **{f: saved.get(f) for f in (*LABELS, "on")},
            "files": [{"kind": kind, "name": FILES[kind], "as_of": days[kind].isoformat(),
                       "lines": len(lines[kind]),
                       "stale": (today - days[kind]).days > rules["rules"]["stale_days"]}
                      for kind in FILES if kind in days],
            "lacks": [FILES[kind] for kind in FILES if kind not in days]}
