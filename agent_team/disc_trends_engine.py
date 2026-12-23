"""
disc_trends_engine.py — 需求走势和预测 (pure: no database, no model).

Works on one word's interest over time: whole numbers from 0 to 100, one per week or one per
month, oldest first. They are shares of all searches on the file's own scale, not counts, so
only comparisons inside one file mean anything.

The label compares with the same weeks a year before, never with the weeks just before: that
would call every seasonal product rising once a year.

    上升          the last 12 weeks and the last year are both at least 15% higher, and the
                  weeks before those 12 were already 10% higher
    突然爆发      the same growth, but not there before the last 12 weeks
    需求在降      both at least 15% lower
    没有明显变化  none of these
    数据不足      under two years, or too many zeros

The forecast tries two ways on the word's own past: "the same as now", and "last year's season
times this year's growth". The seasonal way is used only when it was closer more often than
luck explains (one-sided sign test, 5%). The range is as wide as the worst misses of those
tries, so with n tries it should hold about (n - 1) times in (n + 1).

Tried on made-up histories (tests/test_discover_trends.py): a word without growth is called
上升 1% (calm) to 5% (jumpy) of the time, and +30% a year is found 3 times in 4. Weeks and
months give the same results.
"""
from datetime import date, timedelta
from fractions import Fraction
from functools import lru_cache
from math import ceil, comb, floor

WEEK, MONTH = "week", "month"
# In points: a year; the recent stretch; the stretch this year's growth is measured on; "now".
GRAINS = {
    WEEK: {"year": 52, "recent": 12, "growth": 8, "now": 4, "recent_text": "近 12 周"},
    MONTH: {"year": 12, "recent": 3, "growth": 2, "now": 1, "recent_text": "近 3 个月"},
}
RISING, BURST, FALLING, FLAT, SHORT = "rising", "burst", "falling", "flat", "short"
LABELS = {RISING: "上升", BURST: "突然爆发", FALLING: "需求在降", FLAT: "没有明显变化",
          SHORT: "数据不足"}
SEASONAL, SAME = "seasonal", "same"
_HALF = Fraction(1, 2)                  # below this a week shows as 0; never divide by less


# ---------------------------------------------------------------------------
# Dates
# ---------------------------------------------------------------------------
def grain_of(days):
    """WEEK or MONTH for the first days of all periods, or None when they are neither."""
    if len(days) < 2:
        return None
    pairs = list(zip(days, days[1:]))
    if all((b - a).days == 7 for a, b in pairs):
        return WEEK
    if days[0].day == 1 and all(b == next_period(a, MONTH) for a, b in pairs):
        return MONTH
    return None


def next_period(day, grain):
    """The first day after the period that starts on `day`."""
    if grain == WEEK:
        return day + timedelta(days=7)
    return date(day.year + day.month // 12, day.month % 12 + 1, 1)


def periods_ahead(last, grain, lead_weeks, today):
    """How many periods after `last` (the newest complete one) the stock arrives."""
    if grain == WEEK:
        return lead_weeks + max((today - next_period(last, WEEK)).days // 7, 0)
    arrival = today + timedelta(weeks=lead_weeks)
    return max((arrival.year - last.year) * 12 + arrival.month - last.month, 1)


def shift(day, grain, periods):
    if grain == WEEK:
        return day + timedelta(weeks=periods)
    months = day.year * 12 + day.month - 1 + periods
    return date(months // 12, months % 12 + 1, 1)


def _month_of(day, grain):
    """The month most of the period lies in."""
    return (day + timedelta(days=3) if grain == WEEK else day).month


# ---------------------------------------------------------------------------
# The label
# ---------------------------------------------------------------------------
def _change(now, before):
    """Growth in percent, exact."""
    return Fraction(100 * (now - max(before, 1)), max(before, 1))


def label(values, grain, rules):
    """{label, recent_pct, year_pct, short}; `short` says what is missing for 数据不足."""
    g = GRAINS[grain]
    year, recent = g["year"], g["recent"]
    out = {"label": SHORT, "recent_pct": None, "year_pct": None, "short": None}
    if len(values) < 2 * year:
        return {**out, "short": "years"}
    two_years = values[-2 * year:]
    if max(values) < rules["small_value"]:
        return {**out, "short": "small"}
    if 100 * two_years.count(0) > rules["max_zero_pct"] * len(two_years):
        return {**out, "short": "zeros"}
    ago = two_years[:year]
    latest = two_years[year:]
    last = _change(sum(latest[-recent:]), sum(ago[-recent:]))
    whole = _change(sum(latest), sum(ago))
    before = _change(sum(latest[:-recent]), sum(ago[:-recent]))
    enough = rules["change_pct"]
    if last >= enough and whole >= enough:
        found = RISING if before >= rules["before_pct"] else BURST
    elif last <= -enough and whole <= -enough:
        found = FALLING
    else:
        found = FLAT
    return {**out, "label": found, "recent_pct": int(last), "year_pct": int(whole)}


# ---------------------------------------------------------------------------
# The forecast
# ---------------------------------------------------------------------------
@lru_cache(maxsize=None)
def wins_needed(tries, chance=0.05):
    """The fewest wins in `tries` that luck alone reaches at most `chance` of the time, or
    None when even winning every time proves nothing."""
    reached, found = 0, None
    for wins in range(tries, -1, -1):
        reached += comb(tries, wins)
        if reached > chance * 2 ** tries:
            break
        found = wins
    return found


def _mean(values):
    return Fraction(sum(values), len(values))


def _ways(values, at, ahead, g):
    """(the same as now, the seasonal way) for the window that ends `ahead` periods after
    `at`, knowing only what came before `at`."""
    year, now = g["year"], g["now"]
    grown = _mean(values[at - g["growth"]:at]) / max(
        _mean(values[at - g["growth"] - year:at - year]), _HALF)
    end = at + ahead - year
    return (max(_mean(values[at - now:at]), _HALF),
            max(_mean(values[end - now:end]) * min(max(grown, _HALF), 2), _HALF))


def tries_in(count, grain, ahead):
    """The earlier moments to try, newest first: each has a full year and more behind it and
    its own stretch to be right or wrong about."""
    g = GRAINS[grain]
    return range(count - ahead, g["year"] + g["growth"] + g["now"] - 1, -max(ahead, g["now"]))


def forecast(values, grain, ahead, chance=0.05):
    """The level `ahead` periods from now as a share of today's, with its range, or None when
    the history is too short to try it often enough."""
    g = GRAINS[grain]
    moments = tries_in(len(values), grain, ahead)
    needed = wins_needed(len(moments), chance)
    if ahead > g["year"] or needed is None:
        return None
    wins, off = 0, {SAME: [], SEASONAL: []}
    for at in moments:
        same, seasonal = _ways(values, at, ahead, g)
        real = _mean(values[at + ahead - g["now"]:at + ahead])
        wins += abs(seasonal - real) < abs(same - real)
        off[SAME].append(real / same)
        off[SEASONAL].append(real / seasonal)
    same, seasonal = _ways(values, len(values), ahead, g)
    method = SEASONAL if wins >= needed else SAME
    level = (seasonal if method == SEASONAL else same) / same
    return {"method": method, "level": level, "low": level * min(off[method]),
            "high": level * max(off[method]), "tries": len(moments), "wins": wins,
            "needed": needed}


def season_months(days, values, grain, season_pct):
    """The calendar months with the most searches in a typical year, in the order of the
    season: a winter one starts in November, not in January."""
    year = GRAINS[grain]["year"]
    months = {}
    for start in range(len(values) % year, len(values), year):
        level = max(_mean(values[start:start + year]), _HALF)
        for day, value in zip(days[start:start + year], values[start:start + year]):
            months.setdefault(_month_of(day, grain), []).append(value / level)
    typical = {m: sum(v) / len(v) for m, v in months.items()}
    best = max(typical.values(), default=0)
    busy = sorted(m for m, v in typical.items() if best and 100 * v >= season_pct * best)
    first = next((m for m in busy if (m - 2) % 12 + 1 not in busy), 1)
    return [m for m in busy if m >= first] + [m for m in busy if m < first]


def came_true(points, grain, last, target, low, high):
    """Whether a saved forecast was right, by a later file: True, False, or None when the
    file does not reach that far. `points` maps first day -> value."""
    now = GRAINS[grain]["now"]

    def level(day):
        # The later file may count in months where the forecast counted in weeks, or the reverse.
        if grain == MONTH:
            found = [points.get((day + timedelta(days=3)).replace(day=1))]
        elif day in points or day.day != 1:
            found = [points.get(day - timedelta(weeks=n)) for n in range(now)]
        else:
            middles = {d + timedelta(days=3): v for d, v in points.items()}
            found = [v for d, v in middles.items() if (d.year, d.month) == (day.year, day.month)]
            if len(found) < now or max(middles) < next_period(day, MONTH):
                return None
        return None if None in found else _mean(found)

    before, after = level(last), level(target)
    if before is None or after is None:
        return None
    return low <= round(float(after / max(before, _HALF)), 4) <= high


# ---------------------------------------------------------------------------
# One word
# ---------------------------------------------------------------------------
def judge(days, values, lead_weeks, today, rules):
    """Everything the page says about one word. `answer` is "go", "unknown" or "no"."""
    grain = grain_of(days)
    g = GRAINS[grain]
    found = label(values, grain, rules)
    end = next_period(days[-1], grain) - timedelta(days=1)
    out = {**found, "label_text": LABELS[found["label"]], "grain": grain, "until": end,
           "stale": (today - end).days > rules["stale_days"], "forecast": None, "months": [],
           "title": None, "saved": None}
    if found["label"] == SHORT:
        years = f" {len(values) // g['year']} 年" if len(values) >= g["year"] else "不到 1 年"
        why = {"years": f"文件里只有{years}的数据，至少要 2 年。请在 Google Trends 里选「过去 5 年」。",
               "small": f"数字太小（最高 {max(values)}），看不出变化。请只查这一个词，单独下载一份。",
               "zeros": "搜索太少，很多时候是 0，看不出变化。可以换一个更常用的说法。"}
        return {**out, "answer": "unknown", "reason": why[found["short"]]}
    change = f"{g['recent_text']}比去年同期{_pct(found['recent_pct'])}，全年{_pct(found['year_pct'])}"
    if found["label"] == FALLING:
        return {**out, "answer": "no", "title": LABELS[FALLING], "reason": f"搜索在减少：{change}。"}
    if found["label"] == BURST:
        return {**out, "answer": "no", "title": LABELS[BURST],
                "reason": f"搜索是{g['recent_text']}突然涨起来的，之前没有涨，可能只是一阵热度：{change}。"}
    start = f"搜索{'在上升' if found['label'] == RISING else '没有明显变化'}：{change}。"
    if not lead_weeks:
        return {**out, "answer": "unknown", "reason": start + "还没填多少周后能开卖，没法预测到货时的需求。"}
    ahead = periods_ahead(days[-1], grain, lead_weeks, today)
    longest = rules["max_lead_weeks"] if grain == WEEK else ceil(rules["max_lead_weeks"] * 12 / 52)
    if ahead > longest:
        return {**out, "answer": "unknown",
                "reason": start + f"到货时的需求预测不了：从文件的最后一天算起，最多预测 {longest} "
                                  f"{'周' if grain == WEEK else '个月'}。"}
    f = forecast(values, grain, ahead, rules["chance"])
    if f is None:
        return {**out, "answer": "unknown",
                "reason": start + "到货时的需求预测不了：数据不够长。请在 Google Trends 里选「过去 5 年」。"}
    months = season_months(days, values, grain, rules["season_pct"])
    level, low, high = round(100 * f["level"]), floor(100 * f["low"]), ceil(100 * f["high"])
    out["months"] = months
    best = f"往年搜索最多的是 {'、'.join(f'{m} 月' for m in months)}"
    if f["high"] > rules["max_width"] * f["low"]:
        return {**out, "answer": "unknown",
                "reason": start + f"到货时的需求预测不准：这个词一年里起伏太大，可能是现在的 {low}% 到 {high}%。"
                                  f"{best}，请自己对一下到货时间。"}
    # Kept to be proved right or wrong. A range as wide as the one above would always be right.
    out["forecast"] = {"method": f["method"], "level_pct": level, "low_pct": low,
                       "high_pct": high, "tries": f["tries"], "wins": f["wins"],
                       "needed": f["needed"],
                       "hold_pct": 100 * (f["tries"] - 1) // (f["tries"] + 1)}
    out["saved"] = {"last_week": days[-1], "target_week": shift(days[-1], grain, ahead),
                    "label": found["label"], **{k: f[k] for k in (
                        "method", "level", "low", "high", "tries", "wins")}}
    if f["method"] == SEASONAL and high < 100:
        return {**out, "answer": "no", "title": "到货时已过季",
                "reason": start + f"但到货时大约只有现在的 {level}%（{low}% 到 {high}%）。{best}。"}
    then = (f"到货时大约是现在的 {level}%" if f["method"] == SEASONAL else "到货时预计和现在差不多")
    return {**out, "answer": "go", "reason": start + f"{then}（{low}% 到 {high}%）。"}


def _pct(change):
    return f"多 {change}%" if change > 0 else f"少 {-change}%" if change < 0 else "持平"
