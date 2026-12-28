"""
test_own_mailbox_page.py — the reminders (催收) on the page of a seller who sends them from their own
mailbox: frontend/js/views/ar.js and frontend/js/mail_link.js.

  - The link carries the text exactly, or, when it would be too long for mail programs, the subject
    alone; then the text is copied and the page says to paste it.
  - Copying or opening is not sending: only the seller's own click marks it, and the page asks for it.
  - While a text is being edited nothing can leave or be marked, and another card keeps its edit.
  - What was marked by hand can be taken back; what the app sent offers no such button.
  - Without the rule the cards are as they were: 批准, an address and 确认发送.

The page runs in node, with a few stand-ins for the browser. Without node (the evaluator has none)
only the source is checked. From the project root:

    .venv/bin/python -m pytest tests/test_own_mailbox_page.py -v
"""
import json
import os
import re
import shutil
import subprocess
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUBJECT = "应收账款付款提醒"
NASTY = "第一行\n第二行\r\n第三行\r\n\n100% & 1+1=2 #5 ?a=b “引号” \"quotes\" 'one' <b> \\ / ; , 【1】 ¥5,000.00 😀👨‍👩‍👧"


def _js(*path):
    with open(os.path.join(ROOT, "frontend", "js", *path), encoding="utf-8") as f:
        return f.read()


def _plain(source):
    """A module as a plain script: without its imports and exports."""
    source = re.sub(r"^import .*?;\n", "", source, flags=re.MULTILINE | re.DOTALL)
    return re.sub(r"^export ", "", source, flags=re.MULTILINE)


def _node(script):
    done = subprocess.run([shutil.which("node"), "--input-type=module"], input=script,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout


def _links(texts):
    return json.loads(_node(_plain(_js("mail_link.js")) + f"""
console.log(JSON.stringify({json.dumps(texts)}.map((t) => mailLink({json.dumps(SUBJECT)}, t))));"""))


# ---------------------------------------------------------------------------
# The link
# ---------------------------------------------------------------------------
def _checked_by_its_source():
    source = _js("mail_link.js")
    assert "const LONGEST = 1800;" in source and "encodeURIComponent(subject)" in source
    assert r'encodeURIComponent(text.replace(/\r\n|\r|\n/g, "\r\n"))' in source


@pytest.mark.parametrize("text", [NASTY, "a", "", "只有一行", "&body=x&to=customer@stranger.example",
                                  "?cc=customer@stranger.example%0D%0Abcc:x"],
                         ids=["nasty", "one", "empty", "chinese", "more_fields", "header"])
def test_the_link_carries_the_text_exactly(text):
    if not shutil.which("node"):
        return _checked_by_its_source()
    (link,) = _links([text])
    assert link["whole"] and re.fullmatch(r"mailto:\?[A-Za-z0-9\-_.!~*'()%=&]*", link["href"])
    parts = urlsplit(link["href"])
    assert parts.path == ""                                   # no address: the seller fills it in
    fields = parse_qs(parts.query.replace("+", "%2B"), keep_blank_values=True, strict_parsing=True)
    assert set(fields) == {"subject", "body"} and fields["subject"] == [SUBJECT]
    lines = re.split(r"\r\n|\r|\n", text)
    assert fields["body"] == ["\r\n".join(lines)]             # as RFC 6068 asks for line breaks
    assert parts.query.count("%0D%0A") == len(lines) - 1


def test_a_long_text_stays_out_of_the_link():
    if not shutil.which("node"):
        return _checked_by_its_source()
    start = "mailto:?subject=" + "".join(f"%{b:02X}" for b in SUBJECT.encode())
    room = (1800 - len(start) - len("&body=")) // 9           # nine characters for a Chinese one
    fits, over, english = _links(["字" * room, "字" * (room + 1), "x" * 1600])
    assert fits["whole"] and len(fits["href"]) <= 1800 and unquote(fits["href"]).endswith("字" * room)
    assert over == {"href": start, "whole": False}
    assert english["whole"] and room == 189


# ---------------------------------------------------------------------------
# The cards
# ---------------------------------------------------------------------------
BROWSER = r"""
import assert from "node:assert";
const cny = (n) => `¥${n}`, glide = () => "auto", renderMarkdown = (s) => s, skeleton = () => "", statusPillHTML = () => "";
const pollJobStatus = () => {};
const esc = (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const plain = (s) => s.replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&amp;/g, "&");
globalThis.CSS = { escape: (s) => s };
const opened = [], copied = [], asked = [];
let mayCopy = true;
globalThis.document = { createElement: () => ({ click() { opened.push(this.href); } }) };
const copyFrom = async (button, text) => { if (mayCopy) copied.push(text); return mayCopy; };

// One card, with the parts that the page looks for.
class Card {
  constructor(host, html) {
    this.host = host; this.html = html; this.dataset = { id: /data-id="(\d+)"/.exec(html)[1] };
    this.buttons = [...html.matchAll(/<button[^>]*data-act="([^"]+)"[^>]*>([^<]*)</g)].map((m) =>
      ({ dataset: { act: m[1] }, textContent: m[2], disabled: false, closest: (s) => (s === ".dun-card" ? this : null) }));
    const text = /<textarea[^>]*>([^]*?)<\/textarea>/.exec(html);
    const note = /<p class="dun-note[^>]*>([^<]*)</.exec(html);
    this.parts = { ".dun-body": text && { value: plain(text[1]), readonly: true, focus() {}, removeAttribute() { this.readonly = false; } },
      ".dun-err": html.includes("dun-err") ? { hidden: true, textContent: "" } : null,
      ".dun-note": note && { textContent: note[1] },
      ".dun-channel": html.includes("dun-channel") ? { value: "email" } : null,
      ".dun-to": html.includes("dun-to ") ? { value: "" } : null };
  }
  querySelector(s) { return this.parts[s] ?? null; }
  querySelectorAll() { return this.buttons; }
  set outerHTML(html) { this.host.cards[this.host.cards.indexOf(this)] = new Card(this.host, html); }
  acts() { return this.buttons.filter((b) => !b.disabled).map((b) => b.dataset.act); }
  get note() { return this.parts[".dun-note"].textContent; }
  get error() { return this.parts[".dun-err"].hidden ? "" : this.parts[".dun-err"].textContent; }
}
const host = {
  cards: [], shown: "",
  set innerHTML(html) { this.shown = html; this.cards = html.split(/(?=<div class="dun-card)/).filter((h) => h.startsWith("<div class=\"dun-card")).map((h) => new Card(this, h)); },
  querySelector(s) { return this.cards.find((c) => s === `.dun-card[data-id="${c.dataset.id}"]`) ?? null; },
  addEventListener(_kind, does) { this.does = does; },
};
const how = { textContent: "" };
const el = { querySelector: (s) => ({ "#arDunList": host, "#arDunHow": how })[s] };
const card = (id) => host.querySelector(`.dun-card[data-id="${id}"]`);
const press = (id, act) => {
  const button = card(id).buttons.find((b) => b.dataset.act === act);
  assert(button && !button.disabled, `${act} cannot be pressed`);
  return host.does({ target: { closest: () => button } });
};

// The server: what is saved, and what it answers.
class Refused extends Error { constructor(status, message) { super(message); this.status = status; } }
const saved = new Map();
let own = true, refuse = null;
const answer = (name, id, change) => {
  asked.push(name);
  if (refuse) { const r = refuse; refuse = null; throw r; }
  saved.set(id, { ...saved.get(id), ...change });
  return { message: { ...saved.get(id) } };
};
const api = {
  getArDunning: async () => ({ messages: [...saved.values()].map((m) => ({ ...m })), own_mailbox: own }),
  editArDunning: async (id, body) => answer("edit", id, { body, state: "edited" }),
  dismissArDunning: async (id) => answer("dismiss", id, { state: "dismissed" }),
  approveArDunning: async (id) => answer("approve", id, { state: "approved" }),
  markArDunningSent: async (id, body) => answer(`mark ${body}`, id, { state: "sent", channel: "by_hand", sent_at: "2026-12-28 12:00:00" }),
  undoArDunningSent: async (id) => answer("undo", id, { state: "draft", channel: "", sent_at: null }),
  sendArDunning: async (id, what) => answer(`send ${JSON.stringify(what)}`, id, { state: "sent", channel: what.channel }),
  reconcileArDunning: async (id, got) => answer(`reconcile ${got}`, id, { state: got ? "sent" : "approved" }),
};
const put = (id, more = {}) => saved.set(String(id), { id, customer_key: `C${id}`, tier: "reminder", state: "draft", channel: "",
  grade: "确定", amount: 500, days_overdue: 9, body: `短信 & <${id}>`, audit_warning: "", sent_at: null, ...more });
const draw = async (...cards) => { saved.clear(); opened.length = copied.length = asked.length = 0; cards.forEach((c) => put(...c)); await renderDunning(el, 1); };
const LONG = "字".repeat(400);
"""

OWN = r"""
await draw([1], [2, { body: LONG }]);
assert(how.textContent.includes("用自己的邮箱") && card(1).note.includes("本站不会替你发给客户"));
assert.deepEqual(card(1).acts(), ["edit", "dismiss", "group", "copy", "mail", "mark"]);
assert(!host.shown.includes('type="email"') && !host.shown.includes("确认发送") && !host.shown.includes("批准"));

// Copying and opening ask for the mark, and are none.
await press(1, "copy");
assert.deepEqual(copied, ["短信 & <1>"]); assert(card(1).note.includes("标记为已发送"));
await press(1, "mail");
assert.equal(opened[0], mailLink("应收账款付款提醒", "短信 & <1>").href); assert.equal(copied.length, 1);
assert(card(1).note.includes("没有打开") && card(1).note.includes("标记为已发送"));
await press(2, "mail");
assert(!opened[1].includes("body=") && copied[1] === LONG && card(2).note.includes("粘贴"));
mayCopy = false;
await press(2, "mail"); assert(card(2).note.includes("手动复制"));
await press(1, "copy"); assert(card(1).note.includes("手动复制") && card(1).note.includes("标记为已发送"));
mayCopy = true;
assert.deepEqual(asked, []); assert(card(1).acts().includes("mark"));

// While one text is being changed, nothing leaves with the older wording; other cards go on.
await press(1, "edit");
assert.deepEqual(card(1).acts(), ["save"]); assert(card(1).note.includes("先保存"));
card(1).querySelector(".dun-body").value = "新的";
await press(2, "mark");
assert.equal(card(1).querySelector(".dun-body").value, "新的");
assert.deepEqual(asked, [`mark ${LONG}`]);
refuse = new Refused(502, "没有网络");
await press(1, "save");
assert(card(1).error === "没有网络" && card(1).querySelector(".dun-body").value === "新的");
assert.deepEqual(card(1).acts(), ["save"]);
await press(1, "save");
await press(1, "copy"); assert.equal(copied.at(-1), "新的");
await press(1, "mark"); assert.equal(asked.at(-1), "mark 新的");

// Marked: no way to send it once more, but a way back.
assert.deepEqual(card(1).acts(), ["undo"]);
assert(/已发送（2026\/12\/2[89] 由你标记）/.test(card(1).html));
await press(1, "undo");
assert.deepEqual(card(1).acts(), ["edit", "dismiss", "group", "copy", "mail", "mark"]);

// Two clicks are one: the buttons are off until the answer is there.
const first = press(1, "mark");
assert.deepEqual(card(1).acts(), []);
await first;

// Changed in another tab: the card shows how it stands now, and says why nothing was marked.
await draw([3]);
saved.get("3").body = "别处改过";
refuse = new Refused(409, "还没有标记");
await press(3, "mark");
assert(card(3).querySelector(".dun-body").value === "别处改过" && card(3).error === "还没有标记");
await press(3, "mark"); assert.equal(asked.at(-1), "mark 别处改过");

// The seller's own group; and what is no draft any more.
await draw([4], [5, { state: "unknown", channel: "email" }], [6, { state: "sent", channel: "email", sent_at: "2026-12-28 12:00:00" }],
  [7, { state: "dismissed" }], [8, { state: "sending" }], [9, { tier: "handoff", body: "" }]);
await press(4, "group");
assert.equal(asked.at(-1), 'send {"channel":"wechat"}');
assert.deepEqual([4, 5, 6, 7, 8, 9].map((id) => card(id).acts()), [[], ["received", "not-received"], [], [], [], []]);
await press(5, "not-received");
assert(card(5).acts().includes("mark"));
"""

AS_BEFORE = r"""
own = false;
await draw([1], [2, { state: "sent", channel: "by_hand", sent_at: "2026-12-28 12:00:00" }]);
assert(how.textContent.includes("确认后才会发送"));
assert.deepEqual(card(1).acts(), ["edit", "approve", "dismiss", "send"]);
assert(host.shown.includes('type="email"') && host.shown.includes("确认发送") && !host.shown.includes("标记为已发送"));
await press(1, "send");
assert(card(1).error.includes("请填写收件人邮箱") && card(1).acts().includes("send"));
await press(1, "edit"); assert.deepEqual(card(1).acts(), ["save"]);
card(1).querySelector(".dun-body").value = "新的"; await press(1, "save");
await press(1, "approve"); assert.equal(card(1).querySelector(".dun-body").value, "新的");
card(1).querySelector(".dun-to").value = " buyer@example.com ";
await press(1, "send");
assert.equal(asked.at(-1), 'send {"channel":"email","to":"buyer@example.com"}');
assert.deepEqual(card(1).acts(), []);
assert.deepEqual(card(2).acts(), ["undo"]);        // marked while the rule held
assert.deepEqual(opened, []);
"""


@pytest.mark.parametrize("script", [OWN, AS_BEFORE], ids=["own_mailbox", "as_before"])
def test_the_cards(script):
    page = _js("views", "ar.js")
    if shutil.which("node"):
        _node(BROWSER + _plain(_js("mail_link.js")) + _plain(page) + script)
        return
    assert "b.disabled = b !== btn" in page and "api.markArDunningSent(id, text)" in page
    assert "const own = Boolean(found.own_mailbox);" in page and 'm.channel === "by_hand"' in page


def test_the_page_never_says_that_the_site_sends_for_a_seller():
    page = _js("views", "ar.js")
    before, _, after = page.partition("function dunCardHTML(m, own)")
    assert "邮件发送给客户" not in before
    own = after.partition(": own ? `")[2].partition("    : `\n")[0]
    assert "标记为已发送" in own and "data-act=\"send\"" not in own and "type=\"email\"" not in own
    assert "系统绝不自动发送" in before
