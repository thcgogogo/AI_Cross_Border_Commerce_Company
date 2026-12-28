"""
test_chinese_messages.py — what the app tells a seller is in Chinese, and the watch list of
/markets counts from the moment it is saved.

  - A wrong password, a refused sign-up and the like used to answer in English on pages that are
    in Chinese. Every error app.py writes out is read here; the owner page is the one English
    screen, and three messages of the multi-model chat are still to be changed.
  - The market page asked only once, while it opened, whether the watch list was filled in. After
    the first save "generate now" opened the form again until the page was loaded anew. The page
    is run here in node; without node (the evaluator has none) only its source is checked.

Network-free. Run from the project root:

    .venv/bin/python -m pytest tests/test_chinese_messages.py -v
"""
import ast
import os
import re
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402 — one-time, idempotent module boot
from agent_team import db  # noqa: E402
from agent_team.customers import CustomerStore  # noqa: E402

CHINESE = re.compile("[\u4e00-\u9fff]")
OWNER_PAGE = {"There is no such account.", "There is no such table."}
STILL_ENGLISH = {"Pick at least one text model.", "Type a question to start.",
                 "Pick at least one model."}


def _source(*path):
    with open(os.path.join(ROOT, *path), encoding="utf-8") as f:
        return f.read()


def _words(node):
    """The text written out in an expression (what is filled in at run time is left out)."""
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else ""
    if isinstance(node, (ast.JoinedStr, ast.BinOp, ast.IfExp, ast.BoolOp)):
        return "".join(_words(n) for n in ast.iter_child_nodes(node))
    return ""


def test_every_error_the_server_writes_out_is_in_chinese():
    found = set()
    for node in ast.walk(ast.parse(_source("app.py"))):
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value == "error":
                    text = _words(value)
                    if re.search("[A-Za-z]", text) and not CHINESE.search(text):
                        found.add(text)
    assert found - OWNER_PAGE - STILL_ENGLISH == set()


def test_every_error_about_an_account_is_in_chinese():
    raised = [_words(node.exc.args[0]) for node in ast.walk(ast.parse(_source("agent_team", "customers.py")))
              if isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call) and node.exc.args]
    assert raised and all(CHINESE.search(text) for text in raised)


@pytest.fixture
def client(tmp_path, monkeypatch):
    db.init_db(str(tmp_path / "brain.db"))
    monkeypatch.setattr(app, "CUSTOMERS", CustomerStore())
    monkeypatch.setenv("SIGNUP_ALLOWED_EMAILS", "seller@example.com")
    return app.app.test_client()


def _sign_up(client, **changes):
    return client.post("/api/signup", json={
        "name": "Seller", "email": "seller@example.com", "password": "password1", **changes})


def test_a_wrong_password_is_refused_in_chinese(client):
    assert _sign_up(client).status_code == 200
    answer = app.app.test_client().post("/api/login", json={
        "email": "seller@example.com", "password": "not-this-one"})
    assert (answer.status_code, answer.get_json()["error"]) == (401, "邮箱或密码不正确。")


@pytest.mark.parametrize("changes, message", [
    ({"name": ""}, "请填写姓名。"),
    ({"email": "nobody"}, "请输入有效的邮箱地址。"),
    ({"password": "short"}, "密码至少 8 位。"),
], ids=["no name", "no email address", "short password"])
def test_a_sign_up_is_refused_in_chinese(client, changes, message):
    answer = _sign_up(client, **changes)
    assert (answer.status_code, answer.get_json()["error"]) == (400, message)


def test_an_email_that_is_taken_is_refused_in_chinese(client):
    assert _sign_up(client).status_code == 200
    answer = _sign_up(app.app.test_client())
    assert (answer.status_code, answer.get_json()["error"]) == (400, "这个邮箱已经注册过，请直接登录。")


# market_intel.js with its imports replaced: a page whose elements remember what they show.
MARKET = r"""
import assert from "node:assert";
class El {
  constructor() { this.on = {}; this.innerHTML = ""; this.value = ""; this.hidden = true; }
  addEventListener(name, f) { this.on[name] = f; }
  scrollIntoView() {}
  insertAdjacentHTML() {}
}
const ids = {};
const page = { innerHTML: "", addEventListener() {}, removeEventListener() {},
  querySelector: (s) => ids[s.slice(1)] ||= new El() };
let started = 0;
const api = {
  getMarketIntelWatchlist: async () => ({ watchlist: SAVED, enabled: true }),
  getMarketIntelHistory: async () => ({ reports: [] }),
  saveMarketIntelWatchlist: async (body) => ({ watchlist: body }),
  startMarketIntel: async () => { started++; return { job_id: "j", run_id: 1 }; },
};
const state = { account: { name: "a" } };
const esc = String, glide = () => "auto", pageHead = () => "", renderMarkdown = String;
const skeleton = () => "", statusPillHTML = () => "", pollJobStatus = () => 0;

/* PAGE */

await mount(page, { params: {}, navigate() {} });
"""
BEFORE = r"""
assert.equal(ids.miEditor.hidden, false);
assert.match(ids.miLatest.innerHTML, /先设置关注列表/);
await ids.miGen.on.click();
assert.equal(started, 0);
"""
SAVE = r"""
page.querySelector("#mi_platforms").value = PLATFORMS;
await ids.miSave.on.click();
"""
AFTER = r"""
assert.match(ids.miWatch.innerHTML, /amazon/);
assert.match(ids.miWatch.innerHTML, /编辑关注列表/);
assert.match(ids.miLatest.innerHTML, /今天还没有日报/);
await ids.miGen.on.click();
assert.equal(started, 1);
"""
CASES = {
    "it counts as soon as it is saved": ("{}", BEFORE + SAVE.replace("PLATFORMS", '"amazon"') + AFTER),
    "saved without a platform it is still empty": ("{}", BEFORE + SAVE.replace("PLATFORMS", '""') + BEFORE),
    "one that was there when the page opened counts": ('{ platforms: ["amazon"] }', AFTER),
}


@pytest.mark.parametrize("name", CASES)
def test_the_watch_list(name):
    saved, steps = CASES[name]
    source = _source("frontend", "js", "views", "market_intel.js")
    assert "const hasWatch = () =>" in source and not re.search(r"hasWatch(?! = \(\) =>|\(\))", source)
    if not shutil.which("node"):
        return
    source = re.sub(r"(?m)^import .*$", "", source)
    source = source.replace("export async function", "async function")
    script = MARKET.replace("SAVED", saved).replace("/* PAGE */", source) + steps
    done = subprocess.run(["node", "--input-type=module"], input=script, capture_output=True,
                          text=True, timeout=30)
    assert done.returncode == 0, done.stderr[-2000:]
