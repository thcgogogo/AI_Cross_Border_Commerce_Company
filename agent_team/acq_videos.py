"""
acq_videos.py — 商品素材: 商品视频, one video per store from the finished pictures of 商品图片 and the
seller's own clips. No model and no network: ffmpeg runs on this computer.

One product has one `acq_drafts` row of kind `videos`: the clips with what the seller said about
them, and for each store the video that was made last. What a video shows is planned again on each
request (acq_videos_engine), so the page can say that a finished one is out of date. Clips and videos
are files beside the photos, encrypted when the install has keys.

A clip is stored without its sound and without what the phone wrote beside the picture, such as the
place. Making a video takes about as long as watching it: it runs in the background, one at a time
in each process, and a run that a restart cut off can simply be started again.
"""
import hashlib
import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta

from . import (acq_costs, acq_drafts, acq_listing, acq_pictures, config, crypto, file_lock,
               site_owner, studio, work_queue)
from . import acq_videos_engine as engine
from .acq_costs import PackError, ProductError
from .acq_pictures import OLD
from .db import session_scope
from .models import ACQ_VIDEOS

RULES = ("fps", "picture_seconds", "zoom", "max_clips", "max_clip_mb", "max_clip_seconds",
         "clip_seconds", "min_side", "max_side", "crf", "max_mbps", "size_room", "stuck_minutes")
NO_TOOL = "这台服务器还没有安装做视频的工具 ffmpeg，所以现在不能做视频。"
NO_TOOL_HERE = f"这个站点还没有装好做视频的工具，所以现在不能做视频，{site_owner.OWNERS_TURN}"
BAD_CLIP = "这段视频打不开。请上传手机直接拍的 MP4 或 MOV 视频。"
FAILED = "视频没有做成。请再试一次；如果还是不行，删掉刚加的那段手机视频再试。"
BUSY = "现在排队的视频太多，请过一会儿再试。"
# A box of the MP4/MOV family stands at the very start.
_MP4 = re.compile(rb"....(?:ftyp|moov|mdat|wide|free|skip)", re.S)
_BY_AI = re.compile(rb"trainedalgorithmicmedia|contains-synthetic-performer", re.I)
_ONE = threading.BoundedSemaphore(1)
log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def pack():
    data = acq_costs.need(acq_costs.load_yaml("product_videos"), "product_videos",
                          ("rules", "stores", "caption_words", "install"))
    acq_costs.need(data["rules"], "product_videos", RULES)
    return data


def validate_pack():
    """Called at boot."""
    data, sets = pack(), acq_pictures.pack()["stores"]
    low, high = data["rules"]["picture_seconds"]
    if not 0 < low <= high:
        raise PackError("product_videos.yaml: picture_seconds must be [shortest, longest]")
    for name, store in data["stores"].items():
        acq_costs.need(store, "product_videos", ("label", "source", "shape", "shortest", "target",
                                                 "longest", "max_mb", "notes"))
        if name not in sets:
            raise PackError(f"product_videos.yaml: {name} has no set of pictures")
        if not store["shortest"] <= store["target"] <= store["longest"]:
            raise PackError(f"product_videos.yaml: {name}: target must be between the limits")
        if any(n % 2 for n in store["shape"]):
            raise PackError(f"product_videos.yaml: {name}: shape must be even")
        if not isinstance(store.get("captions"), bool):
            raise PackError(f"product_videos.yaml: {name}: captions must be true or false")
    for words in data["caption_words"].values():
        if not all(isinstance(w, str) and w for w in words):
            raise PackError(f"product_videos.yaml: every word must be text: {words}")


# ---------------------------------------------------------------------------
# The stored row
# ---------------------------------------------------------------------------
def _empty():
    return {"clips": [], "videos": {}}


def _load(company_id, platform, product_id):
    return acq_pictures._load(company_id, platform, product_id, ACQ_VIDEOS, _empty)


def _change(company_id, platform, product_id, change):
    return acq_pictures._change(company_id, platform, product_id, change, ACQ_VIDEOS, _empty)


def _files(content):
    return [name for c in content["clips"] for name in (c["file"], c["poster"])] + [
        v.get("file") for v in content["videos"].values()]


def _clip(content, clip_id):
    clip = next((c for c in content["clips"] if c["id"] == clip_id), None)
    if clip is None:
        raise ProductError("这段视频已经不在了，请刷新页面。", 404)
    return clip


def _read(company_id, name):
    """The bytes of a stored clip or video. Its name comes from the row, never from a request."""
    try:
        return crypto.read_plaintext(os.path.join(acq_pictures.folder(company_id), name))
    except (OSError, ValueError) as e:
        log.warning("a product video cannot be read: %s", type(e).__name__)
        raise ProductError("这段视频打不开了：文件不在了，或者站点的加密设置变了。请删除后重新上传。",
                           410) from e


# ---------------------------------------------------------------------------
# ffmpeg
# ---------------------------------------------------------------------------
def _tools(company_id):
    found = config.video_tools()
    if found is None:
        raise ProductError(site_owner.said(company_id, owner=NO_TOOL, seller=NO_TOOL_HERE), 503)
    return found


def _run(program, args, seconds=90):
    """What a short call prints. Raises CalledProcessError or TimeoutExpired."""
    return subprocess.run([program, *args], stdin=subprocess.DEVNULL, capture_output=True,
                          timeout=seconds, check=True).stdout


@contextmanager
def _at_most(process, seconds):
    """Stop a program that hangs. Videos are made one at a time, so it would hold up all others."""
    timer = threading.Timer(seconds, process.kill)
    timer.daemon = True
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
        process.kill()
        process.wait()


def _limit(rules):
    """The most seconds one video may take: less than after which it may be started again."""
    return rules["stuck_minutes"] * 60 * .8


def _probe(program, path):
    return json.loads(_run(program, engine.probe_args(path)))


# ---------------------------------------------------------------------------
# What the seller does
# ---------------------------------------------------------------------------
def add_clip(company_id, platform, product_id, raw, filename):
    """Look at one clip and store its picture, without sound and metadata."""
    acq_pictures._product(company_id, platform, product_id)
    ffmpeg, ffprobe = _tools(company_id)
    rules, digest = pack()["rules"], hashlib.sha256(raw).hexdigest()

    def room(content):
        if any(c["digest"] == digest for c in content["clips"]):
            raise ProductError("这段视频已经上传过了。", 409)
        if len(content["clips"]) >= rules["max_clips"]:
            raise ProductError(f"每个商品最多 {rules['max_clips']} 段视频。请先删掉不用的。")

    room(_load(company_id, platform, product_id))
    if not _MP4.match(raw[:8]):
        raise ProductError(BAD_CLIP)
    if _BY_AI.search(raw):
        raise ProductError("这个文件带有「AI 生成或修改」的标记。请上传真实拍摄的视频。")
    with tempfile.TemporaryDirectory(prefix="clip-") as home:
        source, kept, poster = (os.path.join(home, n) for n in ("in", "kept", "poster"))
        with open(source, "wb") as f:
            f.write(raw)
        try:
            facts, why = engine.clip_facts(_probe(ffprobe, source), rules)
            if why:
                raise ProductError(why)
            _run(ffmpeg, engine.keep_args(source, kept))
            _run(ffmpeg, engine.poster_args(kept, poster, facts["seconds"] / 3))
            with open(kept, "rb") as a, open(poster, "rb") as b:
                parts = a.read(), b.read()
        except ProductError:                        # a ValueError with a reason of its own
            raise
        except (subprocess.SubprocessError, OSError, ValueError) as e:
            log.info("a clip cannot be read: %s", type(e).__name__)
            raise ProductError(BAD_CLIP) from e
    name = " ".join(os.path.basename((filename or "").replace("\\", "/")).split())[-80:]
    clip = {"id": uuid.uuid4().hex[:12], "name": name, "digest": digest, **facts, "start": 0,
            "length": min(rules["clip_seconds"], facts["seconds"]), "caption": "",
            "file": None, "poster": None}
    try:
        clip["file"] = acq_pictures._put(company_id, parts[0])
        clip["poster"] = acq_pictures._put(company_id, parts[1])

        def add(content):
            room(content)
            content["clips"].append(clip)
        _change(company_id, platform, product_id, add)
    except BaseException:
        acq_pictures._remove(company_id, [clip["file"], clip["poster"]])
        raise
    return clip["id"]


def delete_clip(company_id, platform, product_id, clip_id):
    def change(content):
        clip = _clip(content, clip_id)
        content["clips"].remove(clip)
        return [clip["file"], clip["poster"]]

    acq_pictures._remove(company_id, _change(company_id, platform, product_id, change))


def _number(value, label, name, problems):
    text = str(value if value is not None else "").strip().replace("，", ".")
    if re.fullmatch(r"\d{1,3}(\.\d)?", text):
        return float(text)
    problems.append(f"「{name}」的{label}要填秒数，最多一位小数，例如 2.5。")
    return None


def save_clips(company_id, platform, product_id, form):
    """{clips: [{id, start, length, caption}]}: every clip once, in the order they are shown."""
    acq_pictures._product(company_id, platform, product_id)
    rows = form.get("clips")
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ProductError("视频的格式不对。")

    def change(content):
        by_id, problems = {c["id"]: c for c in content["clips"]}, []
        if sorted(str(r.get("id")) for r in rows) != sorted(by_id):
            raise ProductError(OLD, 409)
        for row in rows:
            clip = by_id[row["id"]]
            start = _number(row.get("start"), "开始时间", clip["name"], problems)
            length = _number(row.get("length"), "使用时长", clip["name"], problems)
            line = acq_drafts.line(row.get("caption"), "字幕", 200, problems)
            if start is None or length is None:
                continue
            if length < 1:
                problems.append(f"「{clip['name']}」至少要用 1 秒。")
            elif round(start + length, 1) > clip["seconds"]:
                problems.append(f"「{clip['name']}」只有 {engine.say_seconds(clip['seconds'])} 秒，"
                                f"从第 {engine.say_seconds(start)} 秒开始用不了 "
                                f"{engine.say_seconds(length)} 秒。")
            clip.update(start=start, length=length, caption=line)
        if problems:
            raise ProductError(list(dict.fromkeys(problems)))
        content["clips"] = [by_id[r["id"]] for r in rows]

    _change(company_id, platform, product_id, change)


def delete(company_id, platform, product_id):
    """Forget the clips and the videos. The photos stay."""
    acq_pictures._product(company_id, platform, product_id)
    with session_scope() as session:
        rows = acq_pictures._rows(session, company_id, platform, product_id, ACQ_VIDEOS).all()
        files = []
        for row in rows:
            try:
                files += _files(acq_pictures._content(row))
            except ProductError:                    # cannot be decrypted any more
                pass
            session.delete(row)
    acq_pictures._remove(company_id, files)
    return len(rows)


# ---------------------------------------------------------------------------
# What each store's video would show now
# ---------------------------------------------------------------------------
def _boards(company_id, platform, product_id, content):
    """({store: {**storyboard, pictures, stamp}}, the clips with what is wrong with each, how many
    photos there are)."""
    data, sets = pack(), acq_pictures.pack()
    rules, words = data["rules"], acq_listing.pack()
    photos = acq_pictures._load(company_id, platform, product_id)
    facts, others, _known = acq_pictures.facts_of(company_id, platform, product_id, photos)
    lines, _known = acq_pictures._judged(company_id, platform, product_id, photos, sets)
    clips = [{**c, "problems": engine.caption_problems(c["caption"], facts, others, data, sets,
                                                       words) if c["caption"] else []}
             for c in content["clips"]]
    by_id, boards = {p["id"]: p for p in photos["photos"]}, {}
    for key, store in data["stores"].items():
        planned = acq_pictures.engine.plan(key, photos["photos"], photos["details"], lines, sets,
                                           acq_pictures._asin(platform, product_id))
        shown = planned["pictures"]
        board = engine.storyboard(store, shown, clips, rules)
        stamps = [acq_pictures._stamp(p, by_id[p["photo"]], photos["details"]) for p in shown]
        seen = [store["shape"], rules["fps"], rules["zoom"], [
            [s["kind"], s["frames"], stamps[s["at"]] if s["kind"] == engine.PICTURE else
             [s["id"], s["start"], s["caption"]]] for s in board["scenes"]]]
        boards[key] = {**board, "photos": photos, "pictures": shown, "stamps": stamps,
                       "unused": len(planned["left_out"]),
                       "stamp": hashlib.sha256(json.dumps(seen).encode()).hexdigest()[:12]}
    return boards, clips, len(photos["photos"])


# ---------------------------------------------------------------------------
# Making a video
# ---------------------------------------------------------------------------
def _making(video, minutes):
    """Whether a run is on its way, and not cut off by a restart."""
    return bool(video.get("job")) and datetime.fromisoformat(
        video["since"]) > datetime.utcnow() - timedelta(minutes=minutes)


def begin(company_id, platform, product_id, store):
    """Claim one store's video for one run. Returns what `make` needs."""
    acq_pictures._product(company_id, platform, product_id)
    _tools(company_id)
    data = pack()
    if store not in data["stores"]:
        raise ProductError("没有这个店铺平台。", 404)
    boards, _clips, _photos = _boards(company_id, platform, product_id,
                                      _load(company_id, platform, product_id))
    if boards[store]["why"]:
        raise ProductError(boards[store]["why"])
    token, minutes = uuid.uuid4().hex, data["rules"]["stuck_minutes"]

    def claim(content):
        if any(_making(v, minutes) for v in content["videos"].values()):
            raise ProductError("这个商品已经有一个视频在做了，请等它做完。", 409)
        content["videos"][store] = {**content["videos"].get(store, {}), "job": token, "error": "",
                                    "since": datetime.utcnow().isoformat()}

    _change(company_id, platform, product_id, claim)
    return {"company_id": company_id, "platform": platform, "product_id": product_id,
            "store": store, "token": token}


def _still_there(company_id, platform, product_id, store, token, waits=""):
    """The run gives a sign of life, and says what it waits for. Raises when nobody wants its video
    any more."""
    with session_scope() as session:
        here = acq_pictures._rows(session, company_id, platform, product_id, ACQ_VIDEOS).count()

    def say(content):
        video = content["videos"].get(store) or {}
        if video.get("job") != token:
            return False
        video.update(since=datetime.utcnow().isoformat(), waits=waits)
        return True
    if not here or not _change(company_id, platform, product_id, say):
        raise ProductError(FAILED)


@contextmanager
def _turn(company_id, platform, product_id, store, token):
    """The body runs when this video may be made: one at a time on the whole server, because ffmpeg
    takes both processors and much memory. Where an account may do only so much at a time, its
    place and the server's are taken together, or neither: a video that waits for the one of
    somebody else keeps none of the seller's own places (work_queue.py)."""
    wait = pack()["rules"]["stuck_minutes"] * 60
    if not work_queue.counts(company_id):
        with _ONE, file_lock.alone("videos", wait, ProductError(BUSY)):
            yield
        return
    said, got = [""], []

    def tell(text=None):
        said[0] = said[0] if text is None else text
        _still_there(company_id, platform, product_id, store, token, said[0])

    def server():
        held = file_lock.take(file_lock.path("videos"))
        got.extend([held] if held else [])
        return held
    with work_queue.turn(company_id, "video", job=token, waits=tell, alive=tell, also=server) as waited:
        if waited:
            tell("")
        with nullcontext() if got else file_lock.alone("videos", wait, ProductError(BUSY)):
            yield


def _clip_frames(ffmpeg, path, clip, scene, shape, rules):
    """The frames of a clip, as many as the scene needs. When the file ends a little early, its
    last frame stays."""
    size = shape[0] * shape[1] * 3
    args = engine.clip_args(path, scene, shape, rules["fps"], clip["plain_colours"])
    band = engine.caption(scene["caption"], shape) if scene["caption"] else None
    with subprocess.Popen([ffmpeg, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as p, _at_most(p, _limit(rules)):
        last = None
        for _i in range(scene["frames"]):
            raw = p.stdout.read(size)
            if len(raw) == size:
                last = engine.written(raw, shape, band) if band else raw
            if last is None:
                raise ProductError(f"「{clip['name']}」读不出来，请删掉它再试。")
            yield last


def _film(company_id, board, clips, store, data, ffmpeg, home):
    """The raw frames of the whole video."""
    rules, sets, by_id = data["rules"], acq_pictures.pack(), {c["id"]: c for c in clips}
    for scene in board["scenes"]:
        if scene["kind"] == engine.PICTURE:
            picture = acq_pictures.draw(company_id, board["photos"], board["pictures"][scene["at"]],
                                        sets)
            canvas = engine.stage(picture, store["shape"], rules["zoom"])
            for frame in engine.frames(canvas, store["shape"], scene["frames"], rules["zoom"],
                                       scene["closer"]):
                yield frame.tobytes()
            continue
        clip, path = by_id[scene["id"]], os.path.join(home, scene["id"])
        with open(path, "wb") as f:
            f.write(_read(company_id, clip["file"]))
        yield from _clip_frames(ffmpeg, path, clip, scene, store["shape"], rules)


def _render(company_id, platform, product_id, store_key):
    """(the finished file, {seconds, stamp})."""
    ffmpeg, ffprobe = _tools(company_id)
    data = pack()
    store, rules = data["stores"][store_key], data["rules"]
    boards, clips, _photos = _boards(company_id, platform, product_id,
                                     _load(company_id, platform, product_id))
    board = boards[store_key]
    if board["why"]:                                # changed since the click
        raise ProductError(board["why"])
    late = time.monotonic() + _limit(rules)
    with tempfile.TemporaryDirectory(prefix="video-") as home:
        out = os.path.join(home, "out.mp4")
        with open(os.path.join(home, "log"), "w+b") as said:
            p = subprocess.Popen([ffmpeg, *engine.encode_args(out, store, rules, board["seconds"])],
                                 stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=said)
            with _at_most(p, _limit(rules) + 60):
                try:
                    for frame in _film(company_id, board, clips, store, data, ffmpeg, home):
                        if time.monotonic() > late:
                            raise ProductError("做这个视频花的时间太长，已经停下。请少用几段手机视频再试。")
                        p.stdin.write(frame)
                    p.stdin.close()
                except BrokenPipeError:             # it stopped early and has said why
                    pass
                p.wait()
            if p.returncode:
                said.seek(0)
                log.error("ffmpeg could not finish a video: %s",
                          said.read(300).decode("utf-8", "replace").replace("\n", " "))
                raise ProductError(FAILED)
        why = engine.broken(_probe(ffprobe, out), store, board["seconds"], os.path.getsize(out))
        if why:
            raise ProductError(f"做好的视频没有通过最后检查：{why}。")
        with open(out, "rb") as f:
            return f.read(), {"seconds": board["seconds"], "stamp": board["stamp"]}


def make(company_id, platform, product_id, store, token):
    """Make the video that `begin` claimed. Never raises."""
    name, done, error = None, {}, ""
    try:
        with _turn(company_id, platform, product_id, store, token):
            raw, done = _render(company_id, platform, product_id, store)
        name = acq_pictures._put(company_id, raw)
        done = {**done, "file": name, "bytes": len(raw), "made": datetime.utcnow().isoformat()}
    except ProductError as e:
        error = str(e)
    except Exception:                               # noqa: BLE001 — the page has to hear of it
        log.exception("a product video failed")
        error = FAILED

    def finish(content):
        """The file that is not needed any more: the old video, or the new one when the run was
        given up on meanwhile."""
        video = content["videos"].get(store) or {}
        if video.get("job") != token:
            return name
        old = video.get("file") if name else None
        content["videos"][store] = {**video, **done, "job": "", "error": error}
        return old

    try:
        with session_scope() as session:            # deleted meanwhile: nothing to write to
            here = acq_pictures._rows(session, company_id, platform, product_id,
                                      ACQ_VIDEOS).count()
        gone = _change(company_id, platform, product_id, finish) if here else name
    except Exception:                               # noqa: BLE001
        log.exception("a finished product video could not be stored")
        gone = name
    acq_pictures._remove(company_id, [gone])


# ---------------------------------------------------------------------------
# For the page
# ---------------------------------------------------------------------------
def overview(company_id, platform):
    """Every product of a platform, with its photos, clips and finished videos."""
    out = acq_pictures.overview(company_id, platform)
    with session_scope() as session:
        rows = {}
        for row in acq_pictures._rows(session, company_id, platform, None, ACQ_VIDEOS):
            try:
                rows.setdefault(row.product_id, acq_pictures._content(row))
            except ProductError:
                pass
    for p in out["products"]:
        content = rows.get(p["product_id"]) or _empty()
        p.update(clips=len(content["clips"]),
                 videos=sum(bool(v.get("file")) for v in content["videos"].values()))
    return out


def _state(video, stamp, minutes):
    """What the page says about a store's video: {state, error, old, seconds, mb, made, key}."""
    going = _making(video, minutes)
    error = video.get("error", "") if not video.get("job") else "" if going else acq_drafts.INTERRUPTED
    out = {"state": "making" if going else "ready" if video.get("file") else "none", "error": error}
    if going and video.get("waits"):
        out["waits"] = video["waits"]
    if video.get("file"):
        out.update(old=video["stamp"] != stamp, seconds=video["seconds"], made=video["made"],
                   mb=round(video["bytes"] / 1_000_000, 1), key=video["file"][:12])
    return out


def payload(company_id, platform, product_id):
    """Everything the page shows about one product's videos."""
    data, product = pack(), acq_pictures._product(company_id, platform, product_id)
    content = _load(company_id, platform, product_id)
    boards, clips, photos = _boards(company_id, platform, product_id, content)
    rules, stores = data["rules"], []
    for key, store in data["stores"].items():
        board = boards[key]
        scenes = [{"kind": s["kind"], "seconds": s["seconds"], **(
            {"at": s["at"], "key": board["stamps"][s["at"]], "name": board["pictures"][s["at"]]["name"]}
            if s["kind"] == engine.PICTURE else {"id": s["id"], "caption": s["caption"]})}
            for s in board["scenes"]]
        stores.append({"key": key, "label": store["label"], "source": store["source"],
                       "notes": store["notes"], "shape": store["shape"],
                       "captions": store["captions"], "seconds": board["seconds"],
                       "scenes": scenes, "left_out": board["left_out"], "why": board["why"],
                       "unused": board["unused"],
                       "video": _state(content["videos"].get(key, {}), board["stamp"],
                                       rules["stuck_minutes"])})
    return {"product": product, "photos": photos, "stores": stores,
            "tool": config.video_tools() is not None,
            "install": data["install"] if site_owner.runs_it(company_id) else [],
            "clips": [{k: c[k] for k in ("id", "name", "seconds", "size", "start", "length",
                                         "caption", "problems")} for c in clips],
            "limits": {k: rules[k] for k in ("max_clips", "max_clip_mb", "max_clip_seconds")}}


def poster(company_id, platform, product_id, clip_id):
    """(bytes, type) of the small picture of a clip."""
    return _read(company_id, _clip(_load(company_id, platform, product_id), clip_id)["poster"]), \
        "image/jpeg"


def video(company_id, platform, product_id, store):
    """(bytes, file name) of the finished video of a store."""
    acq_pictures._product(company_id, platform, product_id)
    found = _load(company_id, platform, product_id)["videos"].get(store) or {}
    if not found.get("file"):
        raise ProductError("这个视频还没有做。", 404)
    code = "video" if studio.no_id(product_id) else re.sub(r"[^\w-]", "_", product_id)
    return _read(company_id, found["file"]), f"{code}-{store}.mp4"
