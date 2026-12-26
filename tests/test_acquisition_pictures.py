"""
test_acquisition_pictures.py — AI 获客: 商品图片, store pictures made from the seller's own photos.

  - The product keeps its pixels: cut out, made smaller, never enlarged and never redrawn.
  - Reading a photo: turned phones, wide colours, transparent files, and what is refused (HEIC,
    16 bit, moving pictures, files marked as made by AI). Metadata such as the place is dropped.
  - Outlines: right on a plain background, silent on a busy one, and nothing is made from one
    before the seller has checked it.
  - The rules of Amazon, TikTok Shop and Shopify, with the reason for everything left out.
  - Text and sizes go through the fact check of Listing 改进.
  - Two requests at once lose nothing; files go with the row; one company never sees another's.

Every photo here is drawn. Network-free. Run from the project root:

    .venv/bin/python -m pytest tests/test_acquisition_pictures.py -v
"""
import io
import json
import os
import sys
import zipfile
from urllib.parse import urlencode

import numpy as np
import pytest
from cryptography.fernet import Fernet
from PIL import Image, ImageCms, ImageDraw, ImageFilter
from PIL.PngImagePlugin import PngInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import acq_costs, acq_listing, acq_pictures, db  # noqa: E402
from agent_team import acq_pictures_engine as engine  # noqa: E402
from agent_team.customers import CustomerStore  # noqa: E402
from agent_team.models import ACQ_PICTURES, AcqDraft  # noqa: E402

PACK, WORDS = acq_pictures.pack(), acq_listing.pack()
RULES = PACK["rules"]
ASIN, ITEM = "B0PICTURES", "1729384756012340001"
BLUE, RED, WHITE = (30, 80, 170), (170, 40, 40), (255, 255, 255)
COSTS = {"name": "Bottle", "currency": "USD", "price": "25", "product_cost": "6",
         "shipping_cost": "4", "fee_pct": "15", "keep_profit": "5", "stock": "50"}


# ---------------------------------------------------------------------------
# Drawn photos
# ---------------------------------------------------------------------------
def drawn(body=BLUE, back=(238, 238, 236), size=(1200, 1600), box=(400, 300, 800, 1400), seed=1):
    """A bottle with a label on a plain, slightly noisy background."""
    image = Image.new("RGB", size, back)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(box, 40, fill=body)
    x0, y0, x1, y1 = box
    draw.rectangle((x0 + 60, y0 + 300, x1 - 60, y0 + 600), fill=(250, 250, 245))
    draw.text((x0 + 80, y0 + 400), "NORTHLINE", fill=(20, 30, 60), font_size=40)
    noise = np.random.default_rng(seed).normal(0, 2, (size[1], size[0], 3))
    return Image.fromarray((np.asarray(image) + noise).clip(0, 255).astype("uint8"))


def as_file(image, kind="JPEG", **more):
    out = io.BytesIO()
    image.save(out, kind, **({"quality": 92} if kind == "JPEG" else {}), **more)
    return out.getvalue()


def scene(seed=5):
    """A busy room."""
    rng = np.random.default_rng(seed)
    small = Image.fromarray(rng.integers(0, 255, (40, 50, 3), dtype="uint8"))
    return small.resize((1500, 1200), Image.BICUBIC)


def see_through(image, box):
    alpha = Image.new("L", image.size, 0)
    ImageDraw.Draw(alpha).rounded_rectangle(box, 40, fill=255)
    out = image.copy()
    out.putalpha(alpha)
    return out


# ---------------------------------------------------------------------------
# The engine
# ---------------------------------------------------------------------------
def photo(photo_id="p1", size=(2000, 3000), box=(.3, .1, .7, .9), ok=True, **change):
    """A stored photo as the engine sees it."""
    outline = box and {"how": "hand", "ok": ok, "file": "f", "box": list(box), "touches": False,
                       "colours": [1.0] + [0.0] * 12}
    code = int.from_bytes(photo_id.encode() * 8, "big") % 2 ** 64
    return {"id": photo_id, "size": list(size), "blur": .2, "light": 230, "grey": False,
            "hash": f"{code:064b}", "angle": "front", "marks": False, "crop": 50,
            "outline": outline, **change}


DETAILS = {"main": None, "size_photo": None, "unit": "in", "height": "", "width": "", "depth": ""}


def plan(store, photos, texts=(), asin=ASIN, **details):
    return engine.plan(store, photos, {**DETAILS, **details}, list(texts), PACK, asin)


def why(result, what):
    return next(x["why"] for x in result["left_out"] if x["what"].startswith(what))


def test_a_blurred_photo_is_told_from_a_sharp_one():
    sharp = drawn()
    marks = [engine.measure(sharp.filter(ImageFilter.GaussianBlur(r)), RULES)["blur"]
             for r in (0, 3, 9)]
    assert marks == sorted(marks) and marks[0] < .3
    assert marks[2] > RULES["blur_max"]


def test_dark_and_black_and_white_photos_are_named():
    dark = engine.measure(drawn().point(lambda v: v // 4), RULES)
    assert "太暗" in engine.warnings({**dark, "blur": 0}, RULES)
    grey = engine.measure(drawn().convert("L").convert("RGB"), RULES)
    assert "是黑白照片" in engine.warnings({**grey, "blur": 0}, RULES)
    fine = engine.measure(drawn(), RULES)
    assert engine.warnings(fine, RULES) == []


def test_a_grey_product_in_a_colour_photo_is_not_black_and_white():
    assert engine.measure(drawn(body=(150, 150, 152)), RULES)["grey"] is False


def test_the_best_photos_come_first_and_none_is_dropped():
    photos = [photo("blurred", blur=.8), photo("small", size=(600, 800)), photo("large")]
    assert engine.rank(photos, RULES) == ["large", "small", "blurred"]


def test_the_same_picture_saved_smaller_is_recognised():
    image = drawn()
    prints = [engine.fingerprint(x) for x in (
        image, Image.open(io.BytesIO(as_file(image.resize((600, 800))))),
        scene(), drawn(box=(100, 900, 1100, 1300)))]
    photos = [photo(str(i), hash=h) for i, h in enumerate(prints)]
    assert engine.twins(photos, RULES) == {"1": "0"}


@pytest.mark.parametrize("back, body, how", [
    ((238, 238, 236), BLUE, "plain"), ((120, 140, 120), RED, "plain"), (WHITE, BLUE, "white")])
def test_a_product_on_a_plain_background_is_outlined(back, body, how):
    small = engine.shrink(drawn(body=body, back=back), RULES["work_px"])
    found, mask = engine.suggest(small, RULES)
    truth = Image.new("L", (1200, 1600))
    ImageDraw.Draw(truth).rounded_rectangle((400, 300, 800, 1400), 40, fill=255)
    truth = np.asarray(truth.resize(small.size)) > 127
    assert found == how
    assert (mask & truth).sum() / (mask | truth).sum() > .98


def test_a_product_on_white_may_touch_every_side():
    ball = Image.new("RGB", (900, 900), WHITE)
    ImageDraw.Draw(ball).ellipse((0, 0, 899, 899), fill=RED)
    how, mask = engine.suggest(ball, RULES)
    assert how == "white" and not mask[5, 5] and mask[450, 450]
    assert abs(mask.mean() - np.pi / 4) < .01
    assert engine.outline(ball, mask)["touches"]


def test_no_outline_is_suggested_in_a_busy_room():
    assert engine.suggest(engine.shrink(scene(), RULES["work_px"]), RULES) == (None, None)


def test_spread_goes_around_corners_but_not_through_walls():
    free = np.ones((9, 9), bool)
    free[2:7, 2] = free[2:7, 6] = free[2, 2:7] = free[6, 2:7] = False      # a closed box
    seeds = np.zeros((9, 9), bool)
    seeds[0, 0] = True
    got = engine.spread(free, seeds)
    assert got[8, 8] and not got[4, 4]
    free[2, 4] = True                                                       # a door
    assert engine.spread(free, seeds)[4, 4]


def test_a_red_bottle_does_not_pass_for_the_blue_one():
    def colours(image):
        small = engine.shrink(image, RULES["work_px"])
        return engine.outline(small, engine.suggest(small, RULES)[1])["colours"]

    blue, limit = colours(drawn()), RULES["same_colour"]
    darker = drawn(back=(200, 200, 205), seed=2).point(lambda v: int(v * .8))
    assert engine.alike(blue, colours(darker)) > limit
    assert engine.alike(blue, colours(drawn(body=RED))) < limit


# ---- the picture itself ------------------------------------------------------------
def _render(store, photos, image, mask, at=0, longest=None, texts=(), **details):
    details = {**DETAILS, **details}
    picture = engine.plan(store, photos, details, list(texts), PACK, ASIN)["pictures"][at]
    return picture, engine.render(picture, image, mask and (mask, None), details, 50, PACK, longest)


def _solid(size, box):
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rectangle(box, fill=255)
    return mask


def test_the_main_picture_keeps_every_pixel_of_the_product():
    """The product is small enough not to be scaled, so its pixels can be compared one by one."""
    image = drawn(size=(1200, 1600), box=(400, 300, 800, 1400))
    inside = (400, 300, 799, 1399)
    p = photo(size=image.size, box=(400 / 1200, 300 / 1600, 800 / 1200, 1400 / 1600))
    picture, out = _render("amazon", [p], image, _solid(image.size, inside))
    assert picture["size"] == [int(1100 / RULES["fill"])] * 2
    pixels, side = np.asarray(out), out.width
    x, y = round((side - 400) / 2), round((side - 1100) / 2)
    real = np.asarray(image)[300:1400, 400:800]
    assert (pixels[y:y + 1100, x:x + 400] == real).all()
    around = pixels.copy()
    around[y:y + 1100, x:x + 400] = 255
    assert (around == 255).all()                       # everything else is pure white


def test_the_main_picture_passes_amazons_measures_after_saving():
    image = drawn(size=(2400, 3000), box=(700, 400, 1700, 2700))
    p = photo(size=image.size, box=(700 / 2400, 400 / 3000, 1700 / 2400, 2700 / 3000))
    picture, out = _render("amazon", [p], image, _solid(image.size, (700, 400, 1699, 2699)))
    raw = engine.save(out, RULES)
    assert engine.broken(raw, picture) == "" and picture["size"] == [2000, 2000]
    dark = np.asarray(Image.open(io.BytesIO(raw)).convert("L")) < 200
    rows = np.nonzero(dark.any(axis=1))[0]
    assert (rows[-1] - rows[0] + 1) / 2000 >= .85


def test_a_file_that_is_not_white_at_the_edge_is_stopped():
    picture = {"kind": "main", "size": [1000, 1000]}
    grey = as_file(Image.new("RGB", (1000, 1000), (250, 250, 250)))
    assert engine.broken(grey, picture) == "边缘不是纯白"
    assert engine.broken(as_file(Image.new("RGB", (900, 900), WHITE)), picture) == "大小不对"


def test_a_small_product_makes_a_smaller_picture_and_is_never_enlarged():
    small = photo(size=(1000, 1000), box=(.3, .3, .5, .7))                 # 400 pixels tall
    assert why(plan("amazon", [small]), "主图").startswith("只有 444 像素")
    middle = photo(size=(1000, 1000), box=(.3, .1, .5, .7))                # 600 pixels
    result = plan("amazon", [middle])["pictures"][0]
    assert result["size"] == [666, 666]
    assert any("不能放大看" in h for h in result["hints"])


def test_a_preview_shows_the_same_picture_smaller():
    image = drawn()
    p = photo(size=image.size, box=(400 / 1200, 300 / 1600, 800 / 1200, 1400 / 1600))
    mask = _solid(image.size, (400, 300, 799, 1399))
    _picture, full = _render("amazon", [p], image, mask)
    _picture, small = _render("amazon", [p], image, mask, longest=300)
    assert small.size == (300, 300)
    gap = np.asarray(full.resize((300, 300), Image.LANCZOS)).astype(int) - np.asarray(small)
    assert np.abs(gap).mean() < 2


def test_a_square_crop_follows_the_seller():
    image = Image.new("RGB", (300, 100), RED)
    image.paste(BLUE, (0, 0, 100, 100))
    assert engine.square(image, 0).getpixel((50, 50)) == BLUE
    assert engine.square(image, 100).getpixel((50, 50)) == RED
    assert engine.square(image, 50).size == (100, 100)


# ---- text and sizes ----------------------------------------------------------------
@pytest.mark.parametrize("value, unit, label", [
    ("10.2", "in", "10.2 in (25.9 cm)"), ("26", "cm", "10.2 in (26 cm)"),
    ("1", "in", "1 in (2.5 cm)"), ("100", "cm", "39.4 in (100 cm)"),
    ("2.54", "cm", "1 in (2.54 cm)")])
def test_inches_and_centimetres_are_worked_out(value, unit, label):
    assert engine.inches_and_cm(value, unit) == label


@pytest.mark.parametrize("text, says", [
    ("Holds 32 oz", "数字 32"), ("100% waterproof", "waterproof"),
    ("Only $19.99 today", "价格"), ("Best seller on Amazon", "Amazon 的名称"),
    ("5 star rated bottle", "评价"), ("防漏杯盖", "只能用英文"), ("A" * 61, "太长"),
    ("Better than HydroMax", "别的品牌"), ("See www.shop.com", "网址")])
def test_text_that_may_not_stand_in_a_picture(text, says):
    found = engine.text_problems(text, ["Leakproof lid", "25 oz"], ["hydromax"], PACK, WORDS)
    assert any(says in p for p in found), found


def test_text_backed_by_the_facts_is_fine():
    assert engine.text_problems("Leakproof lid, 25 oz", ["Leakproof lid", "容量：25 oz"], [],
                                PACK, WORDS) == []


def test_the_font_is_asked_before_a_character_is_drawn():
    assert all(engine.drawable(c) for c in "Az09 .,'\"%&/()-+!?:")
    assert not any(engine.drawable(c) for c in "防½é\n")


def test_size_lines_stand_beside_the_product_and_carry_the_typed_numbers():
    image = drawn(size=(2400, 3000), box=(700, 400, 1700, 2700))
    p = photo(size=image.size, box=(700 / 2400, 400 / 3000, 1700 / 2400, 2700 / 3000))
    mask = _solid(image.size, (700, 400, 1699, 2699))
    picture, out = _render("amazon", [p], image, mask, at=1, height="9.2", width="4", depth="4")
    assert picture["kind"] == "size"
    dark = np.asarray(out.convert("L")) < 140
    left, below = dark[:, :600], dark[1700:, :]
    assert left.any() and below.any()
    assert dark[:, 0].sum() == dark[:, -1].sum() == dark[0].sum() == dark[-1].sum() == 0


def test_a_size_that_does_not_fit_the_photo_is_refused():
    p = photo(size=(2000, 2000), box=(.4, .1, .6, .9))                     # four times as tall
    assert plan("amazon", [p], height="8", width="2")["pictures"][1]["kind"] == "size"
    assert "对不上" in why(plan("amazon", [p], height="2", width="8"), "尺寸图")
    assert "填了高和宽" in why(plan("amazon", [p], height="8"), "尺寸图")


@pytest.mark.parametrize("text", ["Leakproof lid", "Leakproof lid that stays shut upside down in a bag",
                                  "WWWWWWWW " * 4 + "WWWWWWWW"])
def test_a_headline_stays_inside_the_picture(text):
    image = drawn()
    p = photo(size=image.size, box=None, angle="detail")
    line = {"photo": "p1", "text": text, "problems": []}
    picture, out = _render("shopify", [p], image, None, texts=[line])
    assert picture["kind"] == "text"
    pixels = np.asarray(out)
    assert (pixels[:, :20] == 255).all() and (pixels[:, -20:] == 255).all()
    assert (np.asarray(out.convert("L"))[:round(out.height * .3)] < 100).any()


def test_a_word_too_long_for_the_picture_is_refused_and_not_cut_off():
    assert any("放不下" in p for p in engine.text_problems("W" * 30, [], [], PACK, WORDS))


# ---- the stores ----------------------------------------------------------------------
def everything():
    return [photo("front"), photo("back", angle="back"), photo("side", angle="left"),
            photo("close", angle="detail", box=None), photo("box", angle="contents", box=None),
            photo("room", angle="use", box=None, size=(3000, 2000))]


def test_amazon_gets_names_its_bulk_upload_reads():
    line = {"photo": "close", "text": "Leakproof lid", "problems": []}
    result = plan("amazon", everything(), [line], height="8", width="2.7")
    assert [(x["name"], x["kind"], x["photo"]) for x in result["pictures"]] == [
        (f"{ASIN}.MAIN.jpg", "main", "front"), (f"{ASIN}.PT01.jpg", "photo", "room"),
        (f"{ASIN}.PT02.jpg", "size", "front"), (f"{ASIN}.PT03.jpg", "text", "close"),
        (f"{ASIN}.PT04.jpg", "photo", "box"), (f"{ASIN}.PT05.jpg", "photo", "back"),
        (f"{ASIN}.PT06.jpg", "photo", "side")]
    assert result["left_out"] == []


def test_without_an_asin_the_name_leaves_it_out():
    assert plan("amazon", everything(), asin="")["pictures"][0]["name"] == "MAIN.jpg"


def test_tiktok_gets_squares_without_text():
    line = {"photo": "close", "text": "Leakproof lid", "problems": []}
    result = plan("tiktok", everything(), [line], height="8", width="2.7")
    assert {x["kind"] for x in result["pictures"]} == {"main", "photo"}
    assert all(x["size"][0] == x["size"][1] for x in result["pictures"])
    assert [x["photo"] for x in result["pictures"]] == ["front", "room", "box", "back", "side",
                                                        "close"]
    assert "不允许在图片上加文字" in why(result, "尺寸图和文字图")


def test_shopify_keeps_the_shape_of_a_photo():
    room = next(x for x in plan("shopify", everything())["pictures"] if x["photo"] == "room")
    assert room["size"] == [2048, 1365]


@pytest.mark.parametrize("change, says", [
    ({"ok": False}, "先检查"), ({"box": None}, "先检查"), ({"marks": None}, "先回答"),
    ({"marks": True}, "后加的文字")])
@pytest.mark.parametrize("store", ["amazon", "tiktok", "shopify"])
def test_no_main_picture_before_the_seller_has_checked_the_photo(store, change, says):
    result = plan(store, [photo(**change)])
    assert says in why(result, "主图") and not result["main"]


def test_no_front_photo_no_main_picture():
    result = plan("amazon", [photo(angle=None)])
    assert "正面" in why(result, "主图")
    assert result["pictures"][0]["name"] == f"{ASIN}.PT01.jpg"             # never called MAIN


def test_tiktok_wants_the_front_and_amazon_takes_the_sellers_choice():
    photos = [photo("front"), photo("back", angle="back")]
    assert "必须是正面照" in why(plan("tiktok", photos, main="back"), "主图")
    assert plan("amazon", photos, main="back")["pictures"][0]["photo"] == "back"


def test_tiktok_takes_one_picture_of_an_angle():
    photos = [photo("a"), photo("b", blur=.4), photo("c", angle="back"),
              photo("d", angle="back", blur=.4), photo("e", angle="detail"),
              photo("f", angle="detail"), photo("g", angle=None)]
    result = plan("tiktok", photos)
    assert [x["photo"] for x in result["pictures"]] == ["a", "c", "e", "f"]
    assert {x["photo"]: x["why"][:12] for x in result["left_out"]} == {
        "b": "TikTok Shop ", "d": "TikTok Shop ", "g": "先选这张照片的角度"[:12]}
    assert len(plan("shopify", photos)["pictures"]) == 7


def test_tiktok_refuses_marks_small_and_black_and_white_photos():
    photos = [photo("a"), photo("b", angle="back", marks=True), photo("c", angle="left", marks=None),
              photo("d", angle="right", grey=True, box=None),
              photo("e", angle="top", box=None, size=(1200, 500))]
    left = {x["photo"]: x["why"] for x in plan("tiktok", photos)["left_out"]}
    assert "后加的文字" in left["b"] and "先回答" in left["c"] and "黑白" in left["d"]
    assert left["e"] == "只有 500 像素，TikTok Shop 最少要 600"


def test_tiktok_stops_at_nine():
    photos = [photo("a")] + [photo(f"x{i}", angle="detail", hash=f"{31 << 5 * i:064b}")
                             for i in range(12)]
    result = plan("tiktok", photos)
    assert len(result["pictures"]) == 9
    assert sum(x["why"] == "TikTok Shop 最多 9 张" for x in result["left_out"]) == 4


def test_text_with_a_problem_is_left_out_with_the_reason():
    line = {"photo": "close", "text": "Holds 32 oz", "problems": ["数字 32 oz 不在商品事实里"]}
    result = plan("amazon", everything(), [line, {**line, "photo": None, "problems": []}])
    assert [x["why"] for x in result["left_out"]] == ["数字 32 oz 不在商品事实里",
                                                    "先给这句话选一张照片"]
    assert "close" in [x["photo"] for x in result["pictures"]]             # still a plain photo


def test_another_colour_and_a_product_at_the_edge_are_pointed_out():
    other = photo("other", angle="back", ok=False)
    other["outline"]["colours"] = [0.0] * 12 + [1.0]
    front = photo("front")
    front["outline"]["touches"] = True
    main, back = plan("amazon", [front, other])["pictures"]
    assert any("被切掉" in h for h in main["hints"])
    assert any("同一款" in h for h in back["hints"])


# ---------------------------------------------------------------------------
# Reading an upload
# ---------------------------------------------------------------------------
def test_a_turned_phone_photo_stands_upright():
    exif = Image.Exif()
    exif[0x0112] = 6                                                       # turn right to view
    raw = as_file(drawn().rotate(90, expand=True), exif=exif)
    image, alpha, original = acq_pictures.read_photo(raw, RULES)
    assert image.size == (1200, 1600) and original == [1200, 1600] and alpha is None
    assert np.abs(np.asarray(image).astype(int) - np.asarray(drawn())).mean() < 3


def test_the_place_a_photo_was_taken_is_not_kept():
    exif = Image.Exif()
    exif.get_ifd(0x8825)[1] = "N"
    exif[0x010F] = "SecretPhoneMaker"
    raw = as_file(drawn(), exif=exif)
    assert b"SecretPhoneMaker" in raw
    image, alpha, _size = acq_pictures.read_photo(raw, RULES)
    kept = acq_pictures._stored(image, alpha)
    assert b"SecretPhoneMaker" not in kept and not Image.open(io.BytesIO(kept)).getexif()


def test_colours_of_another_profile_are_turned_into_screen_colours():
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    same = acq_pictures.read_photo(as_file(drawn(), icc_profile=profile), RULES)[0]
    assert np.abs(np.asarray(same).astype(int) - np.asarray(drawn())).mean() < 3
    broken = acq_pictures.read_photo(as_file(drawn(), icc_profile=b"no profile"), RULES)[0]
    assert broken.size == (1200, 1600)


def test_a_transparent_file_brings_its_own_outline():
    image, alpha, _size = acq_pictures.read_photo(
        as_file(see_through(drawn(), (400, 300, 800, 1400)), "PNG"), RULES)
    assert image.mode == "RGB" and alpha.getextrema() == (0, 255)
    solid = drawn().convert("RGBA")
    assert acq_pictures.read_photo(as_file(solid, "PNG"), RULES)[1] is None


def test_a_large_photo_is_kept_at_a_size_every_store_can_use():
    image, _alpha, original = acq_pictures.read_photo(
        as_file(drawn().resize((4500, 6000))), RULES)
    assert max(image.size) == RULES["keep_px"] and original == [4500, 6000]


def _marked(where):
    if where == "png text":
        info = PngInfo()
        info.add_itxt("XML:com.adobe.xmp", "<x>.../digitalsourcetype/trainedAlgorithmicMedia</x>")
        return as_file(drawn(), "PNG", pnginfo=info)
    if where == "jpeg xmp":
        return as_file(drawn(), xmp=b"<x>compositeWithTrainedAlgorithmicMedia</x>")
    if where == "person":
        return as_file(drawn(), xmp=b"<x>contains-synthetic-performer</x>")
    raw = as_file(drawn())                                                 # a C2PA segment
    part = b"JP\x00\x01...http://cv.iptc.org/.../trainedAlgorithmicMedia"
    return raw[:2] + b"\xff\xeb" + (len(part) + 2).to_bytes(2, "big") + part + raw[2:]


@pytest.mark.parametrize("where", ["png text", "jpeg xmp", "person", "c2pa"])
def test_a_file_that_says_ai_made_it_is_refused(where):
    with pytest.raises(acq_costs.ProductError, match="AI"):
        acq_pictures.read_photo(_marked(where), RULES)


@pytest.mark.parametrize("raw, says", [
    (b"\x00\x00\x00\x18ftypheic" + b"\x00" * 60, "HEIC"), (b"not a picture", "打不开"),
    (as_file(drawn())[:4000], "打不开"),
    (as_file(Image.new("I;16", (50, 50), 900), "PNG"), "16 位"),
    (as_file(Image.new("L", (30, 30)), "GIF"), "打不开"),
    (as_file(Image.new("RGBA", (50, 50), (1, 2, 3, 0)), "PNG"), "空的"),
    (as_file(Image.new("RGB", (60, 60)), "PNG", save_all=True,
             append_images=[Image.new("RGB", (60, 60), RED)]), "动图")],
    ids=["heic", "text", "cut short", "16 bit", "gif", "empty", "moving"])
def test_files_that_cannot_be_used_say_why(raw, says):
    with pytest.raises(acq_costs.ProductError, match=says):
        acq_pictures.read_photo(raw, RULES)


def test_a_picture_too_large_for_the_server_is_refused_before_it_is_opened():
    rules = {**RULES, "max_megapixels": 1}
    with pytest.raises(acq_costs.ProductError, match="百万像素"):
        acq_pictures.read_photo(as_file(drawn()), rules)


# ---------------------------------------------------------------------------
# On the page
# ---------------------------------------------------------------------------
def _signed_in(email):
    app.app.config.update(TESTING=True)
    client = app.app.test_client()
    store = CustomerStore()
    if store.find_by_email(email) is None:
        store.create_account("Seller", email, "pw-pictures-1", company=f"{email} Co")
    answer = client.post("/api/login", json={"email": email, "password": "pw-pictures-1"})
    assert answer.status_code == 200, answer.get_json()
    return client


URL = f"/api/acquisition/pictures/amazon/{ASIN}"


def got(page="product", /, platform="amazon", code=ASIN, **more):
    """The address of something to read: product, photo, picture or package."""
    return f"/api/acquisition/pictures/{page}?" + urlencode(
        {"platform": platform, "product_id": code, **more})


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(app.limiter, "enabled", False)
    client = _signed_in("pictures@example.com")
    for platform, code in (("amazon", ASIN), ("tiktok", ITEM)):
        client.post("/api/acquisition/products",
                    json={**COSTS, "platform": platform, "product_id": code})
        client.delete(f"/api/acquisition/pictures/{platform}/{code}")
    return client


def add(client, image=None, name="front.jpg", url=URL, raw=None):
    return client.post(f"{url}/photos", data={
        "photo": (io.BytesIO(raw or as_file(image or drawn())), name)})


def said(client, photo_id, url=URL, **change):
    return client.post(f"{url}/photos/{photo_id}", json=change).get_json()


def ready(client, url=URL):
    """One front photo, checked. Returns (its id, the page)."""
    page = add(client, url=url).get_json()
    photo_id = page["photos"][0]["id"]
    said(client, photo_id, url, angle="front", marks=False)
    return photo_id, client.post(f"{url}/photos/{photo_id}/outline", json={"ok": True}).get_json()


def files_of(company_id):
    home = acq_pictures.folder(company_id)
    return sorted(os.listdir(home)) if os.path.isdir(home) else []


def company_of(client):
    with db.session_scope() as session:
        return session.query(AcqDraft.company_id).filter_by(
            kind=ACQ_PICTURES, product_id=ASIN).order_by(AcqDraft.id.desc()).first()[0]


def store_of(page, key="amazon"):
    return next(s for s in page["stores"] if s["key"] == key)


def test_from_a_photo_to_a_set_for_every_store(client):
    page = add(client).get_json()
    p = page["photos"][0]
    assert p["warnings"] == [] and p["outline"]["how"] == "plain" and not p["outline"]["ok"]
    assert "正面" in why(store_of(page), "主图")
    _photo_id, page = ready_again(client, p["id"])
    assert all(s["main"] for s in page["stores"])
    for store, name in (("amazon", f"{ASIN}.MAIN.jpg"), ("tiktok", "01.jpg"), ("shopify", "01.jpg")):
        answer = client.get(got("package", store=store))
        assert answer.status_code == 200 and answer.mimetype == "application/zip"
        with zipfile.ZipFile(io.BytesIO(answer.data)) as z:
            assert z.namelist() == [name]
            image = Image.open(io.BytesIO(z.read(name)))
        assert abs(image.width - 1100 / RULES["fill"]) < 12
        assert np.asarray(image)[0, 0].tolist() == [255, 255, 255]


def ready_again(client, photo_id):
    said(client, photo_id, angle="front", marks=False)
    return photo_id, client.post(f"{URL}/photos/{photo_id}/outline", json={"ok": True}).get_json()


def test_the_pictures_can_be_seen_small_and_full(client):
    photo_id, page = ready(client)
    small = client.get(got("picture", store="amazon", at=0))
    full = client.get(got("picture", store="amazon", at=0, full=1))
    size = store_of(page)["pictures"][0]["size"]
    assert Image.open(io.BytesIO(small.data)).size == (640, 640)
    assert list(Image.open(io.BytesIO(full.data)).size) == size
    assert small.headers["Cache-Control"].startswith("private")
    assert f"{ASIN}.MAIN.jpg" in full.headers["Content-Disposition"]
    assert client.get(got("picture", store="amazon", at=7)).status_code == 404
    assert client.get(got("picture", store="ebay", at=0)).status_code == 404
    shown = client.get(got("photo", photo_id=photo_id, what="photo"))
    outline = client.get(got("photo", photo_id=photo_id, what="outline"))
    assert Image.open(io.BytesIO(shown.data)).size == Image.open(
        io.BytesIO(outline.data)).size == (750, 1000)
    assert client.get(got("photo", photo_id=photo_id, what="file")).status_code == 404


def test_the_address_of_a_picture_changes_only_with_the_picture(client):
    photo_id, page = ready(client)
    before = store_of(page)["pictures"][0]["key"]
    page = client.post(f"{URL}/details", json={"facts": "Leakproof lid"}).get_json()
    assert store_of(page)["pictures"][0]["key"] == before
    mask = Image.new("L", (750, 1000))
    ImageDraw.Draw(mask).rectangle((260, 200, 490, 800), fill=255)
    page = client.post(f"{URL}/photos/{photo_id}/outline",
                       data={"mask": (io.BytesIO(as_file(mask, "PNG")), "m.png")}).get_json()
    assert store_of(page)["pictures"][0]["key"] != before


def test_the_sellers_own_outline_is_used_as_drawn(client):
    photo_id = add(client, scene(), "room.jpg").get_json()["photos"][0]["id"]
    page = client.get(got()).get_json()
    assert page["photos"][0]["outline"] is None
    empty = client.get(got("photo", photo_id=photo_id, what="outline"))
    assert Image.open(io.BytesIO(empty.data)).getextrema() == (0, 0)
    assert client.post(f"{URL}/photos/{photo_id}/outline", json={"ok": True}).status_code == 400
    said(client, photo_id, angle="front", marks=False)
    mask = Image.new("RGBA", (1000, 800), (0, 0, 0, 255))
    ImageDraw.Draw(mask).rectangle((200, 100, 599, 699), fill=(255, 255, 255, 255))
    page = client.post(f"{URL}/photos/{photo_id}/outline",
                       data={"mask": (io.BytesIO(as_file(mask, "PNG")), "m.png")}).get_json()
    assert page["photos"][0]["outline"]["how"] == "hand" and page["photos"][0]["outline"]["ok"]
    full = Image.open(io.BytesIO(client.get(got("picture", store="amazon", at=0, full=1)).data))
    assert full.size == (1000, 1000)                     # 900 pixels tall in the photo
    middle = np.asarray(full)[100:900, 250:750].astype(int)
    real = np.asarray(acq_pictures.read_photo(as_file(scene()), RULES)[0])
    assert np.abs(middle - real[200:1000, 350:850]).mean() < 4
    page = client.delete(f"{URL}/photos/{photo_id}/outline").get_json()
    assert page["photos"][0]["outline"] is None


@pytest.mark.parametrize("raw, status", [
    (as_file(Image.new("L", (10, 10), 255), "PNG"), 409), (b"nothing", 400),
    (as_file(Image.new("L", (750, 1000)), "PNG"), 400)], ids=["size", "text", "empty"])
def test_an_outline_that_cannot_be_right_is_refused(client, raw, status):
    photo_id = add(client).get_json()["photos"][0]["id"]
    before = files_of(company_of(client))
    answer = client.post(f"{URL}/photos/{photo_id}/outline",
                         data={"mask": (io.BytesIO(raw), "m.png")})
    assert answer.status_code == status and answer.get_json()["error"]
    assert files_of(company_of(client)) == before


def test_a_transparent_file_goes_all_the_way(client):
    image = see_through(drawn(), (400, 300, 800, 1400))
    page = add(client, name="cut.png", raw=as_file(image, "PNG")).get_json()
    photo_id = page["photos"][0]["id"]
    assert page["photos"][0]["outline"] == {"how": "file", "ok": False, "file": "alpha"}
    ready_again(client, photo_id)
    full = np.asarray(Image.open(io.BytesIO(
        client.get(got("picture", store="amazon", at=0, full=1)).data)))
    assert (full[5] == 255).all() and full[full.shape[0] // 2, full.shape[1] // 2, 2] > 100
    shown = np.asarray(Image.open(io.BytesIO(client.get(got("photo", photo_id=photo_id, what="photo")).data)))
    assert shown[5, 5].tolist() == [255, 255, 255]


def test_not_cutting_out_keeps_the_whole_photo(client):
    photo_id, _page = ready(client)
    said(client, photo_id, angle="back")
    page = client.post(f"{URL}/photos/{photo_id}/outline", json={"ok": False}).get_json()
    picture = store_of(page)["pictures"][0]
    assert picture["kind"] == "photo" and picture["size"] == [1200, 1600]
    assert store_of(page, "tiktok")["pictures"][0]["size"] == [1200, 1200]


def test_sizes_and_text_are_checked_against_the_facts(client):
    photo_id, _page = ready(client)
    form = {"unit": "cm", "height": "26", "width": "9.5", "depth": "",
            "texts": [{"text": "Leakproof lid, 26 cm tall", "photo": photo_id},
                      {"text": "Holds 32 oz", "photo": photo_id}, {"text": "", "photo": ""}]}
    page = client.post(f"{URL}/details", json=form).get_json()
    assert [bool(t["problems"]) for t in page["texts"]] == [True, True]
    page = client.post(f"{URL}/details", json={**form, "facts": "杯盖防漏 leakproof lid"}).get_json()
    assert [t["problems"] for t in page["texts"]] == [[], ["数字 32 oz 不在商品事实里"]]
    assert [x["kind"] for x in store_of(page)["pictures"]] == ["main", "size", "text"]
    assert [x["kind"] for x in store_of(page, "tiktok")["pictures"]] == ["main"]
    with zipfile.ZipFile(io.BytesIO(client.get(got("package", store="amazon")).data)) as z:
        assert len(z.namelist()) == 3


def test_facts_typed_in_elsewhere_are_known_here(client):
    client.post(f"/api/acquisition/listing/{ASIN}", data={
        "title": "Bottle", "facts": "Capacity: 25 oz", "others": "HydroMax"})
    photo_id, page = ready(client)
    assert page["known"] == ["Capacity: 25 oz"]
    page = client.post(f"{URL}/details", json={"texts": [
        {"text": "Holds 25 oz", "photo": photo_id},
        {"text": "Fits HydroMax lids", "photo": photo_id}]}).get_json()
    assert page["texts"][0]["problems"] == []
    assert any("别的品牌" in p for p in page["texts"][1]["problems"])
    client.delete(f"/api/acquisition/listing/{ASIN}")


@pytest.mark.parametrize("form, says", [
    ({"height": "tall", "width": "3"}, "高要填"), ({"height": "0", "width": "3"}, "高要填"),
    ({"height": "8"}, "同时填高和宽"), ({"unit": "feet"}, "单位"),
    ({"texts": [{"text": f"Line {'abcd'[i]}"} for i in range(4)]}, "最多 3 张"),
    ({"texts": "x"}, "格式"), ({"size_photo": "gone"}, "已经不在了")])
def test_details_that_make_no_sense_are_refused_whole(client, form, says):
    add(client)
    answer = client.post(f"{URL}/details", json=form)
    assert answer.status_code in (400, 404) and says in answer.get_json()["error"]
    assert client.get(got()).get_json()["details"]["height"] == ""


@pytest.mark.parametrize("change", [{"angle": "sideways"}, {"marks": "maybe"}, {"crop": 101},
                                    {"crop": True}, {"angle": ["front"]}, {"marks": 1}])
def test_answers_the_page_never_gives_are_refused(client, change):
    photo_id = add(client).get_json()["photos"][0]["id"]
    assert client.post(f"{URL}/photos/{photo_id}", json=change).status_code == 400


def test_the_same_file_twice_and_too_many_are_refused(client, monkeypatch):
    add(client)
    assert add(client).status_code == 409
    monkeypatch.setattr(acq_pictures, "pack", lambda: {**PACK, "rules": {**RULES, "max_photos": 1}})
    before = files_of(company_of(client))
    answer = add(client, drawn(seed=3))
    assert answer.status_code == 400 and "最多 1 张" in answer.get_json()["error"]
    assert files_of(company_of(client)) == before


def test_a_program_named_as_a_photo_is_refused(client):
    assert add(client, raw=b"MZ" + b"\x00" * 100).status_code == 400
    assert client.post(f"{URL}/photos", data={}).status_code == 400


def test_a_deleted_photo_leaves_no_file_and_no_reference(client):
    photo_id, _page = ready(client)
    said(client, photo_id, main=True)
    page = client.post(f"{URL}/details", json={
        "size_photo": photo_id, "texts": [{"text": "Leakproof lid", "photo": photo_id}]}).get_json()
    assert page["details"]["main"] == photo_id
    company = company_of(client)
    assert len(files_of(company)) == 2
    page = client.delete(f"{URL}/photos/{photo_id}").get_json()
    assert page["photos"] == [] and page["details"]["main"] is None
    assert page["details"]["size_photo"] is None and page["texts"][0]["photo"] is None
    assert files_of(company) == []
    assert client.delete(f"{URL}/photos/{photo_id}").status_code == 404


def test_deleting_a_product_forgets_its_photos_only(client):
    other = f"/api/acquisition/pictures/tiktok/{ITEM}"
    ready(client)
    ready(client, other)
    company = company_of(client)
    assert len(files_of(company)) == 4
    page = client.delete(URL).get_json()
    assert page["photos"] == [] and len(files_of(company)) == 2
    assert client.get(got(platform="tiktok", code=ITEM)).get_json()["photos"]
    counts = client.get("/api/acquisition/pictures?platform=tiktok").get_json()["products"]
    assert counts == [{"product_id": ITEM, "name": "Bottle", "photos": 1}]


def test_a_tiktok_product_gets_amazon_names_without_its_id(client):
    url = f"/api/acquisition/pictures/tiktok/{ITEM}"
    _photo_id, page = ready(client, url)
    assert store_of(page)["pictures"][0]["name"] == "MAIN.jpg"


def test_a_change_made_at_the_same_time_is_not_lost(client):
    first = add(client).get_json()["photos"][0]["id"]
    company, real, once = company_of(client), acq_pictures._content, []

    def slow(row):
        content = real(row)
        if not once:                                     # another request slips in between
            once.append(1)
            acq_pictures.edit_photo(company, "amazon", ASIN, first, {"angle": "back"})
        return content

    acq_pictures._content = slow
    try:
        acq_pictures.edit_photo(company, "amazon", ASIN, first, {"marks": False})
    finally:
        acq_pictures._content = real
    p = client.get(got()).get_json()["photos"][0]
    assert p["angle"] == "back" and p["marks"] is False


def test_photos_are_encrypted_when_the_install_has_keys(client, monkeypatch):
    monkeypatch.setenv("FERNET_KEYS", Fernet.generate_key().decode())
    photo_id, _page = ready(client)
    home = acq_pictures.folder(company_of(client))
    for name in files_of(company_of(client)):
        with open(os.path.join(home, name), "rb") as f:
            assert f.read(6) == b"gAAAAA"
    assert client.get(got("package", store="amazon")).status_code == 200
    with db.session_scope() as session:
        row = session.query(AcqDraft).filter_by(kind=ACQ_PICTURES, product_id=ASIN).first()
        assert "front.jpg" not in row.facts_json
    # The key is gone: say so, and never write over what is there.
    monkeypatch.setenv("FERNET_KEYS", Fernet.generate_key().decode())
    answer = client.get(got())
    assert answer.status_code == 410 and "密钥" in answer.get_json()["error"]
    assert add(client, drawn(seed=4)).status_code == 410
    monkeypatch.delenv("FERNET_KEYS")


def test_a_lost_file_is_said_and_not_hidden(client):
    photo_id, _page = ready(client)
    home = acq_pictures.folder(company_of(client))
    for name in files_of(company_of(client)):
        os.remove(os.path.join(home, name))
    for url in (got("package", store="amazon"), got("picture", store="amazon", at=0),
                got("photo", photo_id=photo_id)):
        answer = client.get(url)
        assert answer.status_code == 410 and "打不开" in answer.get_json()["error"]
    assert client.delete(f"{URL}/photos/{photo_id}").status_code == 200


def test_one_company_never_sees_another_ones_photos(client):
    photo_id, _page = ready(client)
    other = _signed_in("pictures-other@example.com")
    assert other.get(got()).status_code == 404                             # not in its cost sheet
    other.post("/api/acquisition/products", json={**COSTS, "platform": "amazon",
                                                  "product_id": ASIN})
    assert other.get(got()).get_json()["photos"] == []
    for url in (got("photo", photo_id=photo_id), got("photo", photo_id=photo_id, what="outline"),
                got("picture", store="amazon", at=0)):
        assert other.get(url).status_code == 404
    assert other.delete(f"{URL}/photos/{photo_id}").status_code == 404
    assert client.get(got("photo", photo_id=photo_id, what="photo")).status_code == 200


def test_everything_needs_a_signed_in_account():
    app.app.config.update(TESTING=True)
    guest = app.app.test_client()
    for method, url in (("get", got()), ("delete", URL), ("get", got("package", store="amazon")),
                        ("get", got("picture", store="amazon", at=0)), ("post", f"{URL}/details"),
                        ("get", got("photo", photo_id="x")), ("post", f"{URL}/photos/x"),
                        ("delete", f"{URL}/photos/x/outline"),
                        ("get", "/api/acquisition/pictures?platform=amazon")):
        assert getattr(guest, method)(url).status_code == 401, url


def test_unknown_platforms_and_products_are_not_found(client):
    assert client.get("/api/acquisition/pictures?platform=ebay").status_code == 404
    assert client.get(got(platform="ebay", code="1")).status_code == 404
    assert client.get(got(code="B0NOTTHERE")).status_code == 404
    for what in ("product", "photo", "picture", "package"):                 # nothing asked for
        assert client.get(f"/api/acquisition/pictures/{what}").status_code == 404
    ready(client)
    assert client.get(got("picture", store="amazon", at="x")).status_code == 404
    assert client.get(got("photo", photo_id="../secret")).status_code == 404
    assert add(client, url="/api/acquisition/pictures/amazon/B0NOTTHERE").status_code == 404


def test_no_model_is_ever_asked(client, monkeypatch):
    from agent_team import acq_writer, providers
    monkeypatch.setattr(acq_writer, "router", lambda *_a: pytest.fail("a model was asked"))
    monkeypatch.setattr(providers.ModelRouter, "__init__", lambda *_a, **_k: pytest.fail("router"))
    ready(client)
    assert client.get(got("package", store="shopify")).status_code == 200


def test_the_settings_are_checked_at_boot(monkeypatch):
    acq_pictures.validate_pack()
    broken = json.loads(json.dumps(PACK))
    broken["stores"]["amazon"]["side"] = 9000
    monkeypatch.setattr(acq_pictures, "pack", lambda: broken)
    with pytest.raises(acq_costs.PackError, match="keep_px"):
        acq_pictures.validate_pack()
