"""
acq_pictures_engine.py — AI 获客: 商品图片, the pictures of a product made from the seller's own
photos. Pure: no database, no files, no model.

    measure   how sharp, bright and large a photo is; the page ranks and warns, the seller decides
    outline   the product cut out of a plain background, as a suggestion the seller checks
    plan      which pictures a store gets, and why a picture is left out
    render    one finished picture

No pixel of the product is invented: it is cut out, made smaller and put on white. It is never made
larger, which Amazon refuses. Text is only ever set beside the product, and it goes through the
same fact check as a listing. Limits and store rules are in acquisition_packs/product_pictures.yaml.
"""
import io
import re
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from . import acq_listing_engine as texts

MUST, HINT = texts.MUST, texts.HINT
MAIN, SIZE, TEXT, PHOTO = "main", "size", "text", "photo"
FRONT, CONTENTS, USE, DETAIL = "front", "contents", "use", "detail"
INK, LINE = (26, 26, 26), (90, 90, 90)
NEAR = 18       # a colour this close (0-255) to the background is background
LUMA = np.array([.299, .587, .114], dtype=np.float32)
CM_PER_INCH = Decimal("2.54")


# ---------------------------------------------------------------------------
# Measuring a photo
# ---------------------------------------------------------------------------
def shrink(image, longest):
    """The picture at most `longest` pixels long. Never enlarged."""
    scale = longest / max(image.size)
    if scale >= 1:
        return image
    return image.resize(tuple(max(1, round(n * scale)) for n in image.size), Image.LANCZOS)


def _box_blur(grey, axis, n=9):
    pad = [(n // 2 + 1, n // 2) if a == axis else (0, 0) for a in (0, 1)]
    total = np.pad(grey, pad, mode="edge").cumsum(axis=axis, dtype=np.float64)
    size = total.shape[axis]
    return (np.take(total, range(n, size), axis) - np.take(total, range(size - n), axis)) / n


def blur(grey):
    """0 is sharp, 1 is blurred: blurring a sharp picture once more changes it a lot, blurring
    a blurred one hardly (Crete et al. 2007)."""
    worst = 0.0
    for axis in (0, 1):
        steps = np.abs(np.diff(grey, axis=axis))
        after = np.abs(np.diff(_box_blur(grey, axis), axis=axis))
        total = float(steps.sum())
        worst = max(worst, 1 - float(np.maximum(steps - after, 0).sum()) / total if total else 1)
    return worst


def fingerprint(image):
    """64 bits that stay the same when a picture is saved again or made smaller."""
    small = np.asarray(image.convert("L").resize((9, 8), Image.LANCZOS)).astype(int)
    return "".join("1" if bit else "0" for bit in (small[:, 1:] > small[:, :-1]).ravel())


def measure(image, rules):
    """What the page says about an RGB photo before anybody looks at it."""
    pixels = np.asarray(shrink(image, rules["work_px"])).astype(np.float32)
    grey = pixels @ LUMA
    spread = pixels.max(axis=2) - pixels.min(axis=2)
    return {"blur": round(blur(grey), 3), "light": round(float(np.percentile(grey, 95))),
            "grey": bool(np.percentile(spread, 99.9) <= 3), "hash": fingerprint(image)}


def warnings(photo, rules):
    """Problems of one photo, as the page shows them."""
    out = []
    if photo["blur"] > rules["blur_max"]:
        out.append("看起来不清晰")
    if photo["light"] < rules["dark_max"]:
        out.append("太暗")
    if photo["grey"]:
        out.append("是黑白照片")
    return out


def rank(photos, rules):
    """Photo ids, best first: fewest warnings, then the most pixels of up to `keep_px`, then the
    sharpest."""
    return [p["id"] for p in sorted(photos, key=lambda p: (
        len(warnings(p, rules)), -max(p["size"]), p["blur"], p["id"]))]


def twins(photos, rules):
    """{id: the earlier photo that is nearly the same picture}."""
    out = {}
    for i, p in enumerate(photos):
        for q in photos[:i]:
            if sum(a != b for a, b in zip(p["hash"], q["hash"])) <= rules["same_hash"]:
                out[p["id"]] = q["id"]
                break
    return out


# ---------------------------------------------------------------------------
# Outlines
# ---------------------------------------------------------------------------
def spread(free, seeds):
    """The part of `free` connected to `seeds`, row by row and column by column."""
    got = seeds & free
    count = -1
    while count != (count := int(got.sum())):
        for _turn in (0, 1):
            start = np.zeros(free.shape, bool)
            start[:, 0] = True
            runs = np.cumsum((~free | start).ravel()).reshape(free.shape)
            hit = np.zeros(int(runs[-1, -1]) + 1, bool)
            hit[runs[got]] = True
            got = hit[runs] & free
            free, got = np.ascontiguousarray(free.T), np.ascontiguousarray(got.T)
    return got


def _frame(shape, width):
    out = np.ones(shape, bool)
    out[width:-width, width:-width] = False
    return out


def _filter(mask, *filters):
    image = Image.fromarray(mask.astype(np.uint8) * 255)
    for f in filters:
        image = image.filter(f)
    return np.asarray(image) > 127


def _off_background(pixels, frame, rules):
    """(how, True where a pixel cannot be background), or (None, None) when it is not plain."""
    h, w = frame.shape
    white = pixels.min(axis=2) >= rules["white_from"]
    n = max(4, round(min(h, w) * .03))
    corners = [white[a, b].mean() for a in (slice(n), slice(-n, None))
               for b in (slice(n), slice(-n, None))]
    if sum(c >= .98 for c in corners) >= 2:             # a ball may touch all four sides
        return "white", ~white
    # A smooth background: one curved surface per colour, fitted to the edge of the photo. A
    # product that touches the edge is left out of the second and third fit.
    y, x = np.mgrid[0:h, 0:w].astype(np.float32) / max(h, w)
    terms = np.stack([np.ones_like(x), x, y, x * y, x * x, y * y], axis=2)
    at, edge = terms[frame], pixels[frame]
    keep = np.ones(len(edge), bool)
    for _again in range(3):
        fit = np.linalg.lstsq(at[keep], edge[keep], rcond=None)[0].astype(np.float32)
        gap = np.abs(edge - at @ fit).max(axis=1)
        keep = gap <= max(NEAR, float(np.median(gap)) * 2)
        if keep.mean() < rules["edge_plain"]:
            return None, None
    rough = float(gap[keep].std())
    if rough > rules["rough_max"]:
        return None, None
    return "plain", np.abs(pixels - terms @ fit).max(axis=2) > max(NEAR, 4 * rough)


def suggest(image, rules):
    """(how, mask as a bool array) for an RGB photo at `work_px`, or (None, None) when the
    background is not plain. A soft shadow or a product as white as the background can come out
    wrong, so nothing is made from an outline before the seller has checked it."""
    pixels = np.asarray(image).astype(np.float32)
    frame = _frame(pixels.shape[:2], max(4, round(min(image.size) * .03)))
    how, product = _off_background(pixels, frame, rules)
    if how is None:
        return None, None
    product = _filter(product, ImageFilter.MedianFilter(5))
    edge = _frame(product.shape, 1)
    mask = ~spread(~product, edge)
    # Dust has no solid middle. Thin parts of the product hang on to one and stay.
    mask = spread(mask, _filter(mask, ImageFilter.MinFilter(9)))
    mask = _filter(mask, ImageFilter.MinFilter(3))      # the last pixel is half background
    if not .01 <= mask.mean() <= .95 or mask[edge].mean() > .6:
        return None, None
    return how, mask


def colours(image, mask):
    """Shares of the product's colours: twelve hues and one for black, grey and white."""
    pixels = np.asarray(image)[mask].astype(np.float32)[::7]
    top, low = pixels.max(axis=1), pixels.min(axis=1)
    gap = top - low
    plain = (gap < 30) | (gap < .2 * top)
    r, g, b = pixels[~plain].T
    top, gap = top[~plain], gap[~plain]
    hue = np.where(top == r, (g - b) / gap % 6, np.where(top == g, (b - r) / gap + 2,
                                                       (r - g) / gap + 4)) * 2
    low_bin = np.floor(hue).astype(int)
    part = hue - low_bin                               # shared between two neighbours
    bins = np.bincount(low_bin % 12, 1 - part, 12) + np.bincount((low_bin + 1) % 12, part, 12)
    whole = max(len(pixels), 1)
    return [round(float(v) / whole, 3) for v in [*bins, plain.sum()]]


def outline(image, mask):
    """What is kept about an outline: the product's box as shares of the photo, and colours."""
    ys, xs = np.nonzero(mask)
    h, w = mask.shape
    return {"box": [round(float(v), 5) for v in (xs.min() / w, ys.min() / h,
                                                 (xs.max() + 1) / w, (ys.max() + 1) / h)],
            "touches": bool(mask[_frame(mask.shape, 1)].any()),
            "colours": colours(image, mask)}


def alike(a, b):
    return sum(min(x, y) for x, y in zip(a, b))


# ---------------------------------------------------------------------------
# What the seller types in
# ---------------------------------------------------------------------------
def inches_and_cm(value, unit):
    """"10.2 in (26 cm)". The typed number is kept, the other one is worked out."""
    value = Decimal(value)
    other = value * CM_PER_INCH if unit == "in" else value / CM_PER_INCH

    def short(n):
        n = n.quantize(Decimal("0.1"), ROUND_HALF_UP).normalize()
        return f"{n:f}"

    typed = f"{value.normalize():f}"
    return f"{typed} in ({short(other)} cm)" if unit == "in" else f"{short(other)} in ({typed} cm)"


def text_problems(text, facts, others, pack, words_pack):
    """Why a line may not stand in a picture: [text]. `words_pack` is amazon_listing.yaml."""
    out = [f"图片里的文字太长，最多 {pack['rules']['text_chars']} 个字符"] \
        if len(text) > pack["rules"]["text_chars"] else []
    odd = "".join(dict.fromkeys(c for c in text if not drawable(c)))
    if odd:
        out.append(f"图片里的文字只能用英文字母、数字和常用标点，这些写不出来：{odd[:20]}")
    elif not out and _fit(text) is None:
        out.append("这句话放不下，请写短一点，或者把长词拆开")
    if re.search(r"[$€£¥]", text):
        out.append("不能写价格或促销")
    low = texts.plain(text)
    for reason, phrases in pack["picture_words"].items():
        said = next((p for p in phrases if texts._has(texts.plain(p), low)), None)
        if said:
            out.append(f"{reason}：「{said}」")
    out += [t for level, t in texts._line(text, facts, words_pack, others) if level == MUST]
    return list(dict.fromkeys(out))


# ---------------------------------------------------------------------------
# Which pictures a store gets
# ---------------------------------------------------------------------------
def main_photo(photos, chosen, rules):
    """The photo of the main picture: the seller's choice, else the best one from the front."""
    by_id = {p["id"]: p for p in photos}
    if chosen in by_id:
        return by_id[chosen]
    best = [by_id[i] for i in rank(photos, rules) if by_id[i]["angle"] == FRONT]
    return next((p for p in best if p["outline"] and p["outline"]["ok"]), best[0] if best else None)


def _cut(photo):
    return photo["outline"] if photo["outline"] and photo["outline"]["ok"] else None


def _product_px(photo):
    """Width and height of the cut-out product in the kept photo."""
    x0, y0, x1, y1 = photo["outline"]["box"]
    return (x1 - x0) * photo["size"][0], (y1 - y0) * photo["size"][1]


def _canvas(photo, side, fill):
    """Side of the white square on which the product is as large as `fill`, never enlarged."""
    return min(side, int(max(_product_px(photo)) / fill))


def _photo_size(photo, store):
    if _cut(photo):
        return [_canvas(photo, store["side"], store["fill"])] * 2
    w, h = photo["size"]
    if store.get("square"):
        return [min(w, h, store["side"])] * 2
    scale = min(1, store["side"] / max(w, h))
    return [round(w * scale), round(h * scale)]


def _too_small(size, store):
    if max(size) < store.get("min_long", 1):
        return f"只有 {max(size)} 像素，{store['label']} 最少要 {store['min_long']}"
    if min(size) < store.get("min_short", 1):
        return f"只有 {min(size)} 像素，{store['label']} 最少要 {store['min_short']}"
    return ""


def _marks(photo):
    if photo["marks"] is None:
        return "先回答照片上有没有后加的文字、logo、边框或水印"
    return "照片上有后加的文字、logo、边框或水印" if photo["marks"] else ""


def _main(photo, store):
    """(picture, why there is none)."""
    if photo is None:
        return None, "还没有正面照。请把一张照片的角度选成「正面」"
    if not _cut(photo):
        return None, "先检查这张照片的轮廓"
    why = _marks(photo)
    if not why and store.get("front_main") and photo["angle"] != FRONT:
        why = f"{store['label']} 的主图必须是正面照"
    if not why and store.get("colour_only") and photo["grey"]:
        why = f"{store['label']} 不接受黑白照片"
    size = [_canvas(photo, store["side"], store["fill"])] * 2
    why = why or _too_small(size, store)
    return (None, why) if why else ({"kind": MAIN, "photo": photo["id"], "size": size}, "")


def _size_picture(photo, details, store, rules):
    if not details["height"] or not details["width"]:
        return None, "填了高和宽才能做"
    if photo is None or not _cut(photo):
        return None, "先选一张照片，并检查它的轮廓"
    wide, tall = _product_px(photo)
    typed = float(Decimal(details["height"]) / Decimal(details["width"]))
    if abs(typed * wide / tall - 1) > rules["ratio_off"]:
        return None, "填的高和宽跟照片里的形状对不上。请检查数字，或者换一张正对着商品拍的照片"
    side = max(1000, _canvas(photo, store["side"], rules["size_fill"]))
    return {"kind": SIZE, "photo": photo["id"], "size": [side, side]}, ""


def _plain(photo, store, seen, twin):
    if store.get("one_per_angle"):
        if not photo["angle"]:
            return None, "先选这张照片的角度"
        if photo["angle"] in seen:
            return None, f"{store['label']} 不允许同一个角度的两张图"
        if twin:
            return None, "和另一张照片几乎一样"
    if store.get("colour_only") and photo["grey"]:
        return None, f"{store['label']} 不接受黑白照片"
    why = "" if store["text"] else _marks(photo)
    size = _photo_size(photo, store)
    why = why or _too_small(size, store)
    return (None, why) if why else ({"kind": PHOTO, "photo": photo["id"], "size": size}, "")


def _name(at, store, product_id):
    """Amazon's bulk upload reads the product and the place of a picture from its name."""
    if store.get("main_name"):
        part = f"{store['other_name']}{at:02}" if at else store["main_name"]
        return f"{product_id}.{part}.jpg" if product_id else f"{part}.jpg"
    return f"{at + 1:02}.jpg"


def plan(store_key, photos, details, text_lines, pack, product_id=""):
    """{pictures: [{kind, photo, size, name, hints, text?}], left_out: [{what, photo, why}],
    main: bool} for one store. `photos` are the stored photos; `text_lines` are {photo, text,
    problems}; `product_id` is the ASIN, or "" when the store does not know it."""
    rules = pack["rules"]
    store = {**pack["stores"][store_key], "fill": rules["fill"]}
    by_id, same = {p["id"]: p for p in photos}, twins(photos, rules)
    order = {i: at for at, i in enumerate(rank(photos, rules))}
    main = main_photo(photos, details["main"], rules)
    pictures, left_out = [], []

    def put(found, what, photo=None, **more):
        picture, why = found
        if picture:
            pictures.append({**picture, **more})
        else:
            left_out.append({"what": what, "photo": photo and photo["id"], "why": why})

    put(_main(main, store), "主图", main)
    has_main, used = bool(pictures), {main["id"]} if main else set()
    seen = {main["angle"]} & set(pack["one_each"]) if main else set()
    if main and not has_main and not _cut(main):
        used, seen = set(), set()                       # it can still be a plain photo
    size_photo = by_id.get(details["size_photo"]) or main

    def drawn():
        """The pictures with something written on them."""
        wanted = bool(details["height"] or details["width"])
        if not store["text"]:
            if wanted or text_lines:
                left_out.append({"what": "尺寸图和文字图", "photo": None,
                                 "why": f"{store['label']} 不允许在图片上加文字"})
            return
        if wanted:
            put(_size_picture(size_photo, details, store, rules), "尺寸图", size_photo)
        for line in text_lines:
            photo = by_id.get(line["photo"])
            why = "；".join(line["problems"]) or ("" if photo else "先给这句话选一张照片")
            side = store["side"] if photo is None else max(
                1000, min(store["side"], int(max(_product_px(photo) if _cut(photo)
                                                else photo["size"]) / .72)))
            put((None, why) if why else ({"kind": TEXT, "photo": photo["id"],
                                          "size": [side, side]}, ""),
                f"文字图「{line['text']}」", photo, text=line["text"])
            if not why:
                used.add(photo["id"])

    def plain(angles):
        for p in sorted(photos, key=lambda p: order[p["id"]]):
            if p["id"] in used or p["angle"] not in angles:
                continue
            before = len(pictures)
            put(_plain(p, store, seen, same.get(p["id"])), "照片", p)
            if len(pictures) > before and p["angle"] in pack["one_each"]:
                seen.add(p["angle"])

    drawn_first = len(pictures)
    plain([USE])
    scenes, pictures[drawn_first:] = pictures[drawn_first:], []
    drawn()
    pictures[drawn_first:drawn_first] = scenes
    plain([CONTENTS])
    for angle in pack["angles"]:
        if angle not in (USE, CONTENTS, DETAIL):
            plain([angle])
    plain([DETAIL, None])
    most = store.get("max_pictures", len(pictures))
    for extra in pictures[most:]:
        left_out.append({"what": "照片", "photo": extra["photo"],
                         "why": f"{store['label']} 最多 {most} 张"})
    del pictures[most:]
    lead = _cut(main) if main else None
    for at, picture in enumerate(pictures):
        photo, hints = by_id[picture["photo"]], []
        hints += warnings(photo, rules)
        if store.get("zoom_px") and max(picture["size"]) < store["zoom_px"]:
            hints.append(f"不到 {store['zoom_px']:,} 像素，买家不能放大看")
        if picture["kind"] != PHOTO and _cut(photo) and photo["outline"]["touches"]:
            hints.append("商品贴着照片的边，请确认没有被切掉")
        if picture["kind"] == PHOTO and same.get(photo["id"]):
            hints.append("和另一张照片几乎一样")
        # An outline nobody has checked yet is good enough for a question.
        if lead and photo is not main and photo["outline"] and alike(
                photo["outline"]["colours"], lead["colours"]) < rules["same_colour"]:
            hints.append("颜色跟主图不一样，请确认是同一款")
        picture.update(name=_name(at if has_main else at + 1, store, product_id), hints=hints)
    return {"pictures": pictures, "left_out": left_out, "main": has_main}


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------
def _font(size):
    return ImageFont.load_default(size)                 # comes with Pillow (Aileron, CC0)


@lru_cache(maxsize=1024)
def drawable(char):
    """Whether the font has this character. A missing one would be drawn as an empty box."""
    if char == " ":
        return True
    font = _font(40)
    here, box = font.getmask(char), font.getmask("\uffff")
    return char.isprintable() and here.size != (0, 0) and not (
        here.size == box.size and bytes(here) == bytes(box))


def cut_out(photo, mask, alpha=None):
    """(the product, how solid each pixel is), both cropped to the product. `mask` is the
    seller's outline at any size, `alpha` what a transparent file says itself."""
    solid = mask.resize(photo.size, Image.BICUBIC) if mask is not None else alpha
    if mask is not None and alpha is not None:
        solid = Image.fromarray(np.minimum(np.asarray(solid), np.asarray(alpha)))
    box = solid.point(lambda v: 255 if v > 127 else 0).getbbox()
    return photo.crop(box), solid.crop(box)


def place(canvas, product, solid, box):
    """Put the product in the middle of `box` as large as it fits, never enlarged. Returns
    where it went."""
    x0, y0, x1, y1 = box
    scale = min(1, (x1 - x0) / product.width, (y1 - y0) / product.height)
    size = tuple(max(1, round(n * scale)) for n in product.size)
    if size != product.size:
        product = product.resize(size, Image.LANCZOS)
        solid = solid.resize(size, Image.LANCZOS) if solid is not None else None
    at = (round((x0 + x1 - size[0]) / 2), round((y0 + y1 - size[1]) / 2))
    canvas.paste(product, at, solid)
    return (*at, at[0] + size[0], at[1] + size[1])


def _wrap(text, font, width, stroke):
    lines, line = [], ""
    for word in text.split():
        longer = f"{line} {word}".strip()
        if line and font.getlength(longer) + 2 * stroke > width:
            lines.append(line)
            line = word
        else:
            line = longer
    return [*lines, line]


def _fit(text):
    """(share of the picture's height, lines) of the largest letters that fit, or None. The
    smallest ones are about 15 pixels tall when a phone shows the picture 360 pixels wide."""
    side = 2000                                         # the same line breaks at every size
    for part in (.075, .066, .058, .05, .043):
        font, stroke = _font(side * part), side * part / 45
        lines = _wrap(text, font, side * .88, stroke)
        if len(lines) <= (2 if part > .05 else 3) and all(
                font.getlength(x) + 2 * stroke <= side * .88 for x in lines):
            return part, lines
    return None


def _headline(canvas, text):
    """One to three lines at the top. Returns where they end."""
    side, draw = canvas.width, ImageDraw.Draw(canvas)
    part, lines = _fit(text)
    size, y = side * part, side * .06
    font, stroke = _font(size), max(1, round(size / 45))
    for line in lines:
        draw.text((side / 2, y), line, font=font, fill=INK, anchor="ma", stroke_width=stroke,
                  stroke_fill=INK)
        y += size * 1.25
    return round(y)


def _measured(canvas, box, details):
    """Lines with the height and width beside the product, the depth in words below."""
    side, draw = canvas.width, ImageDraw.Draw(canvas)
    font, thick, tick = _font(round(side * .04)), max(2, round(side * .003)), round(side * .014)
    x0, y0, x1, y1 = box
    left, under = x0 - round(side * .05), y1 + round(side * .05)
    draw.line((left, y0, left, y1), fill=LINE, width=thick)
    draw.line((x0, under, x1, under), fill=LINE, width=thick)
    for y in (y0, y1):
        draw.line((left - tick, y, left + tick, y), fill=LINE, width=thick)
    for x in (x0, x1):
        draw.line((x, under - tick, x, under + tick), fill=LINE, width=thick)
    label = inches_and_cm(details["height"], details["unit"])
    word = Image.new("L", (round(font.getlength(label)) + 8, round(side * .056)))
    ImageDraw.Draw(word).text((4, word.height / 2), label, font=font, fill=255, anchor="lm")
    word = word.rotate(90, expand=True)
    canvas.paste(INK, (left - tick - word.width, round((y0 + y1 - word.height) / 2)), word)
    draw.text(((x0 + x1) / 2, under + tick + side * .012),
              inches_and_cm(details["width"], details["unit"]), font=font, fill=INK, anchor="ma")
    if details["depth"]:
        draw.text((side / 2, side * .955), f"Depth {inches_and_cm(details['depth'], details['unit'])}",
                  font=font, fill=INK, anchor="ms")


def square(photo, crop):
    """The square part of a photo; `crop` is 0 (left or top) to 100 (right or bottom)."""
    w, h = photo.size
    side = min(w, h)
    x, y = round((w - side) * crop / 100), round((h - side) * crop / 100)
    return photo.crop((x, y, x + side, y + side))


def render(picture, photo, solid, details, crop, pack, longest=None):
    """The finished picture as RGB. `photo` is the kept photo; `solid` is (mask, alpha) when the
    outline is used, else None. `longest` makes a small preview of the same picture."""
    size = picture["size"]
    if longest and max(size) > longest:
        size = [round(n * longest / max(size)) for n in size]
    if solid is None and picture["kind"] == PHOTO:
        if size[0] == size[1] and photo.width != photo.height:
            photo = square(photo, crop)
        return photo if list(photo.size) == size else photo.resize(size, Image.LANCZOS)
    canvas = Image.new("RGB", tuple(size), (255, 255, 255))
    side = canvas.width
    product, solid = cut_out(photo, *solid) if solid is not None else (photo, None)
    kind, rules = picture["kind"], pack["rules"]
    if kind == TEXT:
        top = _headline(canvas, picture["text"])
        edge = round(side * .06)
        place(canvas, product, solid, (edge, top + round(side * .02), side - edge, side - edge))
        return canvas
    fill = rules["size_fill"] if kind == SIZE else rules["fill"]
    edge = (side - side * fill) / 2
    move = side * .03 if kind == SIZE else 0            # room for the height on the left
    box = place(canvas, product, solid, (edge + move, edge - move, side - edge + move,
                                         side - edge - move))
    if kind == SIZE:
        _measured(canvas, box, details)
    return canvas


def save(image, rules):
    out = io.BytesIO()
    image.save(out, "JPEG", quality=rules["jpeg_quality"], subsampling=0, optimize=True)
    return out.getvalue()


def broken(raw, picture):
    """Why a finished file may not be handed over, or "". The last look, at the file itself."""
    image = Image.open(io.BytesIO(raw), formats=["JPEG"])
    if image.mode != "RGB" or list(image.size) != list(picture["size"]):
        return "大小不对"
    if picture["kind"] == MAIN:
        pixels = np.asarray(image)
        if (pixels[_frame(pixels.shape[:2], 5)] != 255).any():
            return "边缘不是纯白"
    return ""
