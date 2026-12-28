"""
test_new_look.py — the look of the app ("Horizon", 2026-12): one stylesheet for every page, and a
landing page that says only what is true.

What can be read from the files is checked here: colours come from the tokens and can be read on
their background, nothing is loaded from elsewhere, less motion means no motion, and the example
on the landing page adds up in the same engine that sellers use. How a page looks is not something
a test can tell. Run from the project root:

    .venv/bin/python -m pytest tests/test_new_look.py -v
"""
import glob
import os
import re
import shutil
import subprocess
from decimal import Decimal

import pytest

import app
from agent_team import acq_costs

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VIEWS = os.path.join(ROOT, "frontend", "js", "views")


def read(*path):
    with open(os.path.join(ROOT, *path), encoding="utf-8") as fh:
        return fh.read()


CSS = re.sub(r"/\*.*?\*/", "", read("frontend", "style.css"), flags=re.S)
SCREEN, PRINT = CSS.split("@media print", 1)
TOKENS = dict(re.findall(r"(--[\w-]+):\s*([^;]+);", re.search(r":root \{(.*?)\n\}", CSS, re.S).group(1)))
SCRIPTS = {os.path.relpath(p, os.path.join(ROOT, "frontend", "js")): open(p, encoding="utf-8").read()
           for p in glob.glob(os.path.join(ROOT, "frontend", "js", "**", "*.js"), recursive=True)}
LANDING = SCRIPTS[os.path.join("views", "landing.js")]


# ---- one design system --------------------------------------------------------------------------

def test_colours_come_from_the_tokens():
    rules = SCREEN.split("\n}", 1)[1]                     # after :root
    rules = re.sub(r'url\("data:[^"]*"\)', "", rules)
    assert set(re.findall(r"#[0-9a-fA-F]{3,8}\b", rules)) <= {"#fff", "#000"}


def test_every_token_in_use_exists():
    used = set(re.findall(r"var\((--[\w-]+)\)", CSS + "".join(SCRIPTS.values())))
    made = set(re.findall(r"(--[\w-]+)\s*:", CSS + "".join(SCRIPTS.values())))
    assert used - made == set()


def _light(colour):
    parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (c / 12.92 if c <= .03928 else ((c + .055) / 1.055) ** 2.4 for c in parts)
    return .2126 * r + .7152 * g + .0722 * b


@pytest.mark.parametrize("text, ground", [
    *((t, g) for g in ("--bg", "--card", "--inset", "--raised", "--deep")
      for t in ("--ink", "--ink-2", "--muted", "--muted-2", "--accent", "--green", "--amber", "--red")),
    ("--accent-ink", "--accent"), ("--light-ink", "--light")])
def test_text_can_be_read_on_its_ground(text, ground):
    a, b = sorted((_light(TOKENS[text]), _light(TOKENS[ground])))
    assert (b + .05) / (a + .05) >= 4.5


def test_the_keyboard_can_see_where_it_is():
    assert re.search(r":focus-visible[^{]*\{[^}]*outline:\s*2px solid var\(--accent\)", SCREEN)


def test_nothing_is_loaded_from_elsewhere():
    for text in (CSS, SCRIPTS["sky.js"], SCRIPTS["main.js"]):
        assert not re.findall(r"https?://(?!www\.w3\.org/)", text)
    assert "@import" not in CSS
    page = read("frontend", "index.html")
    assert not re.findall(r'<(?:script|link|img)[^>]*(?:src|href)="(?:https?:)?//', page)


def test_the_latin_font_leaves_chinese_punctuation_alone():
    fonts = re.findall(r"@font-face\{(.*?)\}", CSS)
    assert fonts
    for font in fonts:
        assert "unicode-range:U+0-2E7F" in font           # ，。「」 start at U+3001
        path = re.search(r'url\("(/assets/[^"]+)"\)', font).group(1)
        assert os.path.exists(os.path.join(ROOT, "frontend", *path.strip("/").split("/")))


def test_less_motion_means_no_motion():
    assert re.search(r"@media \(prefers-reduced-motion: reduce\) \{\s*\*, \*::before", SCREEN)
    assert "prefers-reduced-motion: reduce" in SCRIPTS["sky.js"]
    # The style sheet cannot stop a scroll that a script asks for.
    asked = {name for name, text in SCRIPTS.items() if re.search(r'behavior:\s*"smooth"', text)}
    assert asked == set()


def test_no_coloured_little_pictures_in_the_pages():
    little = re.compile("[\U0001F300-\U0001FAFF\u231A-\u231B\u23E9-\u23FA\u2B00-\u2BFF]")
    own = {"fusion.js", "fusion_workflows.js", "experience.js"}         # baseline files, not touched
    for name, text in SCRIPTS.items():
        if os.path.basename(name) in own:
            continue
        # cardTitle("⏰", …) names an icon that is drawn as lines
        drawn = set(re.findall(r'^\s*"(.)": `<svg', text, re.M))
        text = re.sub(r"(?m)^\s*//.*$", "", text)
        assert set(little.findall(text)) <= drawn, name


# ---- the landing page ---------------------------------------------------------------------------

def test_the_landing_page_has_words_for_every_way_to_sign_up():
    who = re.search(r"const WHO = \{(.*?)\n\};", LANDING, re.S).group(1)
    assert set(re.findall(r"^  (\w+):", who, re.M)) == {"first_owner", "invite_only", "closed"}


def test_the_example_shop_is_called_an_example():
    assert "示例店铺，数字是虚构的" in LANDING


def test_the_example_adds_up_in_the_engine():
    rows = dict(re.findall(r'\["(售价|商品成本|运费|平台费 15%|你想留的利润)", "(?:US\$|− )([\d.]+)"\]', LANDING))
    product = {"price": rows["售价"], "product_cost": rows["商品成本"], "shipping_cost": rows["运费"],
               "fee_pct": "15", "refund_pct": "0", "keep_profit": rows["你想留的利润"]}
    out = acq_costs.limit({k: Decimal(v) for k, v in product.items()})
    said = re.search(r"每单最多花</dt><dd>US\$([\d.]+)", LANDING).group(1)
    assert out["spend"] == float(said)
    assert Decimal(rows["平台费 15%"]) == Decimal(rows["售价"]) * 15 / 100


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
    assert 'href="/style.css' in text and "<style" not in text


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
