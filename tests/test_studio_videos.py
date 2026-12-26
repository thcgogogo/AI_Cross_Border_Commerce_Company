"""
test_studio_videos.py — 商品素材: 商品视频, one video per store from finished pictures and own clips.

  - What a store's video shows: long enough, never too long, and a reason for whatever is left out
    or missing.
  - The product keeps its pixels: a picture is moved closer or away and never enlarged.
  - Clips: what is refused, and that sound, place and phone are not kept.
  - Captions go through the fact check of 商品图片; TikTok Shop gets none.
  - A video is made in the background, one at a time per product, and looked at before it is
    offered. A change afterwards is said; a failure keeps the old one.
  - Files go with the row; one company never sees another's; no model is asked.

ffmpeg is replaced by a small stand-in, so the tests run where it is not installed. Where it is,
the last test makes real videos too. Everything is drawn, and nothing goes online. Run from the
project root:

    .venv/bin/python -m pytest tests/test_studio_videos.py -v
"""
import io
import json
import os
import struct
import subprocess
import sys
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pytest
from cryptography.fernet import Fernet
from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import acq_costs, acq_listing, acq_pictures, acq_videos, config, db  # noqa: E402
from agent_team import acq_videos_engine as engine  # noqa: E402
from agent_team.customers import CustomerStore  # noqa: E402
from agent_team.models import ACQ_VIDEOS, AcqDraft  # noqa: E402

PACK, SETS, WORDS = acq_videos.pack(), acq_pictures.pack(), acq_listing.pack()
RULES, STORES = PACK["rules"], PACK["stores"]
REAL_TOOLS = config.video_tools()
BLUE, WHITE = (30, 80, 170), (255, 255, 255)


# ---------------------------------------------------------------------------
# What a video shows
# ---------------------------------------------------------------------------
def shown(n):
    return [{"name": f"PT{i:02}.jpg"} for i in range(n)]


def clip(clip_id="c1", length=5.0, **more):
    return {"id": clip_id, "name": f"{clip_id}.mov", "start": 0, "length": length, "caption": "",
            "problems": [], **more}


def board(store, n=0, clips=()):
    return engine.storyboard(STORES[store], shown(n), list(clips), RULES)


def test_amazon_gets_a_little_more_than_its_minute():
    got = board("amazon", 8)
    assert 60 <= got["seconds"] <= 63 and not got["why"] and not got["left_out"]
    assert [s["at"] for s in got["scenes"]] == list(range(8))


def test_the_main_picture_opens_and_the_clips_follow():
    got = board("shopify", 3, [clip("a"), clip("b")])
    assert [(s["kind"], s.get("id", s.get("at"))) for s in got["scenes"]] == [
        ("picture", 0), ("clip", "a"), ("clip", "b"), ("picture", 1), ("picture", 2)]


def test_too_little_for_a_minute_says_what_is_missing():
    got = board("amazon", 5, [clip(length=5.5)])
    assert got["seconds"] == 45.5
    assert "只够 45.5 秒" in got["why"] and "至少要 60 秒" in got["why"]
    assert "再加 2 张图片" in got["why"] and "15 秒手机视频" in got["why"]
    assert not board("amazon", 7, [clip(length=5.5)])["why"]             # two more are enough


def test_nothing_to_show_is_no_video():
    got = board("tiktok")
    assert got["scenes"] == [] and got["why"]


def test_what_does_not_fit_is_named():
    got = board("tiktok", 9, [clip("a", 12.0), clip("b", 20.0)])
    assert got["seconds"] <= STORES["tiktok"]["longest"]
    left = [x["what"] for x in got["left_out"]]
    assert left[0] == "视频「b.mov」" and left[1:] == [f"图片 PT{i:02}.jpg" for i in (6, 7, 8)]
    assert all("最长做 30 秒" in x["why"] for x in got["left_out"])


@pytest.mark.parametrize("store", STORES)
def test_a_video_is_never_outside_the_limits(store):
    low, high = RULES["picture_seconds"]
    for n in range(10):
        for lengths in ((), (1.0,), (7.3, 6.0), (30.0,), (45.5, 60.0, 90.0), (6.0,) * 8):
            got = board(store, n, [clip(str(i), x) for i, x in enumerate(lengths)])
            assert got["seconds"] <= STORES[store]["longest"] + .1
            assert got["why"] or got["seconds"] >= STORES[store]["shortest"]
            assert all(low <= s["seconds"] <= high + .1 for s in got["scenes"]
                       if s["kind"] == engine.PICTURE)
            assert len(got["scenes"]) + len(got["left_out"]) == n + len(lengths)


def test_a_wrong_caption_keeps_the_clip_out_where_captions_are_shown():
    bad = clip(caption="Holds 99 oz", problems=["数字不对"])
    assert board("shopify", 4, [bad])["left_out"] == [{"what": "视频「c1.mov」", "why": "数字不对"}]
    assert board("tiktok", 4, [bad])["scenes"][1]["caption"] == ""


@pytest.mark.parametrize("text, says", [
    ("Holds 99 oz", "99"), ("Buy now", "下单"), ("See northline.com", "网址"),
    ("Only $9", "价格"), ("防漏", "写不出来"), ("Best seller", "徽章")])
def test_captions_that_may_not_stand_in_a_video(text, says):
    found = engine.caption_problems(text, ["Leakproof lid", "Holds 25 oz"], [], PACK, SETS, WORDS)
    assert says in "".join(found) and "图片里的文字" not in "".join(found)


def test_a_caption_backed_by_the_facts_is_fine():
    assert engine.caption_problems("Leakproof lid, 25 oz", ["Leakproof lid", "Holds 25 oz"], [],
                                   PACK, SETS, WORDS) == []


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------
def product(size=(2000, 2000)):
    image = Image.new("RGB", size, WHITE)
    ImageDraw.Draw(image).rectangle([round(n * k) for k in (.3, .7) for n in size], fill=BLUE)
    return image


def blue(frame):
    """Width and height of what is blue in a frame."""
    pixels = np.asarray(frame).astype(int)
    ys, xs = np.nonzero(np.abs(pixels - BLUE).max(axis=2) < 40)
    return xs.max() - xs.min() + 1, ys.max() - ys.min() + 1


@pytest.mark.parametrize("shape", [(1920, 1080), (720, 1280)])
def test_a_picture_comes_slowly_closer_and_ends_whole(shape):
    canvas = engine.stage(product(), shape, RULES["zoom"])
    film = list(engine.frames(canvas, shape, 10, RULES["zoom"], True))
    assert len(film) == 10 and all(f.size == shape for f in film)
    wide = [blue(f)[0] for f in film]
    assert wide == sorted(wide) and wide[-1] > wide[0]
    assert abs(wide[-1] - min(shape) * .4) <= 2                          # as large as it fits
    assert abs(blue(film[-1])[0] - blue(film[-1])[1]) <= 1               # and not stretched
    away = list(engine.frames(canvas, shape, 10, RULES["zoom"], False))
    assert [blue(f)[0] for f in away] == wide[::-1]


def test_white_stays_white_and_a_small_picture_stays_small():
    canvas = engine.stage(product((600, 600)), (1080, 1920), RULES["zoom"])
    last = list(engine.frames(canvas, (1080, 1920), 2, RULES["zoom"], True))[-1]
    assert last.getpixel((0, 0)) == last.getpixel((1079, 1919)) == WHITE
    assert abs(blue(last)[0] - 240) <= 1


def test_a_photo_of_another_shape_stands_before_itself_out_of_focus():
    photo = Image.new("RGB", (1500, 1000), (200, 60, 60))
    frame = next(engine.frames(engine.stage(photo, (720, 1280), .06), (720, 1280), 1, .06, True))
    assert frame.getpixel((360, 640)) == (200, 60, 60)
    r, g, b = frame.getpixel((360, 60))
    assert r > g + 60 and r > b + 60                                     # its own colour, lighter


@pytest.mark.parametrize("shape", [(1920, 1080), (1080, 1920)])
def test_a_caption_is_inside_the_picture_and_leaves_the_rest_alone(shape):
    raw = Image.new("RGB", shape, BLUE).tobytes()
    text = "Leakproof lid, stays cold for 24 hours on the go"
    band, (x, y) = engine.caption(text, shape)
    assert x > 0 and y > shape[1] / 2 and x + band.width < shape[0] and y + band.height < shape[1]
    frame = Image.frombytes("RGB", shape, engine.written(raw, shape, (band, (x, y))))
    assert frame.getpixel((shape[0] // 2, y - 5)) == BLUE
    assert np.asarray(frame)[y:y + band.height, x:x + band.width].min(axis=2).max() > 200


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------
def said(**change):
    """What ffprobe says about a phone clip."""
    more = {k: change.pop(k) for k in ("streams", "format") if k in change}
    stream = {"codec_type": "video", "codec_name": "hevc", "width": 1920, "height": 1080,
              "pix_fmt": "yuv420p", "color_space": "bt709", "color_transfer": "bt709",
              "duration": "7.04", **change}
    return {"streams": [{"codec_type": "audio"}, stream], "format": {"duration": "7.1"}, **more}


def test_a_turned_clip_has_its_height_and_width_the_other_way_round():
    facts, why = engine.clip_facts(said(side_data_list=[{"rotation": -90}]), RULES)
    assert not why and facts == {"seconds": 7.0, "size": [1080, 1920], "plain_colours": False}


@pytest.mark.parametrize("found, says", [
    (said(streams=[{"codec_type": "audio"}]), "没有画面"),
    (said(duration=None, format={}), "有多长"),
    (said(duration="nan"), "不到 1 秒"),
    (said(duration="0.5"), "不到 1 秒"),
    (said(duration="95"), "最长 90 秒"),
    (said(width=640, height=360), "480"),
    (said(width=7680, height=4320), "4096"),
    (said(color_transfer="arib-std-b67"), "HDR"),
    (said(color_transfer="smpte2084"), "HDR")])
def test_clips_that_cannot_be_used_say_why(found, says):
    facts, why = engine.clip_facts(found, RULES)
    assert facts is None and says in why


def test_a_clip_can_open_nothing_but_itself():
    """An MP4 is opened as one. Other formats may name addresses that ffmpeg would then visit."""
    scene = {"start": 1.5, "frames": 30}
    for args in (engine.probe_args("in"), engine.keep_args("in", "out"),
                 engine.poster_args("in", "out", 1), engine.clip_args("in", scene, (720, 1280), 30, True)):
        at = args.index("-protocol_whitelist")
        assert args[at + 1] == "file,pipe" and args[at + 2:at + 4] == ["-f", "mov"]
        assert "in" in args[at:]


def test_the_bit_rate_leaves_room_below_the_stores_limit():
    store = STORES["tiktok"]
    for seconds in (9, 20, 30):
        args = engine.encode_args("out", store, RULES, seconds)
        rate = int(args[args.index("-maxrate") + 1][:-1])
        assert rate * (seconds + 1) / 8000 < store["max_mb"]             # a buffer of one second
        assert "-an" in args


def finished(**change):
    more = {k: change.pop(k) for k in ("format", "streams") if k in change}
    return {"streams": [{"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p",
                         "width": 720, "height": 1280, **change}],
            "format": {"duration": "20.0"}, **more}


@pytest.mark.parametrize("found, size, says", [
    (finished(), 4_000_000, ""),
    (finished(), 5_000_001, "5 MB"),
    (finished(width=1280, height=720), 1, "大小"),
    (finished(codec_name="hevc"), 1, "格式"),
    (finished(format={"duration": "12.0"}), 1, "12 秒"),
    (finished(streams=[]), 1, "内容")])
def test_the_last_look_at_a_finished_file(found, size, says):
    why = engine.broken(found, STORES["tiktok"], 20, size)
    assert says in why and bool(why) == bool(says)


def test_the_settings_are_checked_at_boot(monkeypatch):
    acq_videos.validate_pack()
    for change in ({"target": 10}, {"captions": "yes"}, {"shape": [1920, 1081]}, {"source": None}):
        broken = {**PACK, "stores": {**STORES, "amazon": {**STORES["amazon"], **change}}}
        monkeypatch.setattr(acq_videos, "pack", lambda data=broken: data)
        with pytest.raises(acq_costs.PackError):
            acq_videos.validate_pack()


# ---------------------------------------------------------------------------
# On the page, with a stand-in for ffmpeg
# ---------------------------------------------------------------------------
STAND_IN = r'''#!{python} -I
"""Does as ffmpeg and ffprobe do, without looking at a single pixel."""
import json, os, sys
args, out = sys.argv[1:], sys.argv[-1]
here = os.path.dirname(os.path.abspath(__file__))
if os.path.exists(os.path.join(here, "broken")):
    sys.exit("cannot")
if os.path.basename(sys.argv[0]) == "ffprobe":
    raw = open(out, "rb").read()
    if raw.startswith(b"MADE"):
        w, h, rate, frames = json.loads(raw[4:])
        print(json.dumps({{"streams": [{{"codec_type": "video", "codec_name": "h264",
            "pix_fmt": "yuv420p", "width": w, "height": h}}], "format": {{"duration": str(frames / rate)}}}}))
    else:
        print(raw[raw.index(b"{{"):].decode())
elif out == "-":
    chain = args[args.index("-filter_complex") + 1]
    w, h = chain.split("force_original_aspect_ratio=decrease")[0].rsplit("scale=", 1)[1].split(":")[:2]
    for _ in range(int(args[args.index("-frames:v") + 1])):
        sys.stdout.buffer.write(bytes(int(w) * int(h) * 3))
elif args[args.index("-i") + 1] == "-":
    w, h = map(int, args[args.index("-s") + 1].split("x"))
    n = 0
    while chunk := sys.stdin.buffer.read(1 << 20):
        n += len(chunk)
    assert n % (w * h * 3) == 0
    open(out, "wb").write(b"MADE" + json.dumps([w, h, int(args[args.index("-r") + 1]), n // (w * h * 3)]).encode())
elif "mjpeg" in args:
    open(out, "wb").write(b"\xff\xd8poster")
else:
    open(out, "wb").write(open(args[args.index("-i") + 1], "rb").read())
'''


@pytest.fixture
def tools(tmp_path, monkeypatch):
    """The folder of the stand-in. A file `broken` in it makes every call fail."""
    for name in ("ffmpeg", "ffprobe"):
        path = tmp_path / name
        path.write_text(STAND_IN.format(python=sys.executable), encoding="utf-8")
        path.chmod(0o755)
        monkeypatch.setenv(f"{name.upper()}_PATH", str(path))
    # A tenth of the size and a fifth of the frames: the same scenes in a hundredth of the time.
    small = {**PACK, "rules": {**RULES, "fps": 6}, "stores": {
        k: {**s, "shape": [n // 40 * 4 for n in s["shape"]]} for k, s in STORES.items()}}
    monkeypatch.setattr(acq_videos, "pack", lambda: small)
    return tmp_path


def _signed_in(email):
    app.app.config.update(TESTING=True)
    client = app.app.test_client()
    store = CustomerStore()
    if store.find_by_email(email) is None:
        store.create_account("Seller", email, "pw-videos-1", company=f"{email} Co")
    answer = client.post("/api/login", json={"email": email, "password": "pw-videos-1"})
    assert answer.status_code == 200, answer.get_json()
    return client


class Shop:
    """One product of a signed-in seller."""

    def __init__(self, client, name="Bottle"):
        self.client = client
        made = client.post("/api/studio/products", json={"platform": "amazon", "name": name})
        self.code = made.get_json()["product_id"]

    def url(self, tail=""):
        return f"/api/studio/videos/amazon/{self.code}{tail}"

    def get(self, what="product", **more):
        return self.client.get(f"/api/studio/videos/{what}", query_string={
            "platform": "amazon", "product_id": self.code, **more})

    def page(self):
        return self.get().get_json()

    def store(self, key="shopify"):
        return next(s for s in self.page()["stores"] if s["key"] == key)

    def photos(self, n=3):
        for i in range(n):
            image = Image.new("RGB", (900, 900), (40 * i, 90, 200 - 30 * i))
            ImageDraw.Draw(image).ellipse((100 * i, 50, 400 + 100 * i, 800), fill=(250, 200, 20 * i))
            out = io.BytesIO()
            image.save(out, "JPEG")
            r = self.client.post(f"/api/acquisition/pictures/amazon/{self.code}/photos", data={
                "photo": (io.BytesIO(out.getvalue()), f"{i}.jpg")})
            assert r.status_code == 200, r.get_json()
            photo = next(p for p in r.get_json()["photos"] if p["name"] == f"{i}.jpg")
            self.client.post(f"/api/acquisition/pictures/amazon/{self.code}/photos/{photo['id']}",
                             json={"angle": ("front", "back", "left")[i], "marks": False})
        return self

    def clip(self, name="a.mov", raw=None, **change):
        body = raw or b"\0\0\0\x18ftypqt  " + name.encode() + json.dumps(said(**change)).encode()
        return self.client.post(self.url("/clips"), data={"clip": (io.BytesIO(body), name)})

    def make(self, store="shopify"):
        return self.client.post(self.url("/make"), json={"store": store})


@pytest.fixture
def shop(monkeypatch, tools):
    monkeypatch.setattr(app.limiter, "enabled", False)
    return Shop(_signed_in("videos@example.com"))


class Now:
    """A thread that has finished before `start` returns."""

    def __init__(self, target, kwargs, daemon):
        self.go = lambda: target(**kwargs)

    def start(self):
        self.go()


@pytest.fixture
def at_once(monkeypatch):
    monkeypatch.setattr(app, "threading", SimpleNamespace(**{**vars(threading), "Thread": Now}))


def files():
    home = os.path.join(config.data_path("DATA_DIR", "data"), "pictures")
    return sorted(name for _home, _dirs, names in os.walk(home) for name in names)


def test_from_photos_and_a_clip_to_a_video(shop, at_once):
    page = shop.photos().clip().get_json()
    (one,) = page["clips"]
    assert (one["seconds"], one["start"], one["length"]) == (7.0, 0, RULES["clip_seconds"])
    assert shop.get("clip", clip_id=one["id"]).data.startswith(b"\xff\xd8")
    planned = shop.store()
    assert [s["kind"] for s in planned["scenes"]] == ["picture", "clip", "picture", "picture"]
    assert planned["video"] == {"state": "none", "error": ""}
    assert shop.get("file", store="shopify").status_code == 404
    done = next(s for s in shop.make().get_json()["stores"] if s["key"] == "shopify")["video"]
    assert (done["state"], done["old"], done["error"]) == ("ready", False, "")
    assert done["seconds"] == planned["seconds"]
    whole = shop.get("file", store="shopify", download=1)
    assert whole.data.startswith(b"MADE") and "attachment" in whole.headers["Content-Disposition"]
    assert "video-shopify.mp4" in whole.headers["Content-Disposition"]
    part = shop.client.get("/api/studio/videos/file", headers={"Range": "bytes=0-3"}, query_string={
        "platform": "amazon", "product_id": shop.code, "store": "shopify"})
    assert (part.status_code, part.data) == (206, b"MADE")                # Safari asks in pieces


def test_a_change_makes_a_video_old_and_a_new_one_takes_its_place(shop, at_once):
    shop.photos()
    shop.make()
    before = files()
    assert shop.store()["video"]["old"] is False
    clip_id = shop.clip().get_json()["clips"][0]["id"]
    assert shop.store()["video"]["old"] is True
    assert shop.store("tiktok")["video"]["state"] == "none"
    assert shop.make().get_json()
    assert shop.store()["video"]["old"] is False
    assert len(files()) == len(before) + 2                               # the clip and its poster
    shop.client.delete(shop.url(f"/clips/{clip_id}"))
    assert shop.store()["video"]["old"] is True and len(files()) == len(before)


def test_amazon_without_a_minute_is_not_started(shop, at_once):
    shop.photos(2)
    answer = shop.make("amazon")
    assert answer.status_code == 400 and "60 秒" in answer.get_json()["error"]
    assert shop.store("amazon")["video"]["state"] == "none"


def test_clips_are_saved_in_order_and_all_or_none(shop):
    shop.photos()
    shop.clip("a.mov")
    a, b = shop.clip("b.mov").get_json()["clips"]
    rows = [{"id": b["id"], "start": "1.5", "length": "3", "caption": " Matte  finish "},
            {"id": a["id"], "start": "0", "length": "7", "caption": ""}]
    page = shop.client.post(shop.url("/clips"), json={"clips": rows}).get_json()
    assert [(c["name"], c["start"], c["length"], c["caption"]) for c in page["clips"]] == [
        ("b.mov", 1.5, 3.0, "Matte finish"), ("a.mov", 0.0, 7.0, "")]
    for change, says in (({"length": "9"}, "用不了"), ({"start": "x"}, "秒数"),
                         ({"length": "0.5"}, "至少要用 1 秒"), ({"start": "-1"}, "秒数")):
        answer = shop.client.post(shop.url("/clips"), json={
            "clips": [{**rows[0], "caption": "New"}, {**rows[1], **change}]})
        assert answer.status_code == 400 and says in answer.get_json()["error"]
    assert shop.page()["clips"][0]["caption"] == "Matte finish"
    for wrong, status in ((rows[:1], 409), ([rows[0], rows[0]], 409), ("x", 400), ([1, 2], 400)):
        assert shop.client.post(shop.url("/clips"), json={"clips": wrong}).status_code == status


def test_a_caption_is_checked_against_the_facts_of_the_pictures(shop):
    shop.photos()
    one = shop.clip().get_json()["clips"][0]
    row = {"id": one["id"], "start": "0", "length": "3", "caption": "Holds 25 oz"}
    page = shop.client.post(shop.url("/clips"), json={"clips": [row]}).get_json()
    assert page["clips"][0]["problems"]
    assert [x["what"] for x in next(s for s in page["stores"] if s["key"] == "shopify")["left_out"]] \
        == ["视频「a.mov」"]
    shop.client.post(f"/api/acquisition/pictures/amazon/{shop.code}/details",
                     json={"facts": "Holds 25 oz"})
    assert shop.page()["clips"][0]["problems"] == []
    assert shop.store()["scenes"][1]["caption"] == "Holds 25 oz"
    assert shop.store("tiktok")["scenes"][1]["caption"] == ""


def test_clips_that_are_refused_leave_nothing_behind(shop, monkeypatch, tools):
    before = files()
    for raw, says in ((b"#EXTM3U\nhttp://example.com/x.ts", "MP4 或 MOV"), (b"RIFF1234AVI ", "MP4 或 MOV"),
                      (b"\0\0\0\x18ftypisom" + b"trainedAlgorithmicMedia", "AI"),
                      (b"MZ" + bytes(40), "可执行")):
        answer = shop.clip(raw=raw)
        assert answer.status_code == 400 and says in answer.get_json()["error"]
    assert "HDR" in shop.clip(color_transfer="smpte2084").get_json()["error"]
    (tools / "broken").touch()
    assert "MP4 或 MOV" in shop.clip().get_json()["error"]
    (tools / "broken").unlink()
    assert shop.clip().status_code == 200 and shop.clip().status_code == 409
    monkeypatch.setitem(acq_videos.pack()["rules"], "max_clips", 1)
    assert "最多 1 段" in shop.clip("b.mov").get_json()["error"]
    assert len(files()) == len(before) + 2


def test_without_ffmpeg_the_page_says_how_to_get_it(shop, monkeypatch):
    shop.photos()
    monkeypatch.setattr(config, "video_tools", lambda: None)
    page = shop.page()
    assert page["tool"] is False and any("brew install ffmpeg" in x for x in page["install"])
    assert page["stores"][2]["scenes"]                                    # the plan is still there
    for answer in (shop.clip(), shop.make()):
        assert answer.status_code == 503 and "ffmpeg" in answer.get_json()["error"]


def _content(shop):
    with db.session_scope() as session:
        row = session.query(AcqDraft).filter_by(kind=ACQ_VIDEOS, product_id=shop.code).one_or_none()
        return row and acq_pictures._content(row)


def _company(shop):
    with db.session_scope() as session:
        return session.query(AcqDraft.company_id).filter_by(product_id=shop.code).first()[0]


def test_one_video_at_a_time_and_a_cut_off_run_can_start_again(shop, monkeypatch, at_once):
    shop.photos()
    who = (_company(shop), "amazon", shop.code)
    first = acq_videos.begin(*who, "shopify")
    assert shop.store()["video"]["state"] == "making"
    assert shop.make("shopify").status_code == shop.make("tiktok").status_code == 409
    late = (datetime.utcnow() - timedelta(minutes=RULES["stuck_minutes"] + 1)).isoformat()
    acq_videos._change(*who, lambda c: c["videos"]["shopify"].update(since=late))
    assert shop.store()["video"]["state"] == "none" and "中途停了" in shop.store()["video"]["error"]
    before = files()
    shop.make()
    now = shop.store()["video"]
    acq_videos.make(**first)                                             # the first one comes back late
    assert shop.store()["video"] == now and len(files()) == len(before) + 1


def test_a_failure_is_said_and_keeps_the_old_video(shop, at_once, monkeypatch, tools):
    shop.photos()
    shop.make()
    old = shop.get("file", store="shopify").data
    shop.clip()
    (tools / "broken").touch()
    shop.make()
    video = shop.store()["video"]
    assert video["state"] == "ready" and video["old"] and "没有做成" in video["error"]
    assert shop.get("file", store="shopify").data == old
    (tools / "broken").unlink()
    monkeypatch.setattr(engine, "broken", lambda *_a: "大小不对")
    shop.make()
    assert "没有通过最后检查：大小不对" in shop.store()["video"]["error"]


def test_an_ffmpeg_that_hangs_is_stopped(shop, at_once, monkeypatch, tools):
    """Only one video is made at a time: one that never ends would hold up all the others."""
    shop.photos()
    (tools / "ffmpeg").write_text("#!/bin/sh\nexec sleep 60\n", encoding="utf-8")
    monkeypatch.setattr(acq_videos, "_limit", lambda _rules: -59)
    started = datetime.utcnow()
    shop.make()
    assert datetime.utcnow() - started < timedelta(seconds=30)
    video = shop.store()["video"]
    assert video["state"] == "none" and video["error"]
    assert acq_videos._ONE.acquire(blocking=False)
    acq_videos._ONE.release()


def test_a_photo_deleted_meanwhile_does_not_stop_anything(shop):
    shop.photos()
    job = acq_videos.begin(_company(shop), "amazon", shop.code, "shopify")
    shop.client.delete(f"/api/acquisition/pictures/amazon/{shop.code}")
    acq_videos.make(**job)
    assert shop.store()["video"]["state"] == "none" and "还没有" in shop.store()["video"]["error"]


def test_deleting_forgets_the_files_also_while_a_video_is_made(shop, at_once):
    shop.photos()
    photos = files()
    shop.clip()
    shop.make()
    job = acq_videos.begin(_company(shop), "amazon", shop.code, "tiktok")
    page = shop.client.delete(shop.url()).get_json()
    assert page["clips"] == [] and page["photos"] == 3 and files() == photos
    acq_videos.make(**job)
    assert files() == photos and _content(shop) is None


def test_the_work_follows_the_product_to_its_real_id_and_goes_with_it(shop, at_once):
    nothing = files()
    shop.photos().clip()
    shop.make()
    moved = shop.client.post(f"/api/studio/products/amazon/{shop.code}",
                             json={"name": "Bottle", "product_id": "B0VIDEOS01"})
    assert moved.status_code == 200, moved.get_json()
    shop.code = "B0VIDEOS01"
    assert shop.store()["video"]["old"] is False
    assert "B0VIDEOS01-shopify.mp4" in shop.get("file", store="shopify").headers["Content-Disposition"]
    assert shop.client.delete(f"/api/studio/products/amazon/{shop.code}").status_code == 200
    assert files() == nothing and _content(shop) is None


def test_files_are_encrypted_when_the_install_has_keys(shop, at_once, monkeypatch):
    monkeypatch.setenv("FERNET_KEYS", Fernet.generate_key().decode())
    before = set(files())
    shop.photos().clip()
    shop.make()
    home = acq_pictures.folder(_company(shop))
    for name in set(files()) - before:
        with open(os.path.join(home, name), "rb") as f:
            assert f.read(6) == b"gAAAAA"
    assert shop.get("file", store="shopify").data.startswith(b"MADE")


def test_a_lost_file_is_said_and_not_hidden(shop, at_once):
    shop.photos()
    shop.make()
    os.remove(os.path.join(acq_pictures.folder(_company(shop)),
                           _content(shop)["videos"]["shopify"]["file"]))
    answer = shop.get("file", store="shopify")
    assert answer.status_code == 410 and "打不开" in answer.get_json()["error"]


def test_one_company_never_sees_another_ones_videos(shop, at_once):
    shop.photos()
    clip_id = shop.clip().get_json()["clips"][0]["id"]
    shop.make()
    mine, shop.client = shop.client, _signed_in("videos-other@example.com")
    assert [shop.get().status_code, shop.get("clip", clip_id=clip_id).status_code,
            shop.get("file", store="shopify").status_code, shop.make().status_code,
            shop.clip().status_code, shop.client.delete(shop.url()).status_code] == [404] * 6
    shop.client = mine
    assert shop.store()["video"]["state"] == "ready"


def test_everything_needs_a_signed_in_account():
    nobody = app.app.test_client()
    for method, path in (("get", ""), ("get", "/product"), ("get", "/clip"), ("get", "/file"),
                         ("post", "/amazon/x/clips"), ("post", "/amazon/x/make"),
                         ("delete", "/amazon/x"), ("delete", "/amazon/x/clips/y")):
        assert getattr(nobody, method)(f"/api/studio/videos{path}").status_code == 401


def test_unknown_things_are_not_found(shop):
    shop.photos()
    assert shop.make("ebay").status_code == 404
    assert shop.get("clip", clip_id="x").status_code == 404
    assert shop.client.delete(shop.url("/clips/x")).status_code == 404
    assert shop.client.get("/api/studio/videos?platform=ebay").status_code == 404


def test_no_model_is_ever_asked(shop, at_once, monkeypatch):
    def never(*_a, **_k):
        raise AssertionError("a model was asked")
    monkeypatch.setattr("agent_team.providers.ModelRouter.__init__", never)
    shop.photos().clip()
    assert shop.make().status_code == 200 and shop.store()["video"]["state"] == "ready"


# ---------------------------------------------------------------------------
# In the chat, and in the browser
# ---------------------------------------------------------------------------
def test_the_chat_knows_which_products_can_have_a_video(monkeypatch, tools, at_once):
    monkeypatch.setattr(app.limiter, "enabled", False)
    client = _signed_in("videos-chat@example.com")

    def report():
        page = client.post("/api/chat/ready", json={"topic": "videos"}).get_json()
        return page["turns"][-1]["answer"]["topics"][0]

    empty = report()
    assert not empty["found"] and empty["items"] == []
    Shop(client, "Mug")
    bottle = Shop(client, "Bottle")
    bottle.photos()
    first, second = report()["items"]
    assert (first["name"], first["verdict"]) == ("Bottle", "可以做视频")
    assert {f["label"]: f["value"] for f in first["figures"]}["Shopify"] == "可以做"
    assert (second["name"], second["verdict"]) == ("Mug", "还没有照片")
    assert first["work"] == {"kind": "videos", "label": "做商品视频", "platform": "amazon",
                             "product_id": bottle.code}
    bottle.make()
    assert [i["verdict"] for i in report()["items"]] == ["还没有照片", "有视频"]


def _source(*path):
    with open(os.path.join(ROOT, "frontend", "js", *path), encoding="utf-8") as fh:
        return fh.read()


def test_the_card_opens_on_its_page_and_in_the_chat():
    assert "videosCard(" in _source("views", "studio.js")
    assert "videos: async (w) => videosCard(" in _source("views", "chat.js")
    assert _signed_in("videos@example.com").get("/studio/videos").status_code == 200
    card = _source("views", "studio_videos.js")
    assert "HDR" in card                                 # said before the seller films, not after
    assert "el.isConnected" in card                      # it stops asking when nobody can see it
    assert "api.makeStudioVideo" in card.split('act === "make"')[1]      # only after a click


# ---------------------------------------------------------------------------
# With the real ffmpeg, where it is installed
# ---------------------------------------------------------------------------
def test_real_videos_come_out_right(monkeypatch, tmp_path, at_once):
    if REAL_TOOLS is None:
        return
    ffmpeg, ffprobe = REAL_TOOLS
    monkeypatch.setattr(app.limiter, "enabled", False)
    source = tmp_path / "flat.mov"
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                    "color=0x1E50AA:size=960x540:rate=30:duration=3", "-f", "lavfi", "-i",
                    "sine=duration=3", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-vf",
                    "scale=out_color_matrix=bt709", "-colorspace", "bt709", "-c:a", "aac",
                    "-metadata", "location=+51.5000-000.1200/", str(source)], check=True)
    raw = bytearray(source.read_bytes())
    at = raw.index(b"tkhd") + 44                                         # held upright, like a phone
    raw[at:at + 36] = struct.pack(">9i", 0, 1 << 16, 0, -1 << 16, 0, 0, 0, 0, 1 << 30)
    raw = bytes(raw)
    assert b"51.5000" in raw
    shop = Shop(_signed_in("videos-real@example.com")).photos()
    page = shop.clip("phone.mov", raw=raw).get_json()
    assert page["clips"][0]["size"] == [540, 960], page
    stored = acq_videos._read(_company(shop), _content(shop)["clips"][0]["file"])
    assert b"51.5000" not in stored and b"mp4a" not in stored
    video = next(s for s in shop.make().get_json()["stores"] if s["key"] == "shopify")["video"]
    assert (video["state"], video["error"]) == ("ready", ""), video
    out = tmp_path / "out.mp4"
    out.write_bytes(shop.get("file", store="shopify").data)
    found = acq_videos._probe(ffprobe, str(out))
    assert engine.broken(found, STORES["shopify"], video["seconds"], out.stat().st_size) == ""
    first = shop.store()["scenes"][0]["seconds"]
    still = subprocess.run([ffmpeg, "-v", "error", "-ss", str(first + 1), "-i", str(out),
                            "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                           capture_output=True, check=True).stdout
    frame = Image.frombytes("RGB", (1080, 1920), still)                  # the turned clip fills it
    for at in ((540, 960), (20, 20), (1060, 1900)):
        assert max(abs(a - b) for a, b in zip(frame.getpixel(at), BLUE)) <= 6
