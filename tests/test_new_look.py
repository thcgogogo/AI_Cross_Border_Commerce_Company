"""
test_new_look.py — the look of the app (design of 2026-12): one line that touches one curve, the
planet behind every page, one set of parts (ui.css), and a landing page that says only what is true.

What can be read from the files is checked here: colours come from the tokens and can be read on
their background, nothing is loaded from elsewhere, less motion means no motion, the menu holds
every page, and the example on the landing page adds up in the same engine that sellers use. How a
page looks is not something a test can tell. Run from the project root:

    .venv/bin/python -m pytest tests/test_new_look.py -v
"""
import glob
import os
import re
import shutil
import subprocess
from decimal import Decimal

import pytest
import yaml

import app
from agent_team import acq_costs

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VIEWS = os.path.join(ROOT, "frontend", "js", "views")


def read(*path):
    with open(os.path.join(ROOT, *path), encoding="utf-8") as fh:
        return fh.read()


def sheet(name):
    return re.sub(r"/\*.*?\*/", "", read("frontend", name), flags=re.S)


UI, STYLE, FONTS = sheet("ui.css"), sheet("style.css"), sheet("fonts.css")
CSS = UI + STYLE
TOKENS = dict(re.findall(r"(--[\w-]+):([^;}]+)", re.search(r":root\{(.*?)\n\}", UI, re.S).group(1)))
PLANET = {name: read("frontend", "planet", name) for name in ("globe.js", "data.js")}
SCRIPTS = {os.path.relpath(p, os.path.join(ROOT, "frontend", "js")): open(p, encoding="utf-8").read()
           for p in glob.glob(os.path.join(ROOT, "frontend", "js", "**", "*.js"), recursive=True)}
LANDING = SCRIPTS[os.path.join("views", "landing.js")]


# ---- one design system --------------------------------------------------------------------------

def test_colours_come_from_the_tokens():
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgb|hsl)a?\(", STYLE)


def test_every_token_in_use_exists():
    every = CSS + "".join(SCRIPTS.values())
    used = set(re.findall(r"var\((--[\w-]+)\)", every))
    # A script also sets one with setProperty("--x", …).
    made = set(re.findall(r"(--[\w-]+)\s*:", every)) | set(re.findall(r"""setProperty\(["'](--[\w-]+)""", every))
    assert used - made == set()


def _light(colour):
    parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (c / 12.92 if c <= .03928 else ((c + .055) / 1.055) ** 2.4 for c in parts)
    return .2126 * r + .7152 * g + .0722 * b


@pytest.mark.parametrize("text, ground", [
    *((t, g) for g in ("--night", "--panel")
      for t in ("--star", "--soft", "--dim", "--faint", "--air", "--lamp", "--loss")),
    ("--paper-ink", "--paper"), ("--paper-dim", "--paper")])
def test_text_can_be_read_on_its_ground(text, ground):
    colour = [c if len(c) == 7 else "#" + "".join(x * 2 for x in c[1:]) for c in (TOKENS[text], TOKENS[ground])]
    a, b = sorted(map(_light, colour))
    assert (b + .05) / (a + .05) >= 4.5


def test_the_keyboard_can_see_where_it_is():
    assert re.search(r":focus-visible\{[^}]*outline:2px solid var\(--air\)", UI)


def test_nothing_is_loaded_from_elsewhere():
    ours = [CSS, FONTS, PLANET["globe.js"], PLANET["data.js"], *(SCRIPTS[n] for n in ("planet.js", "shell.js", "main.js"))]
    for text in ours:
        assert not re.findall(r"https?://(?!www\.w3\.org/)", text)
    assert "@import" not in CSS + FONTS
    page = read("frontend", "index.html")
    assert not re.findall(r'<(?:script|link|img)[^>]*(?:src|href)="(?:https?:)?//', page)


def test_the_latin_font_leaves_chinese_punctuation_alone():
    latin = re.findall(r"@font-face\{(.*?)\}", UI)
    assert len(latin) == 1
    last = [int(part.split("-")[-1], 16) for part in
            re.search(r"unicode-range:([^;}]+)", latin[0]).group(1).replace("U+", "").split(",")]
    assert max(last) < 0x3001                              # ，。「」 start there


def test_every_font_file_is_there_and_so_is_its_licence():
    files = re.findall(r'url\("(/assets/[^"]+)"\)', UI + FONTS)
    assert len(files) > 90
    for path in files:
        assert os.path.exists(os.path.join(ROOT, "frontend", *path.strip("/").split("/"))), path
    assert os.path.exists(os.path.join(ROOT, "frontend", "assets", "fonts", "sc", "LICENSE.txt"))
    assert os.path.exists(os.path.join(ROOT, "frontend", "planet", "three-LICENSE.txt"))


def test_the_chinese_font_holds_every_character_the_pages_use():
    held = set()
    for part in ",".join(re.findall(r"unicode-range:([^;}]+)", FONTS)).replace("U+", "").split(","):
        first, _, end = part.partition("-")
        held.update(range(int(first, 16), int(end or first, 16) + 1))
    words = "".join(SCRIPTS.values()) + read("agent_team", "acquisition_packs", "chat.yaml")
    missing = {c for c in words if "\u4e00" <= c <= "\u9fff" and ord(c) not in held}
    assert missing == set()


def test_less_motion_means_no_motion():
    assert re.search(r"@media\(prefers-reduced-motion:reduce\)\{[^@]*\*,\*::before,\*::after\{animation:none!important;transition:none!important", UI)
    assert "prefers-reduced-motion: reduce" in PLANET["globe.js"]
    # The style sheet cannot stop a scroll that a script asks for.
    asked = {name for name, text in SCRIPTS.items() if re.search(r'behavior:\s*"smooth"', text)}
    assert asked == set()


def test_no_coloured_little_pictures_in_the_pages():
    little = re.compile("[\U0001F300-\U0001FAFF\u231A-\u231B\u23E9-\u23FA\u2B00-\u2BFF]")
    own = {"fusion.js", "fusion_workflows.js", "experience.js"}         # baseline files, not touched
    for name, text in SCRIPTS.items():
        if os.path.basename(name) not in own:
            assert not little.findall(re.sub(r"(?m)^\s*//.*$", "", text)), name


# ---- the frame: one planet, one line, one menu --------------------------------------------------

def test_the_menu_holds_every_page():
    menu = dict(re.findall(r'\["(/[\w/-]*)", "([^"]+)"', re.search(r"export const PAGES = \[(.*?)\];", SCRIPTS["shell.js"], re.S).group(1)))
    pages = {path: name for path, name, _ in yaml.safe_load(read("agent_team", "acquisition_packs", "chat.yaml"))["pages"]}
    del pages["/settings"]                                # stands with the account
    assert menu == {"/chat": "聊天", **pages}


def test_a_page_stands_only_where_the_planet_can():
    places = set(re.findall(r"(\w+): \{ lon", SCRIPTS["planet.js"])) | {"soon"}
    asked = set(re.findall(r'data-camera="([a-z]+)"', "".join(SCRIPTS.values())))
    assert asked and asked <= places


def test_every_page_says_where_the_planet_stands():
    for name in ("chat", "today", "studio", "acquisition", "settings", "owner", "join", "workflow", "report_view", "market_intel"):
        assert "data-camera=" in SCRIPTS[os.path.join("views", name + ".js")], name


def test_the_map_credit_is_on_the_public_page_and_in_the_app():
    credit = "地图：NASA 夜光影像、Natural Earth 道路与城区、GeoNames 城市。"
    assert credit in LANDING and credit in SCRIPTS[os.path.join("views", "auth.js")] + SCRIPTS["shell.js"] + SCRIPTS["main.js"]


# ---- the landing page ---------------------------------------------------------------------------

def test_the_landing_page_has_words_for_every_way_to_sign_up():
    who = re.search(r"const WHO = \{(.*?)\n\};", LANDING, re.S).group(1)
    assert set(re.findall(r"^  (\w+):", who, re.M)) == {"first_owner", "invite_only", "closed"}


def test_the_example_shop_is_called_an_example():
    assert LANDING.count("示例数据") >= 2


def test_the_example_adds_up_in_the_engine():
    shop = dict(re.findall(r"(\w+): ([\d.]+)", re.search(r"const EXAMPLE = \{(.*?)\};", LANDING).group(1)))
    product = {"price": shop["price"], "product_cost": shop["product"], "shipping_cost": shop["freight"],
               "fee_pct": str(Decimal(shop["fee"]) * 100), "refund_pct": "0", "keep_profit": "0"}
    assert acq_costs.limit({k: Decimal(v) for k, v in product.items()})["spend"] == float(shop["limit"])


def test_the_landing_page_promises_no_price_and_quotes_nobody():
    for word in ("套餐价", "/月", "试用期", "客户评价", "用户都在用", "领先", "第一品牌"):
        assert word not in LANDING
    addresses = set(re.findall(r"https?://([^/\"'`$]+)", LANDING))
    assert addresses <= {"github.com", "www.w3.org"}


# ---- pages the server draws, and quotations -------------------------------------------------------

def test_the_help_pages_wear_the_same_look():
    page = app.app.test_client().get("/help/quickstart")
    text = page.get_data(as_text=True)
    assert page.status_code == 200
    for part in ("fonts.css", "ui.css", "style.css"):
        assert f'href="/{part}"' in text
    assert "<style" not in text and 'src="/js/planet.js"' in text and 'data-stage' in text


def test_an_unknown_address_gets_a_page_and_stays_a_404():
    client = app.app.test_client()
    page = client.get("/nope")
    assert page.status_code == 404
    text = page.get_data(as_text=True)
    assert "没有这个页面" in text and 'href="/"' in text and "/nope" not in text
    # Programs that ask keep their plain answer.
    for answer in (client.get("/api/nope"), client.get("/js/nope.js"), client.post("/nope")):
        assert answer.status_code in (404, 405)
        assert "没有这个页面" not in answer.get_data(as_text=True)


def test_a_quotation_is_one_and_stays_escaped(tmp_path):
    source = SCRIPTS["components.js"]
    assert "<blockquote>" in source
    if not shutil.which("node"):
        return
    script = tmp_path / "quote.mjs"
    script.write_text("\n".join(x for x in source.splitlines() if not x.startswith("import ")) + r"""
const out = renderMarkdown("> 本报告 <img src=x onerror=alert(1)>\n正文 > 1");
if (out !== "<blockquote>本报告 &lt;img src=x onerror=alert(1)&gt;</blockquote><p>正文 &gt; 1</p>") throw new Error(out);
""", encoding="utf-8")
    done = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr[-2000:]
