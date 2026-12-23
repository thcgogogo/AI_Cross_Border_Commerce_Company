"""
test_discover_trends.py — 发现新品 step 2: 需求走势和预测.

  - The labels hold on made-up histories: false alarms stay under the design's limits, and a
    word seen in weeks gets the same answers as in months.
  - The forecast makes the design's number of tries, and a Christmas product is never waved
    through at its peak.
  - A file is read strictly: another country, an unknown word or a bad cell stops it, and
    nothing is saved.
  - The first check an idea fails is its answer.

The file layouts copy real Google Trends exports. Network-free. Run from the project root:

    .venv/bin/python -m pytest tests/test_discover_trends.py -v
"""
import io
import os
import sys
from datetime import date, datetime, timedelta

import numpy as np
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import acq_costs, db, disc_candidates, disc_trends, operator_items  # noqa: E402
from agent_team import disc_trends_engine as engine  # noqa: E402
from agent_team.customers import CustomerStore  # noqa: E402
from agent_team.models import DiscForecast, DiscTrendPoint  # noqa: E402

URL = "/api/acquisition/discover"
TODAY = date(2026, 12, 24)                      # a Thursday
LAST_WEEK = date(2026, 12, 13)                  # the Sunday of the last complete week
RULES = disc_trends.pack()["rules"]
FORM = {"name": "便携榨汁杯", "branded": "yes", "words": "portable blender\nmini blender",
        "price": "25", "similar_prices": [], "product_cost": "5", "freight_cost": "1.25",
        "delivery_cost": "4", "fee_pct": "15", "keep_profit": "5", "click_cost": "0.80",
        "first_batch": "300", "one_off_cost": "800", "lead_weeks": "12"}


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    db.init_db(str(tmp_path / "brain.db"))
    monkeypatch.setattr(app, "CUSTOMERS", CustomerStore())
    monkeypatch.setenv("SIGNUP_ALLOWED_EMAILS", "b@example.com")
    monkeypatch.setattr(operator_items, "business_today", lambda: TODAY)


def _client(email="a@example.com"):
    client = app.app.test_client()
    r = client.post("/api/signup", json={"name": email[0], "email": email,
                                         "password": "password1"})
    assert r.status_code == 200, r.get_json()
    return client


def _add(client, **changes):
    r = client.post(URL, json={**FORM, **changes})
    assert r.status_code == 200, r.get_json()
    return r.get_json()["candidate"]


def _idea(client):
    return client.get(URL).get_json()["candidates"][0]


# ---- made-up histories --------------------------------------------------------------
def _latent(n, seed, season=0.0, growth=0.0, sd=0.12, fad=None, holiday=None, weeks=260):
    """Weekly interest of n made-up words: season, yearly growth and noise that lasts."""
    rng = np.random.default_rng(seed)
    t = np.arange(weeks)
    slow = np.zeros((n, weeks))
    slow[:, 0] = rng.normal(0, sd, n)
    for i in range(1, weeks):
        slow[:, i] = 0.8 * slow[:, i - 1] + rng.normal(0, sd * 0.6, n)
    x = np.exp(season * np.sin(2 * np.pi * (t - rng.uniform(0, 52, (n, 1))) / 52)
               + growth * t / 52 + slow + rng.normal(0, 0.05, (n, weeks)))
    if fad:
        x[:, -10:] *= np.linspace(1.5, fad, 10)
    if holiday is not None:                     # weeks from the last one to the next peak
        away = (t - (weeks - 1) - holiday) % 52
        x *= 1 + 6 * np.exp(-away ** 2 / 18) + 6 * np.exp(-(52 - away) ** 2 / 18)
    return x


def _file_values(x):
    return np.round(x / x.max(axis=1, keepdims=True) * 100).astype(int).tolist()


def _monthly(x):
    edges = [round(i * 52 / 12) for i in range(x.shape[1] * 12 // 52 + 1)]
    return np.stack([x[:, a:b].mean(axis=1) for a, b in zip(edges, edges[1:])], axis=1)


def _shares(x, grain):
    found = [engine.label(v, grain, RULES)["label"]
             for v in _file_values(x if grain == "week" else _monthly(x))]
    return {k: found.count(k) / len(found) for k in engine.LABELS}


@pytest.mark.parametrize("grain", ["week", "month"])
def test_labels_on_made_up_histories(grain):
    n = 1500
    calm, noisy = _shares(_latent(n, 1), grain), _shares(_latent(n, 2, sd=0.2), grain)
    season = _shares(_latent(n, 3, season=0.6, sd=0.15), grain)
    assert calm["rising"] <= 0.02 and noisy["rising"] <= 0.07 and season["rising"] <= 0.05
    assert max(s["burst"] for s in (calm, noisy, season)) <= 0.02
    assert _shares(_latent(n, 4, season=0.3, growth=0.262, sd=0.15), grain)["rising"] >= 0.70
    assert _shares(_latent(n, 5, season=0.3, growth=0.47, sd=0.15), grain)["rising"] >= 0.95
    assert _shares(_latent(n, 6, season=0.3, growth=-0.357, sd=0.15), grain)["falling"] >= 0.85
    assert _shares(_latent(n, 7, sd=0.15, fad=6), grain)["burst"] >= 0.75


def _years(first, second, recent_first=None, recent_second=None):
    """Two years of weeks; the last 12 of each year may differ from the rest."""
    a = [first] * 40 + [recent_first or first] * 12
    return a + [second] * 40 + [recent_second or second] * 12


@pytest.mark.parametrize("values, label, recent, year", [
    (_years(40, 46), "rising", 15, 15),                         # exactly 15%
    (_years(100, 114), "flat", 14, 14),
    (_years(100, 85), "falling", -15, -15),
    (_years(100, 86), "flat", -14, -14),
    (_years(50, 55, 50, 80), "rising", 60, 21),                 # 10% was there before
    (_years(50, 54, 50, 90), "burst", 80, 24),
    (_years(50, 50, 50, 60), "flat", 20, 4),                    # not the whole year
])
def test_label_edges(values, label, recent, year):
    out = engine.label(values, "week", RULES)
    assert (out["label"], out["recent_pct"], out["year_pct"]) == (label, recent, year)


def test_too_little_to_judge():
    good = _years(50, 60)
    assert engine.label(good[1:], "week", RULES)["short"] == "years"
    assert engine.label([19] * 104, "week", RULES)["short"] == "small"
    assert engine.label([20] * 104, "week", RULES)["label"] == "flat"
    assert engine.label([0] * 10 + good[10:], "week", RULES)["short"] is None      # 9.6%
    assert engine.label([0] * 11 + good[11:], "week", RULES)["short"] == "zeros"   # 10.6%


# ---- the forecast -------------------------------------------------------------------
@pytest.mark.parametrize("grain, count, ahead, tries, needed", [
    ("week", 260, 8, 24, 17), ("week", 260, 12, 16, 12), ("week", 260, 20, 9, 8),
    ("week", 260, 26, 7, 7), ("month", 60, 3, 15, 12), ("month", 60, 6, 7, 7)])
def test_number_of_tries(grain, count, ahead, tries, needed):
    assert len(engine.tries_in(count, grain, ahead)) == tries
    assert engine.wins_needed(tries) == needed


def test_a_try_never_sees_the_future():
    """Every value a try uses lies before it, and tries are judged on separate stretches."""
    for grain, count in (("week", 260), ("month", 60)):
        g = engine.GRAINS[grain]
        for ahead in range(1, 27 if grain == "week" else 7):
            moments = list(engine.tries_in(count, grain, ahead))
            assert max(moments) + ahead <= count and ahead <= g["year"]
            assert min(moments) - g["growth"] - g["year"] >= 0
            assert min(moments) + ahead - g["year"] - g["now"] >= 0
            assert all(a - b >= g["now"] for a, b in zip(moments, moments[1:]))


def test_wins_needed_is_a_five_percent_test():
    assert engine.wins_needed(4) is None and engine.wins_needed(5) == 5
    assert engine.wins_needed(16) == 12                 # P(12 or more of 16) = 0.038


def test_a_clean_season_is_followed():
    year = [20] * 13 + [60] * 13 + [100] * 13 + [60] * 13
    out = engine.forecast(year * 5, "week", 13)
    assert (out["method"], out["level"], out["low"], out["high"]) == (
        "seasonal", pytest.approx(1 / 3), pytest.approx(1 / 3), pytest.approx(1 / 3))
    flat = engine.forecast([50] * 260, "week", 12)
    assert (flat["method"], flat["level"], flat["wins"]) == ("same", 1, 0)
    assert engine.forecast([50] * 104, "week", 12) is None          # 3 tries prove nothing


@pytest.mark.parametrize("grain, ahead", [("week", 12), ("month", 3)])
def test_the_range_holds_as_often_as_promised(grain, ahead):
    """Forecast from the first five years, checked on the weeks after them."""
    held = total = 0
    for seed, kind in ((11, {}), (12, {"season": 0.6, "sd": 0.15}), (13, {"growth": 0.262})):
        x = _latent(150, seed, weeks=273, **kind)
        for v in _file_values(x if grain == "week" else _monthly(x)):
            now = engine.GRAINS[grain]["now"]
            f = engine.forecast(v[:-ahead], grain, ahead)
            real = sum(v[-now:]) / sum(v[-ahead - now:-ahead])
            held, total = held + (f["low"] <= real <= f["high"]), total + 1
    assert held / total >= 0.82                                      # 15 of 17 in theory


def _days(values, grain="week"):
    last = LAST_WEEK if grain == "week" else date(2026, 11, 1)
    return [engine.shift(last, grain, i - len(values) + 1) for i in range(len(values))]


def _judge(values, lead=12, grain="week", today=TODAY):
    return engine.judge(_days(values, grain), values, lead, today, RULES)


@pytest.mark.parametrize("grain", ["week", "month"])
@pytest.mark.parametrize("lead", [8, 12, 20])
def test_a_christmas_product_is_never_waved_through_at_its_peak(grain, lead):
    x = _latent(120, 21, holiday=0)
    for values in _file_values(x if grain == "week" else _monthly(x)):
        out = _judge(values, lead, grain)
        assert out["answer"] != "go", out["reason"]
        if out["title"] is None and out["label"] != "short":
            peak = "12 月" if grain == "week" else "11 月"       # where the history ends
            assert "预测不准" in out["reason"] and peak in out["reason"], out["reason"]
            assert out["forecast"] is None and out["saved"] is None


def test_ordinary_words_still_get_a_forecast():
    out = [_judge(v) for v in _file_values(_latent(200, 22))]
    assert sum(o["answer"] == "go" for o in out) >= 190


def test_past_the_season():
    # Searches peak in August and are lowest in February; the last week is in December.
    year = [round(60 + 40 * np.cos(2 * np.pi * (i - 34) / 52)) for i in range(52)]
    assert _judge(year * 5, 12)["title"] == "到货时已过季"             # stock comes in March
    june = _judge(year * 5, 26)
    assert june["answer"] == "go" and june["forecast"]["level_pct"] > 130
    summer = _days(year * 5)[:-16]                                  # the same, judged in August
    out = engine.judge(summer, (year * 5)[:-16], 20, summer[-1] + timedelta(days=9), RULES)
    assert (out["answer"], out["title"]) == ("no", "到货时已过季")
    assert out["forecast"]["high_pct"] < 100 and out["forecast"]["method"] == "seasonal"
    assert out["months"] == [7, 8, 9, 10]
    assert "往年搜索最多的是 7 月、8 月、9 月、10 月。" in out["reason"]


@pytest.mark.parametrize("values, lead, answer, title, words", [
    ([50] * 260, 12, "go", None, "没有明显变化：近 12 周比去年同期持平，全年持平。到货时预计和现在差不多"),
    (_years(40, 60), 12, "unknown", None, "搜索在上升：近 12 周比去年同期多 50%"),
    (_years(100, 60), None, "no", "需求在降", "少 40%"),
    (_years(50, 50, 20, 100), None, "no", "突然爆发", "只是一阵热度"),
    ([50] * 260, None, "unknown", None, "还没填多少周后能开卖"),
    ([50] * 260, 26, "go", None, "差不多"),
    ([50] * 260, 27, "unknown", None, "最多预测 26 周"),
    ([50] * 100, 12, "unknown", None, "文件里只有 1 年的数据"),
    ([50] * 40, 12, "unknown", None, "不到 1 年"),
    ([12] * 260, 12, "unknown", None, "请只查这一个词"),
])
def test_what_is_said_about_a_word(values, lead, answer, title, words):
    out = _judge(values, lead)
    assert (out["answer"], out["title"]) == (answer, title) and words in out["reason"], out["reason"]


def test_the_wait_counts_from_the_last_week_of_the_file():
    assert engine.periods_ahead(LAST_WEEK, "week", 12, TODAY) == 12
    assert engine.periods_ahead(LAST_WEEK, "week", 12, TODAY + timedelta(days=30)) == 16
    assert engine.periods_ahead(date(2026, 11, 1), "month", 12, TODAY) == 4        # 18 March
    assert engine.periods_ahead(date(2026, 11, 1), "month", 1, date(2026, 11, 2)) == 1
    assert _judge([50] * 260, today=TODAY + timedelta(days=70))["stale"] is True
    assert _judge([50] * 260)["stale"] is False


def test_months_wrap_around_the_year():
    days = [engine.shift(date(2026, 11, 1), "month", i - 47) for i in range(48)]
    for busy in ([11, 12, 1], [6, 7], [1, 2, 3], [12], [6, 12, 1]):
        values = [100 if d.month in busy else 20 for d in days]
        assert engine.season_months(days, values, "month", 80) == busy
    assert engine.next_period(date(2026, 12, 1), "month") == date(2027, 1, 1)
    assert engine.shift(date(2026, 11, 1), "month", 4) == date(2027, 3, 1)
    assert engine.shift(date(2026, 1, 1), "month", -1) == date(2025, 12, 1)
    assert engine.grain_of([date(2026, 1, 1), date(2026, 3, 1)]) is None


# ---- files --------------------------------------------------------------------------
def _csv(series, grain="week", last=None, head=None, partial=True):
    """A file as Google's classic page writes it: a category, an empty line, then the rows,
    the last of which has only just begun."""
    count = len(next(iter(series.values())))
    last = last or (LAST_WEEK if grain == "week" else date(2026, 11, 1))
    days = [engine.shift(last, grain, i - count + 1) for i in range(count)]
    rows = [[d.isoformat(), *(v[i] for v in series.values())] for i, d in enumerate(days)]
    if partial:
        rows.append([engine.shift(last, grain, 1).isoformat(), *("<1" for _ in series)])
    head = head or ["Week", *(f"{w}: (United States)" for w in series)]
    return "\n".join(["Category: All categories", "", ",".join(head),
                      *(",".join(map(str, r)) for r in rows)]).encode()


def _new_csv(series, grain="month", **kw):
    """A file as the new page writes it: no country and quoted dates."""
    lines = _csv(series, grain, **kw).decode().split("\n")[3:]
    rows = [f'"{line.split(",", 1)[0]}",{line.split(",", 1)[1]}' for line in lines]
    return "\n".join([",".join(f'"{h}"' for h in ("Time", *series)), *rows]).replace(
        "<1", "3").encode()


NEW_NAME = "time_series_US_20211224-0854_20261224-0854.csv"


def _upload(client, idea, *files):
    data = {"files": [(io.BytesIO(raw), name) for name, raw in files]}
    return client.post(f"{URL}/{idea['id']}/trends", data=data,
                       content_type="multipart/form-data")


def _read(raw, name="multiTimeline.csv"):
    return disc_trends.read_file(raw, name, TODAY)


def test_both_layouts_are_read():
    values = [50 + i % 7 for i in range(260)]
    out = _read(_csv({"Portable  Blender": values, "mini blender": [1] * 260}))
    assert out["grain"] == "week" and out["words"]["portable blender"] == values
    assert out["days"][-1] == LAST_WEEK                             # the week in progress is gone
    months = _read(_new_csv({" Portable Blender": values[:60]}), NEW_NAME)
    assert months["grain"] == "month" and months["words"] == {"portable blender": values[:60]}
    assert months["days"][-1] == date(2026, 11, 1)
    again = _read(_new_csv({"x": values[:60]}), NEW_NAME.replace(".csv", " (1).csv"))
    assert again["days"] == months["days"]


def test_a_finished_period_of_a_new_file_is_kept():
    raw = _new_csv({"x": [50] * 60}, partial=False)
    assert _read(raw, NEW_NAME)["days"][-1] == date(2026, 11, 1)
    made_in_november = "time_series_US_20211224-0854_20261130-2359.csv"
    assert _read(raw, made_in_november)["days"][-1] == date(2026, 10, 1)


def test_chinese_and_resaved_files():
    head = ["周", "blender: (美国)"]
    assert _read(_csv({"b": [50] * 110}, head=head))["words"] == {"blender": [50] * 110}
    raw = _csv({"b": [50] * 110}, head=head).decode().encode("gb18030")
    assert _read(raw)["words"] == {"blender": [50] * 110}
    months = _csv({"b": [50] * 60}, "month", head=["Month", "b: (United States)"]).decode()
    short = "\n".join(line[:7] + line[10:] if line[:2] == "20" else line
                      for line in months.split("\n"))
    assert "2026-11,50" in short and _read(short.encode())["days"][-1] == date(2026, 11, 1)


def test_only_the_last_five_years_are_used():
    assert len(_read(_new_csv({"x": [50] * 200}), NEW_NAME)["days"]) == 60


@pytest.mark.parametrize("raw, name, message", [
    (_csv({"x": [50] * 110}, head=["Week", "x: (Worldwide)"]), "a.csv", "地区是「Worldwide」"),
    (_csv({"x": [50] * 110}, head=["Week", "x: (United Kingdom)"]), "a.csv", "请在 Google Trends 里选「美国」"),
    (_new_csv({"x": [50] * 60}), NEW_NAME.replace("US", "GB"), "地区是「GB」"),
    (_new_csv({"x": [50] * 60}), NEW_NAME.replace("US", "Worldwide"), "地区是「Worldwide」"),
    (_new_csv({"x": [50] * 60}), "走势.csv", "看不出这份文件是哪个国家的"),
    (_new_csv({"x": [50] * 60}), NEW_NAME.replace("20261224", "20261399"), "文件名里的日期看不懂"),
    (_csv({"x": [50] * 110}, head=["Region", "x: (United States)"]), "a.csv", "认不出这份文件"),
    (b"TOP\nblender,100\n", "relatedQueries.csv", "认不出这份文件"),
    (b"", "a.csv", "认不出这份文件"),
    (_csv({"x": [101] * 110}), "a.csv", "第 4 行的数字看不懂：101"),
    (_csv({"x": ["5.5"] * 110}), "a.csv", "数字看不懂：5.5"),
    (_csv({"x": [""] * 110}), "a.csv", "（空）"),
    (_csv({"x": [50] * 110, "X ": [50] * 110}), "a.csv", "出现了两次"),
    (_csv({"x": [50] * 110}).replace(b"2026-12-06,50\n", b""), "a.csv", "日期不连续"),
    (_csv({"x": [50] * 110}, last=LAST_WEEK + timedelta(days=28)), "a.csv", "还没到的日期：2027-01-10"),
    (_csv({"x": [50] * 110}), "a.pdf", "请上传 .xlsx 或 .csv"),
])
def test_a_wrong_file_is_refused(raw, name, message):
    with pytest.raises(acq_costs.ProductError) as e:
        _read(raw, name)
    assert message in str(e.value), str(e.value)


def test_a_file_of_days_is_refused():
    days = "\n".join(f"{TODAY - timedelta(days=90 - i)},50" for i in range(90))
    with pytest.raises(acq_costs.ProductError, match="过去 5 年"):
        _read(f"Day,x: (United States)\n{days}".encode())


# ---- keeping -------------------------------------------------------------------------
STEADY = {"portable blender": [50 + i * 7 % 11 for i in range(260)]}


def test_an_upload_changes_the_answer(fresh):
    client = _client()
    idea = _add(client)
    assert idea["check"]["answer"] == "go" and idea["verdict"]["label"] == "还不知道"
    assert "还没有「portable blender」的需求走势" in idea["verdict"]["reasons"][1]
    assert idea["demand"]["links"][0]["url"].endswith("&q=portable%20blender,mini%20blender")
    r = _upload(client, idea, ("multiTimeline.csv", _csv(STEADY)))
    assert r.status_code == 200 and r.get_json()["words"] == ["portable blender"]
    after = _idea(client)
    assert after["verdict"]["label"] == "可以继续查" and len(after["verdict"]["reasons"]) == 2
    assert after["demand"]["until"] == "2026-12-19" and after["check"] == idea["check"]
    # saving the form again gives the very same idea as the list
    saved = client.post(f"{URL}/{idea['id']}", json=FORM).get_json()["candidate"]
    assert saved["demand"] == after["demand"] and saved["verdict"] == after["verdict"]


def test_the_first_word_decides(fresh):
    client = _client()
    idea = _add(client)
    falling = _years(100, 60)
    _upload(client, idea, ("a.csv", _csv({"mini blender": falling})))
    assert _idea(client)["verdict"]["label"] == "还不知道"
    assert [w["label"] for w in _idea(client)["demand"]["words"]] == ["falling"]
    client.post(f"{URL}/{idea['id']}", json={**FORM, "words": "mini blender"})
    assert _idea(client)["verdict"]["label"] == "需求在降"


def test_all_or_nothing(fresh):
    client = _client()
    idea = _add(client)
    good = ("a.csv", _csv(STEADY))
    for files, message in (
            ([good, ("b.csv", _csv({"mini blender": [500] * 260}))], "b.csv：第 4 行"),
            ([good, ("b.csv", _csv({"juicer": [50] * 260}))], "「juicer」不在这个商品的搜索词里"),
            ([good, ("b.csv", _csv(STEADY))], "在两份文件里都有")):
        r = _upload(client, idea, *files)
        assert r.status_code == 400 and message in r.get_json()["error"], r.get_json()
    assert client.post(f"{URL}/{idea['id']}/trends").status_code == 400
    with db.session_scope() as session:
        assert session.query(DiscTrendPoint).count() == session.query(DiscForecast).count() == 0
    no_words = _add(client, words="")
    assert "买家会搜的词" in _upload(client, no_words, good).get_json()["error"]


def test_a_new_file_replaces_and_an_old_one_does_not(fresh):
    client = _client()
    idea = _add(client)
    _upload(client, idea, ("a.csv", _csv(STEADY)))
    _upload(client, idea, ("a.csv", _csv({"portable blender": [80] * 120})))
    with db.session_scope() as session:
        assert {v for (v,) in session.query(DiscTrendPoint.value)} == {80}
        assert session.query(DiscTrendPoint).count() == 120
    for old in (("a.csv", _csv(STEADY, last=LAST_WEEK - timedelta(days=7))),
                (NEW_NAME, _new_csv({"portable blender": [50] * 60}))):        # ends in November
        r = _upload(client, idea, old)
        assert r.status_code == 400 and "已经有更新的数据（到 2026-12-19）" in r.get_json()["error"]
    with db.session_scope() as session:
        assert session.query(DiscTrendPoint).count() == 120


def test_ideas_and_files_belong_to_one_company(fresh):
    mine, other = _client(), _client("b@example.com")
    idea = _add(mine)
    _upload(mine, idea, ("a.csv", _csv(STEADY)))
    assert _upload(other, idea, ("a.csv", _csv(STEADY))).status_code == 404
    assert _add(other)["demand"]["words"] == []
    assert app.app.test_client().post(f"{URL}/{idea['id']}/trends").status_code == 401


# ---- forecasts kept and checked --------------------------------------------------------
def test_a_forecast_is_kept_once_and_checked_later(fresh, monkeypatch):
    client = _client()
    idea = _add(client)
    _upload(client, idea, ("a.csv", _csv(STEADY)))
    client.post(f"{URL}/{idea['id']}", json=FORM)                       # the same forecast again
    client.post(f"{URL}/{idea['id']}", json={**FORM, "lead_weeks": "4"})
    assert client.get(URL).get_json()["forecasts"] == {"checked": 0, "right": 0, "waiting": 2}
    with db.session_scope() as session:
        kept = {(f.last_week, f.target_week, float(f.level)) for f in session.query(DiscForecast)}
    assert kept == {(LAST_WEEK, LAST_WEEK + timedelta(weeks=n), 1.0) for n in (4, 12)}
    later = LAST_WEEK + timedelta(weeks=5)
    monkeypatch.setattr(operator_items, "business_today", lambda: later + timedelta(days=9))
    values = STEADY["portable blender"][5:]
    client.post(f"{URL}/{idea['id']}", json={**FORM, "lead_weeks": ""})
    _upload(client, idea, ("a.csv", _csv({"portable blender": values + [10] * 5}, last=later)))
    assert client.get(URL).get_json()["forecasts"] == {"checked": 1, "right": 0, "waiting": 1}
    _upload(client, idea, ("a.csv", _csv({"portable blender": values + [55] * 5}, last=later)))
    assert client.get(URL).get_json()["forecasts"] == {"checked": 1, "right": 1, "waiting": 1}


def test_a_forecast_can_be_checked_by_the_other_kind_of_file():
    weeks = {LAST_WEEK - timedelta(weeks=n): 50 for n in range(100)}
    months = {engine.shift(date(2026, 11, 1), "month", -n): 50 for n in range(24)}
    args = (0.9, 1.1)
    assert engine.came_true(weeks, "week", date(2026, 6, 1), date(2026, 9, 1), *args) is True
    assert engine.came_true(weeks, "week", date(2026, 6, 1), date(2026, 12, 1), *args) is None
    assert engine.came_true(months, "month", date(2026, 6, 7), date(2026, 8, 30), *args) is True
    assert engine.came_true(months, "month", date(2026, 6, 7), date(2026, 11, 29), *args) is None
    months[date(2026, 9, 1)] = 60                       # the week of 30 August lies in September
    assert engine.came_true(months, "month", date(2026, 6, 7), date(2026, 8, 30), *args) is False


# ---- one answer ------------------------------------------------------------------------
@pytest.mark.parametrize("profit, demand, title, label, reasons", [
    ("no", "no", "需求在降", "赚不到", ["P"]), ("unknown", "no", "突然爆发", "突然爆发", ["D"]),
    ("go", "no", "到货时已过季", "到货时已过季", ["D"]), ("no", "unknown", None, "赚不到", ["P"]),
    ("unknown", "go", None, "还不知道", ["P", "D"]), ("go", "unknown", None, "还不知道", ["P", "D"]),
    ("go", "go", None, "可以继续查", ["P", "D"])])
def test_the_first_failed_check_is_the_answer(profit, demand, title, label, reasons):
    out = disc_candidates.verdict({"answer": profit, "reason": "P"},
                                  {"answer": demand, "reason": "D", "title": title})
    assert (out["label"], out["reasons"]) == (label, reasons)


def test_links_hold_a_few_words_each():
    rules = disc_trends.pack()
    links = disc_trends.links([f"word {n}" for n in range(8)], rules)
    assert [len(x["words"]) for x in links] == [5, 3]
    assert "date=today%205-y" in links[0]["url"] and "geo=US" in links[0]["url"]
    assert disc_trends.links(["a&geo=GB"], rules)[0]["url"].endswith("q=a%26geo%3DGB")


# ---- settings --------------------------------------------------------------------------
@pytest.mark.parametrize("old, new", [
    ("  change_pct: 15", "  other: 15"), ("link: https://trends.google.com", "link: https://example.com"),
    ("max_lead_weeks: 26", "max_lead_weeks: 60")])
def test_broken_pack_stops_the_start(monkeypatch, tmp_path, old, new):
    disc_trends.validate_pack()
    with open(os.path.join(acq_costs.PACKS_DIR, "google_trends.yaml"), encoding="utf-8") as fh:
        text = fh.read()
    assert old in text
    (tmp_path / "google_trends.yaml").write_text(text.replace(old, new), encoding="utf-8")
    monkeypatch.setattr(acq_costs, "PACKS_DIR", str(tmp_path))
    with pytest.raises(acq_costs.PackError):
        disc_trends.validate_pack()


def test_no_model_is_asked(fresh, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("a model was asked")
    monkeypatch.setattr("agent_team.providers.ModelRouter.__init__", refuse)
    client = _client()
    assert _upload(client, _add(client), ("a.csv", _csv(STEADY))).status_code == 200
    assert _idea(client)["verdict"]["answer"] == "go"
