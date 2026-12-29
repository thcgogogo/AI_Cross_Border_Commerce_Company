"""
acq_pictures.py — 商品素材: 商品图片, from the photos a seller uploads to a set of pictures for each
store. No model and no network: a photo never leaves this computer.

One product has one `acq_drafts` row of kind `pictures`. It holds what the seller said (angles,
checked outlines, sizes, lines of text) and what was measured in each photo; the pictures of every
store are planned and drawn again on each request (acq_pictures_engine). The photos themselves are
files in <DATA_DIR>/pictures/<company id>/, encrypted when the install has keys.

A photo is stored upright, in ordinary screen colours and without its metadata: phones write the
place where it was taken into the file. A file that says AI made it is refused, because its mark
would be lost on the way and the sets are made from real photos.
"""
import functools
import hashlib
import io
import json
import logging
import os
import re
import tempfile
import threading
import uuid
import zipfile
from datetime import datetime
from decimal import Decimal, InvalidOperation

import numpy as np
from PIL import Image, ImageCms, ImageOps

from . import (acq_costs, acq_drafts, acq_listing, acq_outreach, config, crypto, file_lock,
               site_owner, studio)
from . import acq_pictures_engine as engine
from .acq_costs import PackError, ProductError
from .acq_imports import AMAZON
from .db import session_scope
from .models import ACQ_DRAFT_SAVED, ACQ_PICTURES, AcqDraft

RULES = ("max_photos", "max_megapixels", "keep_px", "work_px", "blur_max", "dark_max", "same_hash",
         "same_colour", "white_from", "edge_plain", "rough_max", "fill", "size_fill", "ratio_off",
         "max_texts", "text_chars", "jpeg_quality")
MAX_FACTS, PREVIEW_PX, TRIES = 40, 640, 5
UNITS = ("in", "cm")
OLD = "页面不是最新的，请刷新后再试。"
_HEIC = re.compile(rb"ftyp(?:heic|heix|hevc|hevx|heim|heis|mif1|msf1)")
_BY_AI = re.compile(rb"trainedalgorithmicmedia|contains-synthetic-performer|AIGC", re.I)
BUSY = "现在同时处理的照片太多，请过一分钟再试。"
WAIT = 60                       # seconds: a photo takes one or two
_ONE = threading.Lock()
log = logging.getLogger(__name__)


def _one_at_a_time(work):
    """An open photo takes 150 to 600 MB. They wait for each other on the whole server, or a few
    sellers with a photo at the same moment fill its memory and Linux ends a web process."""
    @functools.wraps(work)
    def waits(*args, **kwargs):
        with _ONE, file_lock.alone("photos", WAIT, ProductError(BUSY, 503)):
            return work(*args, **kwargs)
    return waits


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def pack():
    data = acq_costs.need(acq_costs.load_yaml("product_pictures"), "product_pictures",
                          ("rules", "angles", "one_each", "stores", "picture_words", "look"))
    acq_costs.need(data["rules"], "product_pictures", RULES)
    return data


def validate_pack():
    """Called at boot."""
    data = pack()
    for name, store in data["stores"].items():
        acq_costs.need(store, "product_pictures", ("label", "source", "side"))
        if not isinstance(store.get("text"), bool):
            raise PackError(f"product_pictures.yaml: {name}: text must be true or false")
        if store["side"] > data["rules"]["keep_px"]:
            raise PackError(f"product_pictures.yaml: {name}: side is larger than keep_px")
    if not set(data["one_each"]) <= set(data["angles"]):
        raise PackError("product_pictures.yaml: one_each names an unknown angle")
    for words in [data["look"], *data["picture_words"].values()]:
        if not all(isinstance(w, str) and w for w in words):
            raise PackError(f"product_pictures.yaml: every word must be text: {words}")


# ---------------------------------------------------------------------------
# The files
# ---------------------------------------------------------------------------
def folder(company_id):
    return os.path.join(config.data_path("DATA_DIR", "data"), "pictures", str(int(company_id)))


def _put(company_id, raw):
    """Store a file and return its name."""
    home, name = folder(company_id), uuid.uuid4().hex
    os.makedirs(home, mode=0o700, exist_ok=True)
    with open(os.path.join(home, name), "xb") as f:
        f.write(crypto.encrypt_bytes(raw))
    return name


def _open(company_id, name):
    """A stored picture. Its name comes from the row, never from a request."""
    try:
        return Image.open(io.BytesIO(crypto.read_plaintext(os.path.join(folder(company_id), name))),
                          formats=["JPEG", "PNG"])
    except (OSError, ValueError) as e:
        log.warning("a product photo cannot be read: %s", type(e).__name__)
        raise ProductError("这张照片打不开了：文件不在了，或者站点的加密设置变了。请删除后重新上传。",
                           410) from e


def _remove(company_id, names):
    for name in filter(None, names):
        try:
            os.remove(os.path.join(folder(company_id), name))
        except FileNotFoundError:
            pass


def _files(photo):
    return [photo["file"], (photo["outline"] or {}).get("file")]


# ---------------------------------------------------------------------------
# Reading an upload
# ---------------------------------------------------------------------------
def _said_by_ai(image):
    """Whether the file carries a mark that AI made or changed it."""
    parts = [*image.info.values(), *(c for _name, c in getattr(image, "applist", [])),
             *(c[1] for c in getattr(image, "private_chunks", []))]
    return any(_BY_AI.search(p.encode("utf-8", "ignore") if isinstance(p, str) else p)
               for p in parts if isinstance(p, (str, bytes)))


def _screen_colours(image, profile):
    """RGB as screens show it. Newer phones save a wider range of colours, which would look dull
    once the profile is gone."""
    if profile:
        try:
            return ImageCms.profileToProfile(
                image, ImageCms.ImageCmsProfile(io.BytesIO(profile)),
                ImageCms.createProfile("sRGB"), outputMode="RGB")
        except (ImageCms.PyCMSError, OSError, ValueError):
            log.info("a photo has a colour profile that cannot be read")
    return image.convert("RGB")


def read_photo(raw, rules):
    """(RGB picture, how solid each pixel is or None, [width, height] of the file)."""
    if _HEIC.match(raw[4:12]):
        raise ProductError("这是 iPhone 的 HEIC 照片，请先转成 JPG：在 iPhone 上直接打开这个页面上传会自动转换；"
                           "或者在「设置 → 相机 → 格式」里选「兼容性最佳」再拍。")
    try:
        image = Image.open(io.BytesIO(raw), formats=["JPEG", "PNG", "WEBP"])
        size = list(image.size)
        if size[0] * size[1] > rules["max_megapixels"] * 1_000_000:
            raise ProductError(f"这张照片超过 {rules['max_megapixels']} 百万像素，请先缩小。")
        if image.format in ("PNG", "WEBP") and getattr(image, "n_frames", 1) > 1:
            raise ProductError("这是动图，请上传照片。")
        if image.format not in ("PNG", "WEBP"):
            image.draft(None, (rules["keep_px"],) * 2)      # large files open at half size or less
        image.load()
        if _said_by_ai(image):
            raise ProductError("这个文件带有「AI 生成或修改」的标记。请上传真实拍摄的照片。")
        profile = image.info.get("icc_profile")
        image = engine.shrink(ImageOps.exif_transpose(image), rules["keep_px"])
    except ProductError:
        raise
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as e:
        raise ProductError("这个文件打不开。请上传 JPG、PNG 或 WebP 照片。") from e
    if image.mode.startswith(("I", "F")):
        raise ProductError("这是 16 位的图片，请先存成普通的 JPG 或 PNG。")
    alpha = None
    if image.has_transparency_data:
        image = image.convert("RGBA")
        alpha = image.getchannel("A")
        image = image.convert("RGB")
        if alpha.getextrema()[0] >= 250:
            alpha = None                                    # says nothing: every pixel is solid
        elif alpha.getextrema()[1] < 128:
            raise ProductError("这张图片是空的。")
    # An original turned on its side has its width and height the other way round.
    turned = (image.width > image.height) != (size[0] > size[1]) and size[0] != size[1]
    return _screen_colours(image, profile), alpha, size[::-1] if turned else size


def _stored(image, alpha):
    out = io.BytesIO()
    if alpha is None:
        image.save(out, "JPEG", quality=95, subsampling=0)
    else:
        whole = image.copy()
        whole.putalpha(alpha)
        whole.save(out, "PNG", compress_level=4)
    return out.getvalue()


def _parts(image):
    """(RGB, alpha or None) of a stored photo."""
    if image.mode == "RGBA":
        return image.convert("RGB"), image.getchannel("A")
    return image.convert("RGB"), None


def _png(mask):
    out = io.BytesIO()
    Image.fromarray(mask.astype(np.uint8) * 255).save(out, "PNG")
    return out.getvalue()


def _suggested(company_id, image, alpha, rules):
    """The outline the app proposes, or None. A transparent file brings its own."""
    small = engine.shrink(image, rules["work_px"])
    if alpha is not None:
        mask, how, name = np.asarray(alpha.resize(small.size, Image.LANCZOS)) > 127, "file", None
        if not mask.any():
            return None
    else:
        how, mask = engine.suggest(small, rules)
        if how is None:
            return None
        name = _put(company_id, _png(mask))
    return {"how": how, "ok": False, "file": name, **engine.outline(small, mask)}


# ---------------------------------------------------------------------------
# The stored row
# ---------------------------------------------------------------------------
def _rows(session, company_id, platform, product_id=None, kind=ACQ_PICTURES):
    found = session.query(AcqDraft).filter_by(company_id=company_id, platform=platform, kind=kind)
    if product_id is not None:
        found = found.filter_by(product_id=product_id)
    return found.order_by(AcqDraft.id)      # two first uploads at once: the older row counts


def _names(company_id, platform):
    if platform not in acq_costs.platform_packs():
        raise ProductError("没有这个平台。", 404)
    return studio.names(company_id, platform)


def _product(company_id, platform, product_id):
    name = _names(company_id, platform).get(product_id)
    if name is None:
        raise ProductError("没有这个商品。", 404)
    return {"platform": platform, "product_id": product_id, "name": name}


def _empty():
    return {"photos": [], "texts": [], "facts": [],
            "details": {"main": None, "size_photo": None, "unit": "in", "height": "", "width": "",
                        "depth": ""}}


def _content(row):
    if row is None:
        return _empty()
    content = acq_drafts.read(row.facts_json)
    if content is None:                     # never write over what another key still opens
        raise ProductError(site_owner.said(
            row.company_id, owner="保存的内容打不开了：服务器的加密密钥（FERNET_KEYS）换过。请放回原来的密钥。",
            seller=f"保存的内容打不开了：站点的加密设置变了，{site_owner.OWNERS_TURN}"), 410)
    return content


def _photos(row):
    """The photos of a row, or none when it cannot be read any more."""
    try:
        return _content(row)["photos"]
    except ProductError:
        return []


def _load(company_id, platform, product_id, kind=ACQ_PICTURES, empty=_empty):
    with session_scope() as session:
        row = _rows(session, company_id, platform, product_id, kind).first()
        return _content(row) if row else empty()


def _photo(content, photo_id):
    photo = next((p for p in content["photos"] if p["id"] == photo_id), None)
    if photo is None:
        raise ProductError("这张照片已经不在了，请刷新页面。", 404)
    return photo


def _change(company_id, platform, product_id, change, kind=ACQ_PICTURES, empty=_empty):
    """Apply `change(content)` to the stored row and return what it returns. When another request
    was faster, it is applied again to the new content."""
    for _try in range(TRIES):
        with session_scope() as session:
            row = _rows(session, company_id, platform, product_id, kind).first()
            if row is None:
                session.add(AcqDraft(company_id=company_id, platform=platform,
                                     product_id=product_id, kind=kind,
                                     state=ACQ_DRAFT_SAVED, facts_json=acq_drafts.write(empty())))
                continue
            draft_id, before = row.id, row.facts_json
            content = _content(row)
        result = change(content)
        with session_scope() as session:
            if session.query(AcqDraft).filter_by(id=draft_id, facts_json=before).update(
                    {"facts_json": acq_drafts.write(content), "updated_at": datetime.utcnow()},
                    synchronize_session=False):
                return result
    raise ProductError(OLD, 409)


# ---------------------------------------------------------------------------
# What the seller does
# ---------------------------------------------------------------------------
@_one_at_a_time
def add_photo(company_id, platform, product_id, raw, filename):
    """Measure one photo, store it and propose an outline."""
    _product(company_id, platform, product_id)
    rules, digest = pack()["rules"], hashlib.sha256(raw).hexdigest()

    def room(content):
        if any(p["digest"] == digest for p in content["photos"]):
            raise ProductError("这张照片已经上传过了。", 409)
        if len(content["photos"]) >= rules["max_photos"]:
            raise ProductError(f"每个商品最多 {rules['max_photos']} 张照片。请先删掉不用的。")

    room(_load(company_id, platform, product_id))
    image, alpha, original = read_photo(raw, rules)
    name = " ".join(os.path.basename((filename or "").replace("\\", "/")).split())[-80:]
    photo = {"id": uuid.uuid4().hex[:12], "name": name, "digest": digest,
             "size": list(image.size), "original": original, "angle": None, "marks": None,
             "crop": 50, **engine.measure(image, rules)}
    photo["file"], photo["outline"] = _put(company_id, _stored(image, alpha)), None
    try:
        photo["outline"] = _suggested(company_id, image, alpha, rules)

        def add(content):
            room(content)
            content["photos"].append(photo)
        _change(company_id, platform, product_id, add)
    except BaseException:
        _remove(company_id, _files(photo))
        raise
    return photo["id"]


def edit_photo(company_id, platform, product_id, photo_id, form):
    """{angle, marks, crop, main}: only what is given is changed."""
    angles = pack()["angles"]
    if form.get("angle") and form["angle"] not in list(angles):     # a list has no hash
        raise ProductError("没有这个角度。")
    if form.get("marks") is not None and not isinstance(form["marks"], bool):
        raise ProductError("请选「有」或「没有」。")
    crop = form.get("crop", 50)
    if isinstance(crop, bool) or not isinstance(crop, (int, float)) or not 0 <= crop <= 100:
        raise ProductError("裁剪的位置要在 0 到 100 之间。")

    def change(content):
        photo = _photo(content, photo_id)
        if "angle" in form:
            photo["angle"] = form["angle"] or None
        if "marks" in form:
            photo["marks"] = form["marks"]
        if "crop" in form:
            photo["crop"] = round(crop)
        if "main" in form:
            details = content["details"]
            if form["main"]:
                details["main"] = photo_id
            elif details["main"] == photo_id:
                details["main"] = None

    _change(company_id, platform, product_id, change)


def delete_photo(company_id, platform, product_id, photo_id):
    def change(content):
        photo = _photo(content, photo_id)
        content["photos"].remove(photo)
        for key in ("main", "size_photo"):
            if content["details"][key] == photo_id:
                content["details"][key] = None
        for line in content["texts"]:
            if line["photo"] == photo_id:
                line["photo"] = None
        return _files(photo)

    _remove(company_id, _change(company_id, platform, product_id, change))


def _swap_outline(company_id, platform, product_id, photo_id, outline):
    """Replace a photo's outline and forget the file of the old one."""
    def change(content):
        photo = _photo(content, photo_id)
        old = (photo["outline"] or {}).get("file")
        photo["outline"] = outline
        return old

    try:
        old = _change(company_id, platform, product_id, change)
    except BaseException:
        _remove(company_id, [(outline or {}).get("file")])
        raise
    _remove(company_id, [old])


def save_outline(company_id, platform, product_id, photo_id, raw):
    """The outline the seller corrected, as a PNG that is white where the product is. Saving it
    says it is right."""
    rules = pack()["rules"]
    photo = _photo(_load(company_id, platform, product_id), photo_id)
    image, alpha = _parts(_open(company_id, photo["file"]))
    small = engine.shrink(image, rules["work_px"])
    try:
        drawn = Image.open(io.BytesIO(raw), formats=["PNG"])
        if drawn.size != small.size:
            raise ProductError(OLD, 409)
        mask = np.asarray(drawn.convert("L")) > 127
    except ProductError:
        raise
    except (OSError, ValueError, SyntaxError) as e:
        raise ProductError("轮廓没有传完整，请再保存一次。") from e
    if alpha is not None:
        mask = mask & (np.asarray(alpha.resize(small.size, Image.LANCZOS)) > 127)
    if mask.mean() < .001:
        raise ProductError("轮廓里没有商品。请先圈出商品。")
    outline = {"how": "hand", "ok": True, **engine.outline(small, mask)}
    _swap_outline(company_id, platform, product_id, photo_id,
                  {**outline, "file": _put(company_id, _png(mask))})


def confirm_outline(company_id, platform, product_id, photo_id, ok):
    """轮廓正确, or 不用抠图: the photo is then used as it is."""
    def change(content):
        photo = _photo(content, photo_id)
        if ok and not photo["outline"]:
            raise ProductError("还没有轮廓，请先圈出商品。")
        if photo["outline"]:
            photo["outline"]["ok"] = ok

    _change(company_id, platform, product_id, change)


def suggest_again(company_id, platform, product_id, photo_id):
    """Forget the seller's outline and propose one again."""
    photo = _photo(_load(company_id, platform, product_id), photo_id)
    image, alpha = _parts(_open(company_id, photo["file"]))
    _swap_outline(company_id, platform, product_id, photo_id,
                  _suggested(company_id, image, alpha, pack()["rules"]))


def _length(value, label, problems):
    text = str(value if value is not None else "").strip().replace("，", ".")
    if not text:
        return ""
    try:
        number = Decimal(text)
        if re.fullmatch(r"\d{1,4}(\.\d{1,2})?", text) and number > 0:
            return f"{number.normalize():f}"
    except InvalidOperation:
        pass
    problems.append(f"{label}要填大于 0 的数字，最多两位小数。")
    return ""


def save_details(company_id, platform, product_id, form):
    """{unit, height, width, depth, size_photo, facts, texts: [{photo, text}]}."""
    _product(company_id, platform, product_id)
    rules, problems = pack()["rules"], []
    typed = {key: _length(form.get(key), label, problems)
             for key, label in (("height", "高"), ("width", "宽"), ("depth", "深"))}
    unit = form.get("unit") or "in"
    if unit not in UNITS:
        problems.append("单位只能是英寸或厘米。")
    if any(typed.values()) and not (typed["height"] and typed["width"]):
        problems.append("尺寸图要同时填高和宽。")
    facts = acq_drafts.lines(form.get("facts"), "商品事实", MAX_FACTS, 300, problems)
    rows = form.get("texts") or []
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ProductError("图片文字的格式不对。")
    lines = [{"text": acq_drafts.line(r.get("text"), "图片里的文字", 200, problems),
              "photo": r.get("photo") or None} for r in rows]
    lines = [r for r in lines if r["text"]]
    if len(lines) > rules["max_texts"]:
        problems.append(f"最多 {rules['max_texts']} 张文字图。")
    if problems:
        raise ProductError(list(dict.fromkeys(problems)))
    size_photo = form.get("size_photo") or None

    def change(content):
        for photo_id in filter(None, [size_photo, *(r["photo"] for r in lines)]):
            _photo(content, photo_id)
        content["details"].update(typed, unit=unit, size_photo=size_photo)
        content["facts"], content["texts"] = facts, lines

    _change(company_id, platform, product_id, change)


def delete(company_id, platform, product_id):
    """Forget the photos and everything said about them."""
    _product(company_id, platform, product_id)
    with session_scope() as session:
        rows = _rows(session, company_id, platform, product_id).all()
        files = [name for row in rows for p in _photos(row) for name in _files(p)]
        for row in rows:
            session.delete(row)
    _remove(company_id, files)
    return len(rows)


# ---------------------------------------------------------------------------
# For the page
# ---------------------------------------------------------------------------
def _known(company_id, platform, product_id):
    """(facts, other brands) the seller typed in elsewhere: Listing 改进 or 邀请与样品跟进."""
    with session_scope() as session:
        if platform == AMAZON:
            row = acq_listing._rows(session, company_id, product_id).first()
            content = acq_drafts.read(row.facts_json) if row else None
            return (content["facts"], acq_listing._others(content)) if content else ([], [])
        row = acq_outreach._facts_row(session, company_id, product_id)
        content = acq_drafts.read(row.facts_json) if row else None
        return (content or {}).get("facts") or [], []


def facts_of(company_id, platform, product_id, content):
    """(every fact a line of text may rest on, other brands, the facts known from elsewhere)."""
    known, others = _known(company_id, platform, product_id)
    details = content["details"]
    sizes = [engine.inches_and_cm(details[k], details["unit"])
             for k in ("height", "width", "depth") if details[k]]
    return [*known, *content["facts"], *sizes], others, known


def _judged(company_id, platform, product_id, content, data):
    """(the lines of text with what is wrong with each, the facts known from elsewhere)."""
    facts, others, known = facts_of(company_id, platform, product_id, content)
    words_pack = acq_listing.pack()
    return [{**line, "problems": engine.text_problems(line["text"], facts, others, data,
                                                      words_pack)}
            for line in content["texts"]], known


def _stamp(picture, photo, details):
    """Changes when the finished picture would look different, so that a browser can keep it."""
    outline = photo["outline"] or {}
    size = [details[k] for k in ("unit", "height", "width", "depth")]
    seen = [picture["kind"], picture["size"], picture.get("text"), photo["file"], photo["crop"],
            outline.get("ok"), outline.get("file"), size if picture["kind"] == engine.SIZE else 0]
    return hashlib.sha256(json.dumps(seen).encode()).hexdigest()[:12]


def _asin(platform, product_id):
    return product_id if platform == AMAZON and not studio.no_id(product_id) else ""


def overview(company_id, platform):
    """Every product of a platform, and how many photos it has."""
    names = _names(company_id, platform)
    with session_scope() as session:
        photos = {}
        for row in _rows(session, company_id, platform):
            photos.setdefault(row.product_id, len(_photos(row)))
    return {"products": [{"product_id": code, "name": name, "photos": photos.get(code, 0)}
                         for code, name in names.items()]}


def payload(company_id, platform, product_id):
    """Everything the page shows about one product."""
    data, product = pack(), _product(company_id, platform, product_id)
    rules, content = data["rules"], _load(company_id, platform, product_id)
    photos, details = content["photos"], content["details"]
    lines, known = _judged(company_id, platform, product_id, content, data)
    main, same = engine.main_photo(photos, details["main"], rules), engine.twins(photos, rules)
    names = {p["id"]: p["name"] for p in photos}
    shown = [{"id": p["id"], "name": p["name"], "size": p["size"], "original": p["original"],
              "angle": p["angle"], "marks": p["marks"], "crop": p["crop"],
              "warnings": engine.warnings(p, rules), "twin": names.get(same.get(p["id"])),
              "main": p is main, "chosen": details["main"] == p["id"],
              "outline": p["outline"] and {"how": p["outline"]["how"], "ok": p["outline"]["ok"],
                                           "file": p["outline"]["file"] or "alpha"}}
             for p in photos]
    order, by_id, stores = engine.rank(photos, rules), {p["id"]: p for p in photos}, []
    for key, store in data["stores"].items():
        planned = engine.plan(key, photos, details, lines, data, _asin(platform, product_id))
        for x in planned["pictures"]:
            x["key"] = _stamp(x, by_id[x["photo"]], details)
        stores.append({"key": key, "label": store["label"], "source": store["source"],
                       "advised": store.get("advised"), "square": bool(store.get("square")),
                       **planned})
    return {"product": product, "photos": sorted(shown, key=lambda p: order.index(p["id"])),
            "angles": [{"key": k, "label": v} for k, v in data["angles"].items()],
            "limits": {k: rules[k] for k in ("max_photos", "max_texts", "text_chars")},
            "details": details, "texts": lines, "facts": content["facts"], "known": known,
            "look": data["look"], "stores": stores}


def view(company_id, platform, product_id, photo_id, what):
    """(bytes, type) of a photo or of its outline, at the size both are worked on."""
    rules = pack()["rules"]
    photo = _photo(_load(company_id, platform, product_id), photo_id)
    size = engine.shrink(Image.new("L", tuple(photo["size"])), rules["work_px"]).size
    outline = photo["outline"]
    if what == "outline" and outline and outline["file"]:
        return _png(np.asarray(_open(company_id, outline["file"])) > 127), "image/png"
    if what == "outline" and not outline:
        return _png(np.zeros(size[::-1], bool)), "image/png"
    image, alpha = _parts(_open(company_id, photo["file"]))
    if what == "outline":
        return _png(np.asarray(alpha.resize(size, Image.LANCZOS)) > 127), "image/png"
    if alpha is not None:
        white = Image.new("RGB", image.size, (255, 255, 255))
        white.paste(image, (0, 0), alpha)
        image = white
    out = io.BytesIO()
    engine.shrink(image, rules["work_px"]).save(out, "JPEG", quality=88)
    return out.getvalue(), "image/jpeg"


# ---------------------------------------------------------------------------
# The finished pictures
# ---------------------------------------------------------------------------
def _set(company_id, platform, product_id, store):
    """(content, the store's pictures, settings)."""
    data = pack()
    _product(company_id, platform, product_id)
    if store not in data["stores"]:
        raise ProductError("没有这个店铺平台。", 404)
    content = _load(company_id, platform, product_id)
    lines, _known_facts = _judged(company_id, platform, product_id, content, data)
    return content, engine.plan(store, content["photos"], content["details"], lines, data,
                                _asin(platform, product_id))["pictures"], data


@_one_at_a_time
def draw(company_id, content, picture, data, longest=None):
    """One finished picture of a set, as RGB."""
    photo = _photo(content, picture["photo"])
    image, alpha = _parts(_open(company_id, photo["file"]))
    outline, solid = photo["outline"], None
    if outline and outline["ok"]:
        mask = _open(company_id, outline["file"]).convert("L") if outline["file"] else None
        solid = (mask, alpha)
    elif alpha is not None:                      # not cut out: white shows through
        white = Image.new("RGB", image.size, (255, 255, 255))
        white.paste(image, (0, 0), alpha)
        image = white
    return engine.render(picture, image, solid, content["details"], photo["crop"], data, longest)


def _draw(company_id, content, picture, data, longest=None):
    return engine.save(draw(company_id, content, picture, data, longest), data["rules"])


def picture(company_id, platform, product_id, store, at, full=False):
    """(bytes, file name) of one picture of a store's set, or a small preview of it."""
    content, pictures, data = _set(company_id, platform, product_id, store)
    if not 0 <= at < len(pictures):
        raise ProductError("这张图已经不在了，请刷新页面。", 404)
    raw = _draw(company_id, content, pictures[at], data, None if full else PREVIEW_PX)
    return raw, pictures[at]["name"]


def package(company_id, platform, product_id, store):
    """(an open ZIP file, its name) with every picture of a store's set. A picture that fails the
    last look at the finished file stops the download."""
    content, pictures, data = _set(company_id, platform, product_id, store)
    if not pictures:
        raise ProductError("这个平台还没有可以下载的图。")
    out = tempfile.TemporaryFile()
    try:
        with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:
            for picture in pictures:
                raw = _draw(company_id, content, picture, data)
                why = engine.broken(raw, picture)
                if why:
                    raise ProductError(f"{picture['name']} 没有通过最后检查：{why}。", 500)
                z.writestr(picture["name"], raw)
        out.seek(0)
    except BaseException:
        out.close()
        raise
    safe = re.sub(r"[^\w-]", "_", product_id)
    return out, f"{safe}-{store}.zip"
