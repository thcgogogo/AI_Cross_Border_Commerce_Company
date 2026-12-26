"""
disc_trends.py — 发现新品: read, keep and judge Google Trends files (step 2 of the feature).

The seller downloads "interest over time" for the search words of one idea and uploads the
file as it is. Reading is strict and an upload is all or nothing: a file for another country,
an unknown word or an unreadable cell stops it with the reason. The period that has not ended
yet is dropped.

Google draws every file on its own scale of 0 to 100, so a new file replaces all points of its
words and is never mixed with the old ones. An older file never replaces a newer one.

An idea is judged by its first search word; the others are shown beside it. Labels and
forecasts are worked out again on every request (disc_trends_engine). Only the points are
stored, plus each forecast as it was made, so that a later file can prove it right or wrong.
"""
import hashlib
import re
from datetime import date, datetime, timedelta
from urllib.parse import quote

from sqlalchemy.exc import IntegrityError

from . import acq_costs, disc_trends_engine as engine
from . import operator_items
from .acq_costs import PackError, ProductError, as_text
from .acq_imports import read_dates
from .db import session_scope
from .models import DiscForecast, DiscTrendPoint

PACK = "google_trends"
RULES = ("years", "change_pct", "before_pct", "small_value", "max_zero_pct", "max_lead_weeks",
         "chance", "max_width", "season_pct", "stale_days")
MAX_ROWS = 5_000
# time_series_US_20210912-0854_20260912-0854.csv: the country, and the day the file was made.
_NAMED = re.compile(r"time_series_([A-Za-z-]+)_\d{8}-\d{4}_(\d{4})(\d{2})(\d{2})-\d{4}")
_HEADING = re.compile(r"(.+?)\s*[:：]\s*[（(]([^（()）]+)[)）]")   # "portable blender: (United States)"


def pack():
    out = acq_costs.need(acq_costs.load_yaml(PACK), PACK, (
        "property", "country", "country_names", "time_columns", "link", "link_words", "rules"))
    acq_costs.need(out["rules"], PACK, RULES)
    return out


def validate_pack():
    """Called at boot, so a broken file stops the start instead of a seller's page."""
    rules = pack()
    if not str(rules["link"]).startswith("https://trends.google.com/"):
        raise PackError(f"{PACK}.yaml: the link must open Google Trends")
    if rules["rules"]["max_lead_weeks"] > 52:
        raise PackError(f"{PACK}.yaml: max_lead_weeks cannot pass a year")


def links(words, rules):
    """Where the seller downloads the files: a page for every few words."""
    size = rules["link_words"]
    return [{"words": words[i:i + size],
             "url": rules["link"] + quote(",".join(words[i:i + size]), safe=",")}
            for i in range(0, len(words), size)]


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------
def _tidy(text):
    return re.sub(r"\s+", " ", as_text(text)).strip().lower()


def _header(lines, rules):
    """Position of the header line; a classic file has its category and an empty line first."""
    names = {_tidy(n) for n in rules["time_columns"]}
    for at, cells in enumerate(lines[:5]):
        if cells and _tidy(cells[0]) in names and any(as_text(c) for c in cells[1:]):
            return at
    raise ProductError("认不出这份文件。请上传 Google Trends 里「热度随时间变化的趋势」那张图的文件。")


def recognise(lines, filename):
    """Whether these first lines of a file are a search word's demand over time: the file name
    or a column has to say which country it is for."""
    try:
        header = lines[_header(lines, pack())]
    except ProductError:
        return False
    return bool(_NAMED.search(filename or "")
                or any(_HEADING.fullmatch(as_text(c)) for c in header[1:]))


def _words(header, named, rules):
    """{position: word}. Every word must be for our country."""
    ours, found = {_tidy(n) for n in rules["country_names"]}, {}
    for at, cell in enumerate(header[1:], start=1):
        text = as_text(cell)
        if not text:
            continue
        heading = _HEADING.fullmatch(text)
        word, place = (heading[1], heading[2]) if heading else (text, None)
        if place is None and named is None:
            raise ProductError("看不出这份文件是哪个国家的。请不要改文件名，直接上传 Google 给的文件。")
        if (_tidy(place) not in ours) if place else (named[1].upper() != rules["country"]):
            raise ProductError(f"这份文件的地区是「{place or named[1]}」。请在 Google Trends 里选「美国」再下载。")
        if _tidy(word) in found.values():
            raise ProductError(f"「{_tidy(word)}」在文件里出现了两次，请只留一列。")
        found[at] = _tidy(word)
    return found


def _days(cells):
    """The first day of every period, and whether they are weeks or months."""
    texts = [t + "-01" if re.fullmatch(r"\d{4}-\d{2}", t) else t for t in cells]
    dates = read_dates(texts)
    days = [dates[t] for t in texts]
    grain = engine.grain_of(days)
    if grain is None:
        short = len(days) < 2 or (days[1] - days[0]).days < 7
        raise ProductError("这份文件的时间太短。请在 Google Trends 里选「过去 5 年」再下载。" if short
                           else "文件里的日期不连续，请重新下载，不要改动内容。")
    return days, grain


def _value(text, line):
    if text == "<1":
        return 0
    if re.fullmatch(r"\d{1,3}", text) and int(text) <= 100:
        return int(text)
    raise ProductError(f"第 {line} 行的数字看不懂：{text[:20] or '（空）'}")


def read_file(raw, filename, today):
    """One file as {grain, days, words: {word: values}, digest}, without the period that has
    not ended yet and with the last five years at most."""
    rules, lines = pack(), acq_costs.read_rows(raw, filename, MAX_ROWS)
    if len(lines) > MAX_ROWS:
        raise ProductError("这份文件太长了。请在 Google Trends 里选「过去 5 年」再下载。")
    at = _header(lines, rules)
    named = _NAMED.search(filename or "")
    words = _words(lines[at], named, rules)
    body = [(n, [as_text(c) for c in cells]) for n, cells in enumerate(lines[at + 1:], start=at + 2)
            if any(as_text(c) for c in cells)]
    days, grain = _days([cells[0] for _n, cells in body])
    values = {w: [_value(cells[i] if i < len(cells) else "", n) for n, cells in body]
              for i, w in words.items()}
    if named:
        made = _made_on(named)
        keep = sum(engine.next_period(d, grain) <= made for d in days)
    else:                       # nothing says when a classic file was made: its last row may be
        keep = len(days) - 1    # a week that had just begun
    keep_from = max(keep - rules["rules"]["years"] * engine.GRAINS[grain]["year"], 0)
    days = days[keep_from:keep]
    if len(days) < 2:
        raise ProductError("这份文件的时间太短。请在 Google Trends 里选「过去 5 年」再下载。")
    if engine.next_period(days[-1], grain) > today + timedelta(days=1):
        raise ProductError(f"文件里有还没到的日期：{days[-1].isoformat()}。请重新下载，不要改动内容。")
    return {"grain": grain, "days": days, "digest": hashlib.sha256(raw).hexdigest(),
            "words": {w: v[keep_from:keep] for w, v in values.items()}}


def _made_on(named):
    try:
        return date(*map(int, named.groups()[1:]))
    except ValueError:
        raise ProductError("文件名里的日期看不懂。请不要改文件名，直接上传 Google 给的文件。") from None


# ---------------------------------------------------------------------------
# Keeping
# ---------------------------------------------------------------------------
def _mine(session, table, company_id, rules):
    return session.query(table).filter_by(company_id=company_id, country=rules["country"],
                                          property=rules["property"])


def import_files(company_id, words, lead_weeks, files,
                 unknown="不在这个商品的搜索词里。请先在「编辑」里加上，或者重新下载。"):
    """Save files given as [(name, bytes)] for these words. Returns the words they held;
    `unknown` is what to say about any other word."""
    rules, today, problems, read = pack(), operator_items.business_today(), [], {}
    if not words:
        raise ProductError("请先在「编辑」里填写买家会搜的词。")
    for name, raw in files:
        try:
            one = read_file(raw, name, today)
            for word, values in one["words"].items():
                if word not in words:
                    raise ProductError(f"文件里的「{word[:60]}」{unknown}")
                if word in read:
                    raise ProductError(f"「{word}」在两份文件里都有，请只上传一份。")
                read[word] = (one, values)
        except ProductError as e:
            problems += [f"{name}：{m}" if len(files) > 1 else m for m in e.messages]
    if problems:
        raise ProductError(problems)
    try:
        with session_scope() as session:
            for word, (one, values) in read.items():
                _replace(session, company_id, rules, word, one, values)
            session.flush()
            remember(session, company_id, words, lead_weeks)
    except IntegrityError as e:
        raise ProductError("另一份走势文件正在保存，请稍后再上传。", 409) from e
    return sorted(read, key=words.index)


def _replace(session, company_id, rules, word, one, values):
    mine = _mine(session, DiscTrendPoint, company_id, rules).filter_by(term=word)
    days = [d for (d,) in mine.with_entities(DiscTrendPoint.week).order_by(DiscTrendPoint.week)]
    if days:
        kept = engine.next_period(days[-1], engine.grain_of(days))
        if engine.next_period(one["days"][-1], one["grain"]) < kept:
            raise ProductError(f"「{word}」已经有更新的数据（到 {(kept - timedelta(days=1)).isoformat()}），"
                               "这份文件比较旧，没有保存。")
        mine.delete(synchronize_session=False)
    now = datetime.utcnow()
    session.bulk_insert_mappings(DiscTrendPoint, [
        {"company_id": company_id, "country": rules["country"], "property": rules["property"],
         "term": word, "week": day, "value": value, "digest": one["digest"], "created_at": now}
        for day, value in zip(one["days"], values)])


def remember(session, company_id, words, lead_weeks):
    """Keep the forecasts the page now shows for these words. A forecast already kept stays as
    it was first made."""
    rules, today = pack(), operator_items.business_today()
    points = _points(session, company_id, rules, words)
    for word in words:
        if word not in points:
            continue
        saved = _judge(points[word], lead_weeks, today, rules)["saved"]
        mine = _mine(session, DiscForecast, company_id, rules).filter_by(term=word)
        if saved is None or mine.filter_by(last_week=saved["last_week"],
                                           target_week=saved["target_week"]).count():
            continue
        session.add(DiscForecast(company_id=company_id, country=rules["country"],
                                 property=rules["property"], term=word, **{
                                     k: round(float(v), 4) if k in ("level", "low", "high") else v
                                     for k, v in saved.items()}))


def _points(session, company_id, rules, words=None):
    """{word: {first day: value}}, oldest first."""
    rows = _mine(session, DiscTrendPoint, company_id, rules)
    if words is not None:
        rows = rows.filter(DiscTrendPoint.term.in_(words))
    found = {}
    for term, day, value in rows.with_entities(
            DiscTrendPoint.term, DiscTrendPoint.week, DiscTrendPoint.value).order_by(
            DiscTrendPoint.week):
        found.setdefault(term, {})[day] = value
    return found


# ---------------------------------------------------------------------------
# What the page shows
# ---------------------------------------------------------------------------
def _judge(points, lead_weeks, today, rules):
    return engine.judge(list(points), list(points.values()), lead_weeks, today, rules["rules"])


def load(session, company_id, words=None):
    """What `demand` needs, read once for a whole list of ideas."""
    rules = pack()
    return {"rules": rules, "today": operator_items.business_today(),
            "points": _points(session, company_id, rules, words)}


def judge_word(loaded, word, lead_weeks):
    """Label and forecast of one word, or None when it has no file."""
    if word not in loaded["points"]:
        return None
    found = _judge(loaded["points"][word], lead_weeks, loaded["today"], loaded["rules"])
    found.pop("saved")
    return {**found, "word": word, "until": found["until"].isoformat()}


def demand(loaded, words, lead_weeks):
    """需求走势 of one idea: the answer of its first word, and every word that has a file."""
    judged = [judge_word(loaded, word, lead_weeks) for word in words]
    out = {"words": [w for w in judged if w], "links": links(words, loaded["rules"]),
           "title": None, "until": None}
    if not words:
        return {**out, "answer": "unknown", "reason": "还没填买家会搜的词，查不了需求走势。"}
    if judged[0] is None:
        return {**out, "answer": "unknown",
                "reason": f"还没有「{words[0]}」的需求走势，请上传 Google Trends 文件。"}
    main = judged[0]
    return {**out, "answer": main["answer"], "title": main["title"], "until": main["until"],
            "reason": f"「{words[0]}」{main['reason']}"}


def track_record(session, company_id, loaded):
    """How the kept forecasts turned out: {checked, right, waiting}."""
    out = {"checked": 0, "right": 0, "waiting": 0}
    for f in _mine(session, DiscForecast, company_id, loaded["rules"]):
        points = loaded["points"].get(f.term)
        result = points and engine.came_true(
            points, engine.grain_of(list(points)), f.last_week, f.target_week,
            float(f.low), float(f.high))
        if result is None:
            out["waiting"] += 1
        else:
            out["checked"] += 1
            out["right"] += result
    return out
