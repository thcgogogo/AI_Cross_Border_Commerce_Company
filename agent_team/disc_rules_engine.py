"""
disc_rules_engine.py — 能不能卖: what could stop a product in the US (pure: no database, no
network, no model).

The seller answers a few questions; `judge` turns the answers into one of

    先别卖     it carries someone else's brand, or a matching patent or trademark was found
    还不知道   a question is open, or a search the seller has to do is not done
    先办证     papers are needed before it can be sold
    没发现问题  nothing in these questions. It never means "safe" or "no infringement".

`recalls` keeps what is true of a word in the answer of the US safety agency.
"""
import re
from datetime import date

GO, PAPERS, UNKNOWN, NO = "go", "papers", "unknown", "no"
OK, GET, SEARCH, STOP = "ok", "get", "search", "stop"
MEANINGS = (OK, GET, SEARCH, STOP)
TITLES = {GO: "没发现问题", PAPERS: "先办证", UNKNOWN: "还不知道", NO: "先别卖"}
# Where the reason starts in "… Recalls Blenders Due to Laceration Hazard; Sold at Target".
_WHY = re.compile(r"\bdue\W+(?:to\b)?|\brisk of\b|\bbecause of\b|\bfollowing\b|\bafter\b|\bviolat|;",
                  re.I)


def asked(entries, branded):
    """The questions (or tips) that apply to goods sold with or without the seller's brand."""
    return [q for q in entries if q.get("when", "") in ("", "branded" if branded else "unbranded")]


def meaning(question, code):
    """What one answer means, or None when it is open."""
    return next((m for c, _text, m in question["answers"] if c == code), None)


def judge(questions, answers):
    """{answer, title, reason, left} for the questions that apply; `answers` is {key: code}."""
    found = {m: [q for q in questions if meaning(q, answers.get(q["key"])) == m]
             for m in (None, *MEANINGS)}
    names = lambda some: "、".join(q["name"] for q in some)
    left, papers = len(found[None]), f"开卖前要办：{names(found[GET])}。" if found[GET] else ""
    if found[STOP]:
        answer, reason = NO, f"{'；'.join(q['stop'] for q in found[STOP])}。"
    elif left or found[SEARCH]:
        answer = UNKNOWN
        reason = (papers + (f"还没查：{names(found[SEARCH])}。" if found[SEARCH] else "")
                  + (f"「能不能卖」还有 {left} 个问题没有回答。" if left else ""))
    elif papers:
        answer, reason = PAPERS, papers
    else:
        answer, reason = GO, "证书、品牌和专利这几项没发现问题。这不等于安全，也不等于没有侵权。"
    return {"answer": answer, "title": TITLES[answer], "reason": reason, "left": left}


# ---------------------------------------------------------------------------
# Recalls
# ---------------------------------------------------------------------------
def _why(title, reasons):
    """The reasons one title gives, in Chinese."""
    parts = _WHY.split(title, maxsplit=1)
    said = parts[1].lower() if len(parts) > 1 else ""
    return [name for name, words in reasons.items()
            if re.search(rf"\b(?:{'|'.join(map(re.escape, words))})\b", said)]


def recalls(found, word, since, rules):
    """The recalls since a day that name `word` as a word of its own, one or many: {total,
    reasons: [[name, count]], newest}. `found` is the agency's answer; anything it does not
    say where we expect it raises KeyError, TypeError or ValueError."""
    whole = re.compile(rf"(?<![a-z0-9]){re.escape(word)}(?:s|es)?(?![a-z0-9])")
    kept = {}
    for r in found:
        day, names = date.fromisoformat(r["RecallDate"][:10]), [p["Name"] for p in r["Products"]]
        text = " ".join(" ".join([r["Title"], *(n or "" for n in names)]).lower().split())
        if day >= since and whole.search(text):
            kept[r["RecallID"]] = (day, r)
    rows = sorted(kept.values(), key=lambda x: (x[0], x[1]["RecallID"]), reverse=True)
    counts = {}
    for _day, r in rows:
        for name in _why(r["Title"], rules["reasons"]):
            counts[name] = counts.get(name, 0) + 1
    return {"total": len(rows),
            "reasons": [[n, c] for n, c in sorted(counts.items(), key=lambda x: -x[1])],
            "newest": [{"date": day.isoformat(), "title": r["Title"].strip()[:300],
                        "hazard": " ".join(h["Name"] or "" for h in r["Hazards"]).strip()[:400],
                        "url": r["URL"] if str(r["URL"]).startswith(tuple(rules["pages"])) else None}
                       for day, r in rows[:rules["newest"]]]}
