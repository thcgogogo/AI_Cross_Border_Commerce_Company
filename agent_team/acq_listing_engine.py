"""
acq_listing_engine.py — AI 获客, Amazon: everything about Listing 改进 that is not writing
(design doc: "AI 获客: design of the first six features", step 4). Pure: no database, no
model.

Before a model is asked, this finds the searches that bring orders but are missing from the
listing, and turns pasted reviews into separate texts without the buyers' names. Afterwards it
checks what the model said:

    a quote   must be in one of the reviews, word for word; reviews are counted here
    a number  must be in the product facts, with the same unit
    a claim   ("waterproof", "scratch resistant") must be in the product facts
    a brand   other than the seller's own must not appear
    the text  must follow Amazon's rules for titles, highlights and bullets

A problem is reported, never silently corrected: the seller decides. The word lists and limits
are in acquisition_packs/amazon_listing.yaml.
"""
import re
import unicodedata
from fractions import Fraction

from .acq_amazon_engine import is_brand

PARTS = ("title", "highlights", "bullets")
MUST, HINT = "must", "hint"
CJK = "\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af"
_WORD = re.compile(rf"[{CJK}]+|[^\W\d_{CJK}]+(?:'[^\W\d_{CJK}]+)?|\d+")
_REMOVED = "［已去掉］"
_PRIVATE = re.compile(
    r"https?://\S+|www\.\S+|[\w.+-]+@[\w-]+\.[\w.-]+|\b\d{3}-\d{7}-\d{7}\b"
    r"|(?<![\w.])\+?\d[\d\s().-]{8,}\d(?!\w)", re.I)
_LINK = re.compile(r"https?://|www\.|\b[\w.+-]+@[\w-]+\.\w+|\b[\w-]+\.(?:com|net|org|shop|store)\b",
                   re.I)
_ASIN = re.compile(r"\bB0[A-Z0-9]{8}\b")
_NUMBER = re.compile(r"(?<![\d/])(?:\d+(?:[.,]\d+)*|\.\d+)(?:\s?/\s?\d+)?")
_NOT = re.compile(r"(?:\b(?:not|no|never|isn't|aren't|without)(?: \w+)?\s|[不非没无未])$")


# ---------------------------------------------------------------------------
# Words
# ---------------------------------------------------------------------------
def plain(text):
    """Lower case, straight quotes, hyphens as spaces, single spaces, none beside Chinese."""
    text = unicodedata.normalize("NFKC", text or "").casefold()
    text = text.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    text = " ".join(re.sub(r"[-‐‑–—]", " ", text).split())
    return re.sub(rf"(?<=[{CJK}]) | (?=[{CJK}])", "", text)      # 不含 BPA is 不含BPA


def stem(word):
    """Singular and plural are one word to Amazon."""
    word = word.removesuffix("'s")
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("sses", "shes", "ches", "xes", "zes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def words(text):
    return _WORD.findall(plain(text))


def _alone(phrase):
    """A pattern for a phrase as words of its own. Chinese has no spaces between words."""
    if re.search(rf"[{CJK}]", phrase):
        return re.escape(phrase)
    return rf"(?<![^\W{CJK}]){re.escape(phrase)}(?![^\W{CJK}])"


def _found(phrase, text):
    """Where plain `text` holds plain `phrase`."""
    return re.finditer(_alone(phrase), text)


def _has(phrase, text):
    return next(_found(phrase, text), None) is not None


def _states(phrase, text):
    """The same, but "not waterproof" and 不防水 do not say waterproof."""
    return any(not _NOT.search(text[:m.start()]) for m in _found(phrase, text))


# ---------------------------------------------------------------------------
# Searches that bring orders but are missing from the listing
# ---------------------------------------------------------------------------
def coverage(terms, text, pack, *, others=(), code=None):
    """Which searches the listing text answers. `terms` are {term, ads, queries}: orders by
    source, or None. Returns {missing: [{term, words, ads, queries}], covered, brands}, where
    `brands` are searches for another brand: those words must stay out."""
    small, whole = set(pack["small_words"]), plain(text)
    have = {stem(w) for w in words(text)}
    out = {"missing": [], "covered": 0, "brands": []}
    for row in sorted(terms, key=lambda r: (-max(r["ads"] or 0, r["queries"] or 0), r["term"])):
        if code and code.fullmatch(row["term"]):
            continue
        if is_brand(row["term"].lower(), others):
            out["brands"].append(row["term"])
            continue
        gone = [w for w in dict.fromkeys(words(row["term"])) if w not in small
                and stem(w) not in have and not (re.match(rf"[{CJK}]", w) and w in whole)]
        if gone:
            out["missing"].append({**row, "words": gone})
        else:
            out["covered"] += 1
    return out


# ---------------------------------------------------------------------------
# Reviews
# ---------------------------------------------------------------------------
def read_reviews(text, pack):
    """[{text, stars}] from pasted text: an Amazon page, or one review per paragraph (per
    line when there is no empty line). The names of buyers are dropped."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")      # browsers send \r\n
    lines = [" ".join(line.split()) for line in text.split("\n")]
    stars = [re.compile(p, re.I) for p in pack["reviews"]["star_lines"]]
    if any(p.match(line) for p in stars for line in lines):
        return _from_page(lines, stars, pack)
    blocks, block = [], []
    apart = any(not line for line in "\n".join(lines).strip().split("\n"))
    for line in [*lines, ""]:
        if line:
            block.append(line)
        if block and (not line or not apart):
            blocks.append(block)
            block = []
    out = []
    for block in blocks:
        # "- Anna B." under a review is who wrote it.
        if len(block) > 1 and re.fullmatch(r"[-–—~]\s*\S+(\s\S+){0,2}", block[-1]):
            block = block[:-1]
        out.append({"text": " ".join(block), "stars": None})
    return tidy(out)


def _from_page(lines, stars, pack):
    end = {plain(w) for w in pack["reviews"]["end_lines"]}
    drop = [re.compile(p, re.I) for p in pack["reviews"]["drop_lines"]]
    found, body, header, names, ended = [], None, [], [], True
    for line in lines:
        hit = next((m for p in stars if (m := p.match(line))), None)
        if hit:
            if body is not None and not ended:
                _pop_name(body["lines"], names)
            elif header:
                names.append(header[-1])
            body = {"stars": float(hit[1].replace(",", ".")),
                    "lines": [line[hit.end():].strip()]}
            found.append(body)
            ended, header = False, []
        elif body is None or ended:
            header = [line] if body is None or line else header
        elif plain(line) in end:
            ended, header = True, []
        elif line and not any(p.fullmatch(line) for p in drop):
            body["lines"].append(line)
    names = [n for n in names if len(n) > 1]
    out = []
    for r in found:
        text = " ".join(x for x in r["lines"] if x)
        for name in names:
            # A buyer called Will must not take every "will" with them.
            text = re.sub(_alone(name), _REMOVED, text, flags=re.I if " " in name else 0)
        out.append({"text": text, "stars": r["stars"]})
    return tidy(out)


def _pop_name(lines, names):
    """The next buyer's name ends up under the review before it."""
    if len(lines) > 1 and len(lines[-1]) <= 40 and len(lines[-1].split()) <= 5:
        name = lines.pop()
        names.append(name)
        while len(lines) > 1 and lines[-1] == name:
            lines.pop()


def tidy(reviews, max_chars=1500):
    """Reviews without links, addresses, phone and order numbers, each one once."""
    out, seen = [], set()
    for r in reviews:
        text = " ".join(_PRIVATE.sub(_REMOVED, r["text"]).split())[:max_chars]
        if len(text) > 2 and plain(text) not in seen:
            seen.add(plain(text))
            out.append({"text": text, "stars": r["stars"]})
    return out


def _is_quote(quote, text, least):
    said = words(quote)
    if len(said) < least and not (said and re.match(rf"[{CJK}]{{3}}", said[0])):
        return False
    return _has(plain(quote).strip(" .,!?;:\"'"), plain(text))


def check_points(points, reviews, pack):
    """Keep what the reviews really say: ([{point, product, reviews, quotes}], how many
    points had no true quote). A point is counted by the reviews its true quotes are from.
    `product` is True for a fault better text cannot fix."""
    kept, invented, least = [], 0, pack["rules"]["quote_words"]
    for p in points:
        quotes = {}
        for q in p["quotes"]:
            # The number may be wrong while the words are real, so look everywhere.
            order = sorted(range(len(reviews)), key=lambda i: i + 1 != q["review"])
            at = next((i for i in order if _is_quote(q["text"], reviews[i]["text"], least)), None)
            if at is not None and len(q["text"]) <= pack["rules"]["quote_chars"]:
                quotes.setdefault(at, q["text"].strip())
        if not quotes:
            invented += 1
            continue
        fault = any(_has(plain(w), plain(q)) for q in quotes.values()
                    for w in pack["product_faults"])
        kept.append({"point": p["point"], "product": bool(p["product"] or fault),
                     "reviews": len(quotes), "quotes": list(quotes.values())[:3]})
    kept.sort(key=lambda p: -p["reviews"])
    return kept, invented


def real_brands(names, texts, listing_text, own=()):
    """Brand names a model picked out, when they really are in the searches or reviews and
    are neither the seller's own nor already in the listing."""
    out = []
    for name in names:
        name = plain(name)
        if (name and len(name) <= 60 and name not in out and not is_brand(name, own)
                and not is_brand(plain(listing_text), [name])
                and any(is_brand(plain(t), [name]) for t in texts)):
            out.append(name)
    return out


# ---------------------------------------------------------------------------
# Numbers and claims
# ---------------------------------------------------------------------------
def _units(pack):
    """[(alias, unit)], longest first."""
    return sorted(((a, unit) for unit, names in pack["units"].items() for a in names),
                  key=lambda x: -len(x[0]))


def _unit_after(text, units):
    """The unit right after a number, or None: "6mm", "6 mm", "6-inch", "6 毫米"."""
    rest = text.lstrip(" -")
    for alias, unit in units:
        after = rest[len(alias):][:1]
        if rest.startswith(alias) and (not alias[-1].isalpha() or not after.isalpha()
                                       or re.match(rf"[{CJK}]", alias)):
            if alias == "in" and re.match(r"in[\s-]*\d", rest):
                return None                     # "3 in 1"
            return unit
    return None


def _value(text):
    text = text.replace(" ", "")
    if "/" in text:
        top, under = text.split("/", 1)
        return Fraction(int(top), int(under)) if top.isdigit() and int(under) else None
    if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", text):
        text = text.replace(",", "")
    text = text.replace(",", ".")
    return Fraction(text) if text.count(".") <= 1 else None


def numbers(text, pack, *, facts=False):
    """[(written, value, unit)] of every number in a text. In "72 x 24 inches" both are
    inches. `facts` also reads Chinese numerals, which only ever support a draft."""
    text = re.sub("[，、]", ", ", text).replace("″", '"').replace("”", '"')
    text = unicodedata.normalize("NFKC", text).casefold().replace("\u2044", "/")
    units, found = _units(pack), []
    for m in _NUMBER.finditer(text):
        value, unit = _value(m[0]), _unit_after(text[m.end():], units)
        # "72,24,60" is no number of its own: every piece must hold.
        pieces = [(m[0], value)] if value is not None else [
            (n, Fraction(n)) for n in re.findall(r"\d+", m[0])]
        found += [[written, v, unit, m.start(), m.end()] for written, v in pieces]
    for here, after in zip(reversed(found[:-1]), reversed(found[1:])):
        between = text[here[4]:after[3]]
        if here[2] is None and re.fullmatch(r"\s*[a-z\"]?\s*[x×*~至到-]\s*", between):
            here[2] = after[2]
    for word, value in pack["number_words"].items():
        for m in re.finditer(rf"(?<!\w){word}(?!\w)", text):
            found.append([word, Fraction(value), _unit_after(text[m.end():], units), 0, 0])
    if facts:
        found += [[c, Fraction(pack["fact_numerals"][c]), None, 0, 0] for c in text
                  if c in pack["fact_numerals"]]
    return [(written, value, unit) for written, value, unit, _a, _b in found]


def _number_problems(text, facts, pack):
    known = {}
    for _w, value, unit in numbers("\n".join(facts), pack, facts=True):
        known.setdefault(value, set()).add(unit)
    out = []
    for written, value, unit in numbers(text, pack):
        if value not in known:
            out.append(f"数字 {written}{' ' + unit if unit else ''} 不在商品事实里")
        elif unit and None not in known[value] and unit not in known[value]:
            out.append(f"商品事实里的 {written} 是 {'、'.join(sorted(known[value]))}，"
                       f"这里写成了 {unit}")
    return list(dict.fromkeys(out))


def _claims(text, pack):
    """[(the claim, every way to say it)] found in a plain text."""
    out = []
    for group in pack["claims"]:
        said = next((c for c in group if _states(plain(c), text)), None)
        if said:
            out.append((said, [plain(c) for c in group]))
    small = set(pack["small_words"])
    endings = "|".join(map(re.escape, pack["claim_endings"]))
    for m in re.finditer(rf"(?<!\w)([^\W\d_]+) ({endings})(?!\w)", text):
        if m[1] not in small and m[0] not in pack["not_claims"] and _states(m[0], text) \
                and not any(m[0] in ways for _said, ways in out):
            out.append((m[0], [m[0], *(plain(way.replace("{}", f" {m[1]} "))
                                       for way in pack["claim_endings"][m[2]])]))
    return out


def _claim_problems(text, facts, pack):
    facts = [plain(f) for f in facts]
    return [f"「{said}」不在商品事实里" for said, ways in _claims(plain(text), pack)
            if not any(_states(way, f) for way in ways for f in facts)]


# ---------------------------------------------------------------------------
# The rules
# ---------------------------------------------------------------------------
def _pictures(text):
    """Emoji and other pictures. A degree sign is part of a measurement."""
    return [c for c in text if unicodedata.category(c) in ("So", "Cs", "Co") and c != "°"]


def _line(text, facts, pack, others):
    """Problems any line of a listing can have."""
    low = plain(text)
    out = [(MUST, p) for p in _number_problems(text, facts, pack)
           + _claim_problems(text, facts, pack)]
    for reason, phrases in pack["phrases"].items():
        said = next((p for p in phrases if _has(plain(p), low)), None)
        if said:
            out.append((MUST, f"{reason}：「{said}」"))
    brand = next((b for b in others if is_brand(low, [b])), None)
    if brand:
        out.append((MUST, f"出现了别的品牌：{brand}"))
    if _LINK.search(text):
        out.append((MUST, "不能写网址或联系方式"))
    if _ASIN.search(text):
        out.append((MUST, "不能写 ASIN"))
    return out


def _symbols(text, refused):
    return "".join(dict.fromkeys([c for c in text if c in refused] + _pictures(text)))


def _title(title, facts, pack, others, own):
    rules, out = pack["rules"], []
    if not title:
        return [(MUST, "标题是空的")]
    if len(title) > rules["title_chars"]:
        out.append((MUST, f"{len(title)} 个字符，超过 {rules['title_chars']} 个"))
    bare = title
    for word in own:                          # a symbol inside the brand name is allowed
        bare = re.sub(re.escape(word), " ", bare, flags=re.I)
    bad = _symbols(bare, rules["title_symbols"])
    if bad:
        out.append((MUST, f"Amazon 不允许这些符号：{' '.join(bad)}"))
    counts, small = {}, set(pack["small_words"])
    for w in words(title):
        if len(w) > 1 and not w.isdigit() and w not in small:
            counts[stem(w)] = counts.get(stem(w), 0) + 1
    many = [w for w, n in counts.items() if n > rules["title_repeats"]]
    if many:
        out.append((MUST, f"同一个词最多出现 {rules['title_repeats']} 次（单复数算同一个）：{'、'.join(many)}"))
    return out + _line(title, facts, pack, others)


def _bullet(text, facts, pack, others):
    rules, out = pack["rules"], []
    if len(text) <= rules["bullet_more_than"]:
        out.append((MUST, f"太短，要多于 {rules['bullet_more_than']} 个字符"))
    if len(text) >= rules["bullet_fewer_than"]:
        out.append((MUST, f"{len(text)} 个字符，要少于 {rules['bullet_fewer_than']} 个"))
    bad = _symbols(text, rules["bullet_symbols"])
    if bad:
        out.append((MUST, f"Amazon 不允许这些符号：{' '.join(bad)}"))
    if text[:1].islower():
        out.append((HINT, "建议用大写字母开头"))
    if text.endswith((".", ";", "。", "；")):
        out.append((HINT, "建议去掉句尾的标点"))
    if len(re.findall(r"\b[A-Z]{5,}\b", text)) > 1:
        out.append((HINT, "不要整词大写"))
    return out + _line(text, facts, pack, others)


def check(listing, facts, pack, *, others=(), own=()):
    """What is wrong with a listing {title, highlights, bullets: [...]}. Returns {title,
    highlights, bullets: [per bullet], all, must}: lists of {level, text}, and how many
    problems must be fixed."""
    rules = pack["rules"]
    highlights, bullets = listing["highlights"], listing["bullets"]
    high = []
    if len(highlights) > rules["highlights_chars"]:
        high.append((MUST, f"{len(highlights)} 个字符，超过 {rules['highlights_chars']} 个"))
    bad = _symbols(highlights, rules["bullet_symbols"])
    if bad:
        high.append((MUST, f"Amazon 不允许这些符号：{' '.join(bad)}"))
    whole = []
    if len(bullets) < rules["bullets_min"]:
        whole.append((MUST, f"五点描述至少要 {rules['bullets_min']} 条"))
    if len(bullets) > rules["bullets_max"]:
        whole.append((MUST, f"五点描述最多 {rules['bullets_max']} 条"))
    if len({plain(b) for b in bullets}) < len(bullets):
        whole.append((MUST, "有两条五点描述是一样的"))
    if sum(map(len, bullets)) >= rules["bullets_total"]:
        whole.append((HINT, f"五点描述合计建议少于 {rules['bullets_total']:,} 个字符"))
    found = {"title": _title(listing["title"], facts, pack, others, own),
             "highlights": high + _line(highlights, facts, pack, others),
             "bullets": [_bullet(b, facts, pack, others) for b in bullets], "all": whole}
    must = sum(level == MUST for group in (found["title"], found["highlights"], whole,
                                           *found["bullets"]) for level, _t in group)

    def shown(group):
        return [{"level": level, "text": text} for level, text in group]

    return {"title": shown(found["title"]), "highlights": shown(found["highlights"]),
            "bullets": [shown(b) for b in found["bullets"]], "all": shown(whole), "must": must}
