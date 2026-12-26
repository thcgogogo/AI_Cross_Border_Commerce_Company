"""
acq_videos_engine.py — 商品素材: 商品视频, one video per store from the finished pictures and the
seller's own clips. Pure: no database, no files, no model, and nothing is run here.

    storyboard   which pictures and clips a store's video shows, for how long, and why one is left
                 out or why there is no video yet
    frames       a picture as a slow zoom, frame by frame
    encode_args, clip_args, ...   what ffmpeg is asked to do
    broken       the last look at a finished file

The product is never redrawn: a picture is moved closer or away, never enlarged beyond its own
pixels. A caption is set by the app and goes through the fact check of 商品图片. Limits and store
rules are in acquisition_packs/product_videos.yaml.
"""
import math
import re
from decimal import Decimal

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from . import acq_listing_engine as texts
from . import acq_pictures_engine as pictures

PICTURE, CLIP = "picture", "clip"
WHITE = (255, 255, 255)
# Many iPhones record in HDR unless it is switched off:
# https://support.apple.com/guide/iphone/adjust-hdr-camera-settings-iph2cafe2ebc/ios
HDR = ("arib-std-b67", "smpte2084")
_ADDRESS = re.compile(r"\b[\w-]+\.(?:com|net|org|shop|store|io|co|us|cn)\b", re.I)


# ---------------------------------------------------------------------------
# What a video shows
# ---------------------------------------------------------------------------
def say_seconds(value):
    """"6.5", "62": seconds as the page writes them."""
    return f"{Decimal(str(round(value, 1))).normalize():f}"


def caption_problems(text, facts, others, video_pack, picture_pack, words_pack):
    """Why a line may not stand in a video."""
    out = pictures.text_problems(text, facts, others, picture_pack, words_pack)
    low = texts.plain(text)
    for reason, phrases in video_pack["caption_words"].items():
        said = next((p for p in phrases if texts._has(texts.plain(p), low)), None)
        if said:
            out.append(f"{reason}：「{said}」")
    if _ADDRESS.search(text):
        out.append(f"不能写网址或联系方式：「{_ADDRESS.search(text).group()}」")
    return [p.replace("图片里的文字", "字幕") for p in dict.fromkeys(out)]


def storyboard(store, shown, clips, rules):
    """{scenes, seconds, left_out: [{what, why}], why} for one store. `shown` are the pictures of
    the store's set in their order; `clips` are {id, name, start, length, caption, problems}. The
    first picture opens the video, the clips follow, then the other pictures. `why` says what is
    missing when there can be no video yet."""
    low, high = rules["picture_seconds"]
    longest, fps = store["longest"], rules["fps"]
    scenes, left_out, spent = [], [], 0
    full = f"放不下了，{store['label']} 的视频最长做 {longest} 秒"
    for clip in clips:
        why = "；".join(clip["problems"]) if store["captions"] else ""
        if not why and spent + clip["length"] > longest - (low if shown else 0):
            why = full
        if why:
            left_out.append({"what": f"视频「{clip['name']}」", "why": why})
            continue
        spent += clip["length"]
        scenes.append({"kind": CLIP, "id": clip["id"], "start": clip["start"],
                       "seconds": clip["length"], "frames": round(clip["length"] * fps),
                       "caption": clip["caption"] if store["captions"] else ""})
    fits = min(len(shown), int((longest - spent) // low))
    left_out += [{"what": f"图片 {p['name']}", "why": full} for p in shown[fits:]]
    if fits:
        count = math.ceil(min(high, max(low, (store["target"] - spent) / fits)) * fps)
        stills = [{"kind": PICTURE, "at": at, "frames": count, "seconds": round(count / fps, 1),
                   "closer": at % 2 == 0} for at in range(fits)]
        scenes = [stills[0], *scenes, *stills[1:]]
    seconds = sum(s["frames"] for s in scenes) / fps
    why = ""
    if not scenes:
        why = "还没有可以用的照片或视频。"
    elif seconds < store["shortest"]:
        gap = store["shortest"] - seconds
        why = (f"现在的素材只够 {say_seconds(math.floor(seconds * 10) / 10)} 秒，{store['label']} 的视频至少要 "
               f"{store['shortest']} 秒。再加 {math.ceil(gap / high)} 张图片，或者多用 {math.ceil(gap)} 秒手机视频。")
    return {"scenes": scenes, "seconds": round(seconds, 1), "left_out": left_out, "why": why}


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------
def _on_white(picture):
    edge = np.asarray(picture)[pictures._frame((picture.height, picture.width), 3)]
    return bool((edge.min(axis=1) >= 245).mean() >= .98)


def _backdrop(picture, size):
    """The same photo, filling the frame and out of focus, behind a photo of another shape."""
    small = (max(1, size[0] // 16), max(1, size[1] // 16))
    scale = max(small[0] / picture.width, small[1] / picture.height)
    whole = picture.resize((math.ceil(picture.width * scale), math.ceil(picture.height * scale)),
                           Image.LANCZOS)
    x, y = (whole.width - small[0]) // 2, (whole.height - small[1]) // 2
    soft = whole.crop((x, y, x + small[0], y + small[1])).filter(ImageFilter.GaussianBlur(4))
    return Image.blend(soft.resize(size, Image.BICUBIC), Image.new("RGB", size, WHITE), .25)


def stage(picture, shape, zoom):
    """The picture in the middle of a canvas that is larger than the frame by `zoom`: the whole
    picture is inside the frame at its closest. A small picture stays small."""
    size = tuple(math.ceil(n * (1 + zoom)) for n in shape)
    scale = min(1, shape[0] / picture.width, shape[1] / picture.height)
    if scale < 1:
        picture = picture.resize(tuple(max(1, round(n * scale)) for n in picture.size),
                                 Image.LANCZOS)
    canvas = Image.new("RGB", size, WHITE) if _on_white(picture) else _backdrop(picture, size)
    canvas.paste(picture, ((size[0] - picture.width) // 2, (size[1] - picture.height) // 2))
    return canvas


def frames(canvas, shape, count, zoom, closer):
    """`count` frames of a slow, even zoom. The part that is shown moves by fractions of a pixel,
    so nothing jumps."""
    for i in range(count):
        done = i / max(1, count - 1)
        extra = zoom * ((1 - done) if closer else done)
        w, h = shape[0] * (1 + extra), shape[1] * (1 + extra)
        x, y = max(0, (canvas.width - w) / 2), max(0, (canvas.height - h) / 2)
        yield canvas.resize(tuple(shape), Image.BICUBIC,
                            box=(x, y, min(canvas.width, x + w), min(canvas.height, y + h)))


def caption(text, shape):
    """(the line on a light band, where its corner goes). Below the middle, inside the edge that
    phones cover with buttons."""
    side = min(shape)
    part, lines = pictures._fit(text)
    size = side * part * .8
    font, step, pad = pictures._font(size), size * 1.25, size * .55
    wide = max(font.getlength(line) for line in lines)
    band = Image.new("RGBA", (round(wide + 3 * pad), round(step * len(lines) + pad)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(band)
    draw.rounded_rectangle((0, 0, band.width - 1, band.height - 1), round(size * .3),
                           fill=(*WHITE, 225))
    for i, line in enumerate(lines):
        draw.text((band.width / 2, pad / 2 + step * i), line, font=font, fill=(*pictures.INK, 255),
                  anchor="ma")
    return band, ((shape[0] - band.width) // 2, round(shape[1] * .88) - band.height)


def written(raw, shape, band):
    """A raw frame with a caption on it."""
    frame = Image.frombytes("RGB", tuple(shape), raw)
    frame.paste(band[0], band[1], band[0])
    return frame.tobytes()


# ---------------------------------------------------------------------------
# What ffmpeg is asked
# ---------------------------------------------------------------------------
# A clip is opened as MP4/MOV and nothing else, from this computer only: other formats can name
# further files or addresses, which ffmpeg would then open.
_IN = ["-protocol_whitelist", "file,pipe", "-f", "mov"]


def probe_args(path):
    return ["-v", "error", *_IN, "-show_entries",
            "stream=codec_type,codec_name,width,height,pix_fmt,color_transfer,color_space,duration"
            ":stream_side_data=rotation:stream_tags:format=duration,size:format_tags",
            "-of", "json", path]


def keep_args(path, out):
    """The picture of a clip as it is, without sound and without what the phone wrote beside it,
    such as the place."""
    return ["-v", "error", "-nostdin", "-y", *_IN, "-i", path, "-map", "0:v:0", "-c", "copy",
            "-map_metadata", "-1", "-map_metadata:s:v", "-1", "-map_chapters", "-1",
            "-f", "mov", out]


def poster_args(path, out, at):
    return ["-v", "error", "-nostdin", "-y", "-ss", f"{at:.2f}", *_IN, "-i", path,
            "-frames:v", "1", "-vf", "scale='min(640,iw)':-2", "-f", "image2", "-c:v", "mjpeg",
            "-q:v", "3", out]


def clip_args(path, scene, shape, fps, plain_colours):
    """A clip as raw frames in the shape of the video; where it does not fill it, the same clip out
    of focus stands behind. `plain_colours`: the file does not say how its colours are coded."""
    w, h = shape
    coded = ":in_color_matrix=bt709" if plain_colours else ""
    back = (f"scale={w // 16 * 2}:{h // 16 * 2}:force_original_aspect_ratio=increase{coded},"
            f"crop={w // 16 * 2}:{h // 16 * 2},boxblur=6:2,scale={w}:{h},setsar=1,format=rgb24")
    front = (f"scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos{coded},"
             f"setsar=1,format=rgb24")
    return ["-v", "error", "-nostdin", "-ss", f"{scene['start']:.2f}", *_IN, "-i", path,
            "-filter_complex", f"[0:v:0]fps={fps},split[a][b];[a]{back}[back];[b]{front}[front];"
                               f"[back][front]overlay=(W-w)/2:(H-h)/2:format=gbrp,format=rgb24[out]",
            "-map", "[out]", "-frames:v", str(scene["frames"]), "-f", "rawvideo", "-"]


def encode_args(out, store, rules, seconds):
    """Raw frames on the way in, an H.264 MP4 that every store and browser opens on the way out.
    The bit rate is held below what the store's size limit allows."""
    w, h = store["shape"]
    most = min(rules["max_mbps"] * 1000,
               store["max_mb"] * 8000 * rules["size_room"] / (seconds + 2))
    return ["-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
            "-r", str(rules["fps"]), "-i", "-", "-an",
            "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
            "-c:v", "libx264", "-preset", "medium", "-crf", str(rules["crf"]),
            "-maxrate", f"{int(most)}k", "-bufsize", f"{int(most)}k",
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
            "-color_range", "tv", "-movflags", "+faststart", "-f", "mp4", out]


# ---------------------------------------------------------------------------
# Looking at files
# ---------------------------------------------------------------------------
def clip_facts(found, rules):
    """({seconds, size, plain_colours}, "") from what ffprobe says about an upload, or
    (None, why it cannot be used)."""
    streams = [s for s in found.get("streams", []) if s.get("codec_type") == "video"]
    if not streams:
        return None, "这个文件里没有画面。"
    s = streams[0]
    try:
        size = [int(s["width"]), int(s["height"])]
        seconds = float(s.get("duration") or found["format"]["duration"])
    except (KeyError, TypeError, ValueError):
        return None, "读不出这段视频有多长。请重新导出成 MP4 再上传。"
    if any(abs(int(d.get("rotation", 0))) % 180 == 90 for d in s.get("side_data_list", [])):
        size.reverse()
    if not math.isfinite(seconds) or seconds < 1:
        return None, "这段视频不到 1 秒。"
    if seconds > rules["max_clip_seconds"]:
        return None, f"这段视频有 {say_seconds(seconds)} 秒，最长 {rules['max_clip_seconds']} 秒。请先在手机里剪短。"
    if min(size) < rules["min_side"] or max(size) > rules["max_side"]:
        return None, (f"这段视频的画面是 {size[0]} × {size[1]}，短边至少要 {rules['min_side']}，"
                      f"长边最多 {rules['max_side']}。")
    if s.get("color_transfer") in HDR:
        return None, ("这是 HDR 视频，直接转换颜色会不准。iPhone 请在「设置 → 相机 → 录制视频」里关掉"
                      "「HDR 视频」再拍，或者先导出成普通（SDR）视频。")
    return {"seconds": math.floor(seconds * 10) / 10, "size": size,
            "plain_colours": s.get("color_space") in (None, "", "unknown")}, ""


def broken(found, store, seconds, size_bytes):
    """Why a finished file may not be handed over, or "". The last look, at the file itself."""
    streams = found.get("streams", [])
    if [s.get("codec_type") for s in streams] != ["video"]:
        return "里面的内容不对"
    s = streams[0]
    if (s.get("codec_name"), s.get("pix_fmt")) != ("h264", "yuv420p"):
        return "格式不对"
    if [s.get("width"), s.get("height")] != store["shape"]:
        return "大小不对"
    length = float(found.get("format", {}).get("duration") or 0)
    if abs(length - seconds) > .5 or length < store["shortest"]:
        return f"长度不对，只有 {say_seconds(length)} 秒"
    if size_bytes > store["max_mb"] * 1_000_000:
        return f"文件超过 {store['max_mb']} MB"
    return ""
