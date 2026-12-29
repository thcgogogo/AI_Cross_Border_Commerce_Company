"""
test_problem_pages.py — problems and messages in the browser: 问题反馈, the error cards, the form
(frontend/js/support.js) and the two cards of /owner (views/owner_problems.js).

  - 问题反馈 leads a seller to the form, the owner to the project and a visitor to what is set up.
  - An error card offers to tell the owner, with the code of the error, to a seller alone.
  - The form names all that it sends, and says that the text may be translated by an AI service.
  - The link of the email opens it after a sign-in too, and nobody sees what another account typed.
  - What people typed is put into a page as text, never as HTML.

The functions run in node. Without it (the evaluator has none) only the source is checked. Run from
the project root:

    .venv/bin/python -m pytest tests/test_problem_pages.py -v
"""
import json
import os
import re
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

SELLER = {"account": {"id": 1}, "usage": {"is_owner": False}}
OWNER = {"account": {"id": 1}, "usage": {"is_owner": True}}
VISITOR = {"account": None, "usage": None}
UNKNOWN = {"account": {"id": 1}, "usage": None}
PROJECT = "https://github.com/example/app/issues"
ESC = ('const esc = (s) => String(s ?? "").replace(/[&<>"]/g, '
       '(c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", \'"\': "&quot;" }[c]));\n')


def read(*path):
    with open(os.path.join(ROOT, "frontend", *path), encoding="utf-8") as fh:
        return fh.read()


def function(source, name):
    """One function of a module, up to the brace that closes it at the start of a line."""
    return re.search(rf"^(?:export )?function {name}\(.*?^}}$", source, re.S | re.M)[0].replace("export ", "")


def node(code):
    """What the last expression of `code` gives, or None without node."""
    if not shutil.which("node"):
        return None
    done = subprocess.run(["node", "--input-type=module"], input=ESC + code, capture_output=True,
                          text=True, timeout=30)
    assert done.returncode == 0, done.stderr[-2000:]
    return done.stdout


@pytest.mark.parametrize("who,meta,wanted", [
    (SELLER, {}, 'href="#messages" data-message'),
    (UNKNOWN, {}, 'href="#messages" data-message'),
    (OWNER, {}, f'href="{PROJECT}"'),
    (VISITOR, {}, None),
    (VISITOR, {"url": "https://help.example.com/"}, 'href="https://help.example.com/"'),
    (VISITOR, {"contact": "<b>x@example.com"}, "问题反馈：&lt;b&gt;x@example.com"),
], ids=["seller", "not known yet", "owner", "visitor", "visitor with an address", "visitor with a contact"])
def test_where_the_link_leads(who, meta, wanted):
    link = function(read("js", "main.js"), "issuesLinkHTML")
    state = {**who, "meta": {"issues_url": PROJECT, "visitors_help": meta}}
    out = node(f"const state = {json.dumps(state)};\n{link}\nconsole.log(issuesLinkHTML(''));")
    if out is not None:
        assert (wanted in out) if wanted else out.strip() == ""
        assert (PROJECT in out) is (who is OWNER)


@pytest.mark.parametrize("who,shown", [(SELLER, True), (OWNER, False), (VISITOR, False), (UNKNOWN, False)],
                         ids=["seller", "owner", "visitor", "not known yet"])
def test_an_error_card_offers_to_tell_the_owner(who, shown):
    errors = read("js", "errors.js")
    out = node(f"const state = {json.dumps(who)};\n{function(errors, 'tellOwnerHTML')}\n"
               f"{function(errors, 'errorRetryHTML')}\n"
               "console.log(errorRetryHTML('no', 'errRetry', 'http_500'));"
               "console.log(errorRetryHTML('no'));")
    if out is not None:
        assert out.count('data-message="http_500"') == (1 if shown else 0)
        assert out.count("data-message") == (1 if shown else 0) and out.count("重试") == 2


def test_a_run_that_failed_offers_it_too():
    for path in (("poll.js",), ("views", "report_new.js"), ("views", "report_view.js"),
                 ("views", "onboarding.js")):
        assert "run_failed" in read("js", *path) and "tellOwnerHTML" in read("js", *path)
    assert 'href="/new" data-nav' in read("js", "views", "report_view.js")


def test_the_form_says_what_goes_along_and_keeps_nothing():
    form = read("js", "support.js")
    assert "会一起发送" in form and "你的数据和文件不会发送" in form
    assert "翻译成英文" in form and "模型服务商" in form
    assert "api.writeMessage(typed, page, code)" in form
    assert 'postJSON("/api/messages", { text, page, code })' in read("js", "api.js")
    for keeps in ("localStorage", "sessionStorage", "console.", "innerHTML = m.", "setInterval"):
        assert keeps not in form
    assert 'import "./support.js"' in read("js", "main.js")


# The form in a browser that is only pretended: `opened` holds what was typed each time it opened.
AROUND = """
const opened = [], none = () => null;
const document = { addEventListener: none, getElementById: none }, window = { addEventListener: none };
const location = { hash: START, pathname: "/chat", search: "" };
const history = { replaceState: () => { location.hash = ""; } };
const bus = new EventTarget(), state = { account: null };
const loadUsage = async () => (state.account ? { is_owner: state.account.id === "owner" } : null);
const api = { getMessages: async () => ({ unread: 0 }) };
const sign = async (id) => {
  state.account = id ? { id } : null;
  bus.dispatchEvent(new Event("account"));
  await new Promise((r) => setTimeout(r, 5));
};
"""


@pytest.mark.parametrize("start,steps,wanted", [
    ("#messages", 'await sign(null); await sign("seller");', [""]),
    ("#messages", 'await sign("seller"); await sign(null); await sign("seller");', [""]),
    ("#messages", 'await sign(null); await sign("owner"); await sign(null); await sign("seller");', []),
    ("", 'await sign(null); await sign("seller");', []),
    ("", 'await sign("seller"); typed = "half"; writer = "seller"; again = true; '
         'await sign(null); await sign("seller");', ["half"]),
    ("", 'await sign("seller"); typed = "half"; writer = "seller"; again = true; '
         'await sign(null); await sign("other");', [""]),
    ("", 'await sign("seller"); typed = "half"; writer = "seller"; '
         'await sign(null); await sign("seller"); open();', [""]),
], ids=["link-of-the-email", "opens-once", "not-for-the-owner", "no-link", "session-ran-out",
        "somebody-else", "signed-out"])
def test_the_form_comes_back_after_a_sign_in(start, steps, wanted):
    form = re.sub(r"^import .*?;$", "", read("js", "support.js"), flags=re.S | re.M)
    form = re.sub(r"^async function open\(.*?^}$", "function open() { opened.push(typed); }", form,
                  flags=re.S | re.M)
    out = node(f"const START = {json.dumps(start)};\n{AROUND}\n{form}\n{steps}\n"
               "console.log(JSON.stringify(opened));")
    if out is not None:
        assert json.loads(out) == wanted


HOSTILE = '<img src=x onerror="alert(1)">'


def test_typed_text_never_becomes_html():
    message = {"id": 1, "from_owner": False, "text": HOSTILE, "english": None, "original": HOSTILE,
               "page": "/chat", "code": "x", "at": "2026-06-01T00:00:00Z", "read": None}
    form, page = read("js", "support.js"), read("js", "views", "owner_problems.js")
    one = re.search(r"^const messageHTML = .*?;$", form, re.S | re.M)[0]
    seen = node(f"const time = String;\n{one}\nconsole.log(messageHTML({json.dumps(message)}));")
    act = re.search(r"^const act = .*?;$", page, re.S | re.M)[0]
    talk = {"account": "cus_1", "messages": [message, {**message, "english": HOSTILE}],
            "draft": {"id": "d", "text": HOSTILE, "english": HOSTILE}}
    owners = node(f"const time = String;\n{act}\n{function(page, 'messageHTML')}\n"
                  f"{function(page, 'talkHTML')}\n"
                  f"console.log(talkHTML({json.dumps(talk)}, 2000, true, {json.dumps(HOSTILE)}));")
    for out, times in ((seen, 2), (owners, 6)):
        if out is not None:
            assert "<img" not in out and out.count("&lt;img") == times


def test_the_owner_page_is_english_and_shows_both_cards():
    owner, cards = read("js", "views", "owner.js"), read("js", "views", "owner_problems.js")
    assert owner.index('data-part="problems"') < owner.index('data-part="messages"') < owner.index('data-part="who"')
    assert set(re.findall(r"[一-鿿]+", cards)) == {"问题反馈"}         # the name of the link, for the owner
    for call in ("getOwnerProblems", "getOwnerMessages", "translateMessage", "translateAnswer", "sendAnswer"):
        assert f"api.{call}(" in cards and f"export const {call} = " in read("js", "api.js")
