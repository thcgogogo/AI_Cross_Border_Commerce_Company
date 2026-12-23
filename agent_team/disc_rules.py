"""
disc_rules.py — 发现新品: 能不能卖 (step 4 of the feature), its rules file, what is stored of it,
and the recall search.

What the seller answers is kept in `disc_candidates.rules_json`:

    {answers: {key: {code, on}}, recalls: {word, on, since, total, reasons, newest}}

disc_rules_engine judges it again on every request. The recall search is the only time 发现新品
goes online: after a click, to the US safety agency (CPSC), with one product word and nothing
else. When it fails the page says so; a failed search is never shown as "no recalls".
Rules, sources and the days they were checked are in acquisition_packs/discover_rules.yaml.
"""
import json
import logging
import re
import time
from datetime import date, timedelta

from . import acq_costs, operator_items
from . import disc_rules_engine as engine
from .acq_costs import PackError, ProductError, as_text

log = logging.getLogger(__name__)

PACK = "discover_rules"
FAILED = "没有查成：美国安全机构（CPSC）的网站没有正常回应。这不等于没有召回，请过一会儿再试。"


def pack():
    out = acq_costs.need(acq_costs.load_yaml(PACK), PACK, (
        "country", "stale_days", "questions", "tips", "recalls"))
    acq_costs.need(out["recalls"], PACK, ("url", "fields", "years", "newest", "timeout_seconds",
                                          "max_megabytes", "pages", "reasons"))
    return out


def validate_pack():
    """Called at boot, so a broken file stops the start instead of a seller's page."""
    rules = pack()
    keys = [q.get("key") for q in rules["questions"]]
    if not keys or len(set(keys)) != len(keys):
        raise PackError(f"{PACK}.yaml: every question needs its own key")
    for q in rules["questions"]:
        acq_costs.need(q, PACK, ("key", "ask", "answers", "name", "needs", "links", "checked"))
        means = [a[2] for a in q["answers"] if len(a) == 3 and all(isinstance(x, str) for x in a)]
        if len(means) != len(q["answers"]) or not set(means) <= set(engine.MEANINGS):
            raise PackError(f"{PACK}.yaml: {q['key']}: an answer is a code, a text and one of "
                            f"{', '.join(engine.MEANINGS)}")
        if engine.STOP in means and not q.get("stop"):
            raise PackError(f"{PACK}.yaml: {q['key']}: say why it stops")
    for entry in rules["questions"] + rules["tips"]:
        acq_costs.need(entry, PACK, ("links", "checked"))
        if entry.get("when", "") not in ("", "branded", "unbranded"):
            raise PackError(f"{PACK}.yaml: when is branded or unbranded")
        if not isinstance(entry["checked"], date):
            raise PackError(f"{PACK}.yaml: checked must be a day")
        if not all(url.startswith("https://") for _name, url in entry["links"]):
            raise PackError(f"{PACK}.yaml: links must start with https://")
    if not rules["recalls"]["url"].startswith("https://"):
        raise PackError(f"{PACK}.yaml: recalls must be asked over https://")


def _about(entry, rules):
    """The source of one rule, and whether it is due for another look."""
    return {"links": entry["links"], "checked": entry["checked"].isoformat(),
            "old": (operator_items.business_today() - entry["checked"]).days > rules["stale_days"]}


def view(saved, branded, words):
    """能不能卖 of one idea: {answer, title, reason, left, questions, tips, recalls, word}."""
    rules, kept = pack(), saved.get("answers") or {}
    questions = engine.asked(rules["questions"], branded)
    codes = {k: a["code"] for k, a in kept.items()}
    out = []
    for q in questions:
        code = codes.get(q["key"])
        out.append({"key": q["key"], "ask": q["ask"], "code": code,
                    "options": [[c, text] for c, text, _means in q["answers"]],
                    "means": engine.meaning(q, code), "needs": q["needs"],
                    "on": kept[q["key"]]["on"] if code else None, **_about(q, rules)})
    recalls = saved.get("recalls")
    return {**engine.judge(questions, codes), "questions": out, "recalls": recalls,
            "started": any(q["code"] for q in out),
            "tips": [{"text": t["text"], **_about(t, rules)}
                     for t in engine.asked(rules["tips"], branded)],
            "word": recalls["word"] if recalls else words[0] if words else ""}


def answered(saved, branded, given):
    """`saved` with the seller's answers {key: code}; an empty code opens a question again. A
    question that does not apply now keeps the answer it had."""
    if not isinstance(given, dict):
        raise ProductError("没有收到答案，请刷新页面再试。")
    today, kept = operator_items.business_today().isoformat(), dict(saved.get("answers") or {})
    questions = {q["key"]: q for q in engine.asked(pack()["questions"], branded)}
    for key, code in given.items():
        code = as_text(code)
        if key not in questions or (code and engine.meaning(questions[key], code) is None):
            raise ProductError("这个问题或答案已经变了，请刷新页面再试。")
        if not code:
            kept.pop(key, None)
        elif (kept.get(key) or {}).get("code") != code:
            kept[key] = {"code": code, "on": today}
    return {**saved, "answers": kept}


# ---------------------------------------------------------------------------
# Recalls
# ---------------------------------------------------------------------------
def _ask(rules, field, word):
    """The agency's answer for one search field, as parsed JSON."""
    import httpx
    raw, most = b"", rules["max_megabytes"] * 1_000_000
    end = time.monotonic() + rules["timeout_seconds"]      # httpx only limits each wait
    with httpx.stream("GET", rules["url"], params={"format": "json", field: word},
                      timeout=rules["timeout_seconds"]) as response:
        if response.status_code != 200:
            raise ValueError(f"HTTP {response.status_code}")
        for part in response.iter_bytes():
            raw += part
            if len(raw) > most or time.monotonic() > end:
                raise ValueError("the answer is too big or too slow")
    found = json.loads(raw)
    if not isinstance(found, list):
        raise ValueError("the answer is not a list")
    return found


def search_recalls(word):
    """Ask for past recalls of products named `word`. Returns what is kept of the answer."""
    word = " ".join(as_text(word).lower().split())
    if not re.fullmatch(r"[a-z0-9][a-z0-9 &'-]{1,59}", word):
        raise ProductError("请写一个英文商品词，例如 blender。")
    rules, today = pack()["recalls"], operator_items.business_today()
    since = today - timedelta(days=round(365.25 * rules["years"]))
    try:
        found = [r for field in rules["fields"] for r in _ask(rules, field, word)]
        out = engine.recalls(found, word, since, rules)
    except Exception as e:  # noqa: BLE001 — whatever went wrong, the search failed
        log.warning("recall search failed: %s", type(e).__name__)
        raise ProductError(FAILED, 502) from None
    return {"word": word, "on": today.isoformat(), "since": since.isoformat(), **out}
