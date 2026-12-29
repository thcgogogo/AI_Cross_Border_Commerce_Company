"""
test_plain_words.py — what a seller reads names no setting, no command and nothing to restart.

A seller cannot open `.env` or run a program on the server, so a sentence that says so is of no use
to them. The app's Chinese texts are read here from the source: every string of the Python files,
the content packs, the pages and the help pages for sellers. OWNERS lists the few that only the
owner of the site sees, each with the reason.
"""
import ast
import glob
import os
import re

import pytest

from agent_team import helpdocs
from agent_team.site_owner import SERVER_WORDS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CJK = re.compile(r"[\u4e00-\u9fff]")

# (file, a piece of the text, why no seller reads it)
OWNERS = [
    ("app.py", "站点所有者在 TANGENT_WORKSPACE_ROOTS 中允许的文件夹。", "_fixed_path_error asks _runs_site"),
    ("app.py", "市场情报未开启：在服务器的 .env 中设置 MI_ENABLED=1", "mi_disabled asks _runs_site"),
    ("app.py", "请检查磁盘空间和 PICKUP_DIR 的写入权限。", "today_pickup asks _runs_site"),
    ("app.py", "所选模型还没有配置 API 密钥。请在服务器的 .env 中设置", "Fusion belongs to the owner on a server"),
    ("app.py", "In-process scheduler disabled", "printed on the server"),
    ("agent_team/acq_drafts.py", "或者在服务器的 .env 中设置", "need_model asks site_owner.said"),
    ("agent_team/acq_pictures.py", "服务器的加密密钥（FERNET_KEYS）换过。请放回原来的密钥。", "asks site_owner.said"),
    ("agent_team/acq_videos.py", "这台服务器还没有安装做视频的工具 ffmpeg，", "_tools asks site_owner.said"),
    ("agent_team/acquisition_packs/product_videos.yaml", "brew install ffmpeg", "sent to the owner only"),
    ("agent_team/acquisition_packs/product_videos.yaml", "docker compose build", "sent to the owner only"),
    ("agent_team/acquisition_packs/product_videos.yaml", "apt-get install ffmpeg", "sent to the owner only"),
    ("agent_team/account_mail.py", "SMTPRecipientsRefused|缺少收件人邮箱", "a pattern, not a text"),
    ("agent_team/config.py", "You are an executive Report Writer", "for a model"),
    ("agent_team/site_owner.py", "memory_store|scripts/", "SERVER_WORDS itself"),
    ("agent_team/delivery.py", "SMTP 未配置", "for_seller takes its place"),
    ("agent_team/delivery.py", "SMTP 发送失败：", "for_seller takes its place"),
    ("agent_team/model_keys.py", "写不进密钥文件夹（memory_store/model_keys）", "asks who runs the site"),
    ("frontend/js/views/auth.js", "scripts/reset_password.py", "folded under 我就是站点所有者"),
    ("frontend/js/views/market_intel.js", "`在服务器的 .env 中设置 <code>MI_ENABLED=1</code>", "seller"),
    ("frontend/js/views/market_intel.js", "<code>MI_SEARCH_API_KEY</code>（博查搜索）", "seller"),
    ("frontend/js/views/settings.js", '${ownerOr("这个站点还没有配置发信服务', "ownerOr"),
    ("frontend/js/views/studio_videos.js", "这台服务器还没有安装做视频的工具 ffmpeg。",
     "only when the server sent how to install it"),
    ("frontend/js/views/model_keys.js", ': "服务器 .env 里的密钥"', "data.seller"),
    ("frontend/js/views/fusion.js", "fusion-gate-sub", "Fusion belongs to the owner on a server"),
    ("frontend/js/views/fusion.js", "<code>ANTHROPIC_API_KEY</code>", "the same sentence"),
]


def _python(path):
    tree = ast.parse(open(path, encoding="utf-8").read())
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and n.body and isinstance(n.body[0], ast.Expr)}
    for n in ast.walk(tree):
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
            yield n.lineno, n.value


def _lines(path, comment, names=()):
    """The lines of a file without its comments, and without the names of its own constants."""
    for number, line in enumerate(open(path, encoding="utf-8").read().split("\n"), 1):
        line = re.sub(rf"(^|\s){re.escape(comment)}.*$", "", line)
        yield number, re.sub(r"\b[A-Z][A-Z0-9_]+\b",
                             lambda m: "" if m.group() in names else m.group(), line)


def _texts():
    for path in ["app.py", *glob.glob("agent_team/*.py", root_dir=ROOT)]:
        yield from ((path, n, t) for n, t in _python(os.path.join(ROOT, path)))
    for path in glob.glob("agent_team/acquisition_packs/*.yaml", root_dir=ROOT):
        yield from ((path, n, t) for n, t in _lines(os.path.join(ROOT, path), "#"))
    scripts = glob.glob("frontend/js/**/*.js", root_dir=ROOT, recursive=True)
    names = {name for path in scripts for name in re.findall(
        r"\bconst ([A-Z][A-Z0-9_]+)\b", open(os.path.join(ROOT, path), encoding="utf-8").read())}
    for path in scripts:
        yield from ((path, n, t) for n, t in _lines(os.path.join(ROOT, path), "//", names))


def test_no_text_for_a_seller_names_the_server():
    found = [f"{path}:{number}: {' '.join(text.split())[:160]}" for path, number, text in _texts()
             if CJK.search(text) and SERVER_WORDS.search(text)
             and not any(path.startswith(p) and piece in text for p, piece, _why in OWNERS)]
    assert not found, "\n".join(found)


def test_every_exception_is_still_there():
    texts = list(_texts())
    gone = [(p, piece) for p, piece, _why in OWNERS
            if not any(path.startswith(p) and piece in text for path, _n, text in texts)]
    assert not gone


@pytest.mark.parametrize("slug", [s for s, _t in helpdocs.HELP_DOCS if s != "site-owner"])
def test_the_help_for_sellers_names_no_setting(slug):
    found = [line for line in helpdocs.load_help_doc(slug).split("\n") if SERVER_WORDS.search(line)]
    assert not found
