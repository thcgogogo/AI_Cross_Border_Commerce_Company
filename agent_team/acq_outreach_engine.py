"""
acq_outreach_engine.py — AI 获客, TikTok Shop: everything about 邀请与样品跟进 that is not
stored or written by a model (design doc: "AI 获客: design of the first six features", step
6). Pure: no database, no model.

`follow` says where a creator stands today and whether the seller should write:

    invite    on the list, not contacted yet
    reminder  no reply 3 days after the invitation. Still none 3 days later: closed
    checkin   a sample arrived 14 days ago and nothing was posted
    样品落空   the same after 30 days

No file lists a creator's videos, but the order file names the video, live or showcase each
order came from. An order from a post first seen after the invitation or the sample therefore
shows that something was posted (`first_post`). Everything else the seller marks.

`check` reads a message before it is sent. The model may only repeat what the seller typed in:
the product facts, the commission and the sample offer. Problems are shown, never fixed here.
"""
import re
from datetime import timedelta
from decimal import Decimal
from fractions import Fraction

from . import acq_listing_engine as texts
from .acq_listing_engine import HINT, MUST, numbers, plain

INVITE, REMINDER, CHECKIN = "invite", "reminder", "checkin"
STEPS = {CHECKIN: "问问样品", REMINDER: "提醒一次", INVITE: "发邀请"}      # most urgent first

# Where a creator stands. The first six are stored; the rest follow from the dates.
TO_CONTACT, CONTACTED, REPLIED, SAMPLED, POSTED, ENDED = (
    "to_contact", "contacted", "replied", "sampled", "posted", "ended")
NO_REPLY, LOST, SELLING = "no_reply", "lost", "selling"
STAGES = {TO_CONTACT: "待联系", CONTACTED: "等回复", REPLIED: "已回复", SAMPLED: "等视频",
          POSTED: "已发视频", ENDED: "已结束", NO_REPLY: "没有回复", LOST: "样品落空",
          SELLING: "已经带货"}
OVER = (POSTED, ENDED, NO_REPLY, LOST, SELLING)           # nothing left to wait for
TALKED = (REPLIED, SAMPLED, POSTED)                       # the creator has answered

_SENTENCE = re.compile(r"(?<!\d)[.!?]|[.!?](?!\d)|[。！？；;\n]")
_BLANK = re.compile(r"\[[^\]\n]*\]|\{[^}\n]*\}|<[^>\n]*>|【[^】\n]*】|_{3,}")
_QUOTE = re.compile(r"(?<![\d\w])\"([^\"\n]+)\"|“([^”\n]+)”|「([^」\n]+)」")
# "one free sample" is an offer, "latex free" a claim.
_GIFT = re.compile(r"(?<!\w)free(?= of charge|(?: \w+){0,3} (?:sample|unit|product|item)s?(?!\w))")
_PHONE = re.compile(r"(?<![\w.])\+?\d[\d\s().-]{7,}\d(?!\w)")


# ---------------------------------------------------------------------------
# Who to write to
# ---------------------------------------------------------------------------
def follow(c, today, rules):
    """{stage, step, due}: where a creator stands, the message to send now (None: nothing),
    and the day something is next. `c` has state, last_contact_on, reminders, delivered_on,
    posted_on (from `first_post`), and `unanswered`: messages sent without any reply."""
    state = c["state"]
    out = {"stage": state, "step": None, "due": None}
    if state == TO_CONTACT:
        return {**out, "step": INVITE}
    if state in (CONTACTED, REPLIED, SAMPLED) and c["posted_on"]:
        return {**out, "stage": SELLING}
    if state == CONTACTED:
        again = c["reminders"] < rules["reminders"] and c["unanswered"] < rules["unanswered_max"]
        due = c["last_contact_on"] + timedelta(
            days=rules["remind_days"] if again else rules["close_days"])
        if today < due:
            return {**out, "due": due}
        return {**out, "step": REMINDER} if again else {**out, "stage": NO_REPLY}
    if state == SAMPLED:
        if today >= c["delivered_on"] + timedelta(days=rules["lost_days"]):
            return {**out, "stage": LOST}
        asked = c["reminders"] >= rules["reminders"]
        due = c["delivered_on"] + timedelta(
            days=rules["lost_days"] if asked else rules["checkin_days"])
        return {**out, "due": due} if today < due else {**out, "step": CHECKIN}
    return out


def first_post(orders, product_id, since, not_posts):
    """The day of the first order that shows a new post for the product after `since`, or
    None. `orders` are one creator's {product_id, content_id, content_type, first}, where
    `first` is the first order day of that content. An old video that keeps selling is no
    new post; orders without a content ID only count when there were none before."""
    seen, skip = {}, {plain(w) for w in not_posts}
    for o in orders:
        key = o["content_id"] or ("", o["product_id"])
        seen[key] = min(seen.get(key, o["first"]), o["first"])
    days = [o["first"] for o in orders
            if o["product_id"] == product_id and plain(o["content_type"]) not in skip
            and seen[o["content_id"] or ("", o["product_id"])] > since]
    return min(days, default=None)


def week_start(now, rules):
    """The last weekly refresh of the invitation quota. Times are in UTC."""
    weekday, hour = rules["week_starts"]
    start = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    start -= timedelta(days=(start.weekday() - weekday) % 7)
    return start if start <= now else start - timedelta(days=7)


def quota(sent, now, limit, rules):
    """What is used of the invitation quota. `sent` are (creator, when) of messages to
    creators who had not answered; one creator counts once a week, also when reminded."""
    start = week_start(now, rules)
    week = len({who for who, when in sent if when >= start})
    day = len({who for who, when in sent if when > now - timedelta(days=1)})
    left = rules["daily_max"] - day
    if limit is not None:
        left = min(left, limit - week)
    return {"week": week, "limit": limit, "day": day, "daily_max": rules["daily_max"],
            "left": max(left, 0), "resets": start + timedelta(days=7)}


# ---------------------------------------------------------------------------
# What a message may say
# ---------------------------------------------------------------------------
def _said(phrases, text):
    """The first of the phrases that plain `text` has. Only the start must be a word's start:
    "samples" says sample, "learn" does not say earn."""
    for phrase in phrases:
        low = plain(phrase)
        if re.search((r"(?<!\w)" if low[:1].isascii() else "") + re.escape(low), text):
            return phrase
    return None


def percent(value):
    """15 or 12.5, without a useless zero."""
    return f"{Decimal(value).normalize():f}"


def _wrong_rate(text, rate, facts, pack, words_pack):
    """A rate in a sentence about pay that is not the one offered, as written, or None. A
    percentage of the product itself ("20% cotton") may stand beside the right one."""
    known = {value for _w, value, unit in numbers("\n".join(facts), words_pack) if unit == "%"}
    for sentence in _SENTENCE.split(text):
        if _said(pack["commission_words"], plain(sentence)):
            rates = [(w, v) for w, v, unit in numbers(sentence, words_pack) if unit == "%"]
            right = any(v == rate for _w, v in rates)
            for written, value in rates:
                if value != rate and not (right and value in known):
                    return written
    return None


def _claims(low, facts, pack, words_pack):
    """Claims about the product that the facts do not make. "Your sample has been approved"
    is not one."""
    ends = words_pack["claim_endings"]
    allowed = [*words_pack["not_claims"], *pack["not_claims"]]
    rest = {**words_pack, "not_claims": allowed,
            "claim_endings": {k: v for k, v in ends.items() if k != "free"}}
    free = {**words_pack, "not_claims": allowed, "claim_endings": {"free": ends["free"]}}
    return [*texts._claim_problems(low, facts, rest),
            *texts._claim_problems(_GIFT.sub(" ", low), facts, free)]


def check(text, kind, offer, material, handle, pack, words_pack):
    """What is wrong with one message: [{level, text}]. `offer` is {commission_pct, sample}
    or None when nothing was offered here, `material` {facts, note, language}, and
    `words_pack` holds the claims and units of amazon_listing.yaml."""
    rules, out = pack["rules"], []
    if not text.strip():
        return [{"level": MUST, "text": "消息是空的"}]
    if len(text) > rules["message_chars"]:
        out.append((MUST, f"{len(text)} 个字符，超过 {rules['message_chars']} 个"))
    # A creator called mia2024 brings no number into the message.
    body = re.sub(rf"@?(?<!\w){re.escape(handle)}(?!\w)", " ", text, flags=re.I)
    low, facts, note = plain(body), material["facts"], material["note"]
    rate = Fraction(Decimal(offer["commission_pct"])) if offer else None
    wrong = None
    shown = percent(offer["commission_pct"]) if offer else ""
    sample = kind == CHECKIN or bool(offer and offer["sample"])
    if offer:
        wrong = _wrong_rate(body, rate, facts, pack, words_pack)
        if wrong:
            out.append((MUST, f"佣金写成了 {wrong}%，你设的是 {shown}%"))
        elif kind == INVITE and not any(v == rate and unit == "%" for _w, v, unit in
                                        numbers(body, words_pack)):
            out.append((HINT, f"没有写佣金 {shown}%"))
    elif _said(pack["commission_words"], low):
        out.append((MUST, "你没有在这里设佣金，不能写"))
    if not sample and _said(pack["sample_words"], low):
        out.append((MUST, "你没有选「送免费样品」，不能写样品"))
    if sample and kind == INVITE and not _said(pack["sample_words"], low):
        out.append((HINT, "没有写可以送样品"))
    given = [*facts, note, *([f"{shown}%"] if offer else []), *(["1"] if sample else [])]
    out += [(MUST, p) for p in texts._number_problems(body, given, words_pack)
            if not (wrong and p.startswith(f"数字 {wrong} %"))]
    out += [(MUST, p) for p in _claims(low, facts, pack, words_pack)]
    backed = plain("\n".join([*facts, note]))
    for reason, phrases in pack["promises"].items():
        said = _said([p for p in phrases if not _said([p], backed)], low)
        if said:
            out.append((MUST, f"{reason}：「{said}」"))
    said = _said(pack["opinions"], low)
    if said:
        out.append((MUST, f"不能要求对方说好话：「{said}」"))
    for m in _QUOTE.finditer(body):
        quote = next(g for g in m.groups() if g)
        if len(texts.words(quote)) > 1 and plain(quote).strip(" .,!?") not in backed:
            out.append((MUST, f"引用的话不在商品事实里：「{quote[:40]}」"))
    contact = _said(pack["contact_words"], low)
    if texts._LINK.search(body) or _PHONE.search(body) or contact:
        out.append((MUST, "不能写网址或 TikTok 以外的联系方式" + (f"：「{contact}」" if contact else "")))
    blank = _BLANK.search(body)
    if blank:
        out.append((MUST, f"还有没填的地方：{blank[0][:30]}"))
    if material["language"] not in pack["checked_languages"]:
        out.append((HINT, "这种语言只能检查数字、佣金、样品和联系方式，功能和认证的说法请自己核对"))
    return [{"level": level, "text": t} for level, t in dict.fromkeys(out)]
