"""
test_join_page.py — a one-time link in the browser (frontend/js/main.js and views/join.js).

A link of the owner is /login#invite=<secret> or /login#reset=<secret>. The page shell takes the
secret out of the address before anything is drawn, hands it to the page and opens no sign-in
window over it; the page sends it in the body of a request. A plain /login works as before.

The shell is run in node with the stand-in for the browser of test_page_shell.py. Without node (the
evaluator has none) only the source is checked. Run from the project root:

    .venv/bin/python -m pytest tests/test_join_page.py -v
"""
import os
import re
import shutil
import subprocess

import pytest

from tests.test_page_shell import HARNESS, ROOT

SETUP = HARNESS.partition("/* MAIN */")[0]
RUN = {
    "an invitation": ("#invite=0a1b", "null", r"""
assert.deepEqual(joined, [{ kind: "invite", token: "0a1b", address: "/" }]);
assert.equal(windows, 0);
"""),
    "a link for a new password": ("#reset=0a1b", "null", r"""
assert.deepEqual(joined, [{ kind: "reset", token: "0a1b", address: "/" }]);
assert.equal(windows, 0);
"""),
    "a link that lost its secret": ("#invite=", "null", r"""
assert.deepEqual(joined, [{ kind: "invite", token: "", address: "/" }]);
"""),
    "somebody who is signed in": ("#invite=0a1b", '{ id: 1, name: "a", email: "a@example.com" }', r"""
assert.deepEqual(joined, [{ kind: "invite", token: "0a1b", address: "/" }]);
navigate("/chat"); await tick();
assert.equal(joined.length, 1);
assert.equal(location.pathname, "/chat");
"""),
    "a plain sign-in page": ("", "null", r"""
assert.deepEqual(joined, []);
assert.equal(windows, 1);
"""),
    "another part of the address": ("#does", "null", r"""
assert.deepEqual(joined, []);
assert.equal(windows, 1);
"""),
}


def _read(*path):
    with open(os.path.join(ROOT, "frontend", "js", *path), encoding="utf-8") as fh:
        return fh.read()


@pytest.mark.parametrize("name", RUN)
def test_the_shell_takes_the_secret_out_of_the_address(name, tmp_path):
    source = _read("main.js")
    assert 'if (link) history.replaceState({}, "", "/");' in source
    if not shutil.which("node"):
        return
    where, account, checks = RUN[name]
    setup = SETUP
    for old, new in (
            ('{ pathname: "/reports/1", search: "" }', f'{{ pathname: "/login", search: "", hash: "{where}" }}'),
            ("replaceState: (a, b, p) => { location.pathname = p; }",
             'replaceState: (a, b, p) => { location.pathname = p; location.hash = ""; }'),
            ('account: { id: 1, name: "a", email: "a@example.com" }', f"account: {account}"),
            ("const auth = { init() {}, renderAccountWidget() {} };", """
const joined = []; let windows = 0;
const join = { mount(el, { params }) { joined.push({ ...params, address: location.pathname + location.hash }); } };
const owner = other;
const auth = { init() {}, renderAccountWidget() {}, openEntryModal() { windows += 1; } };""")):
        assert setup.count(old) == 1, old
        setup = setup.replace(old, new)
    lines = [line for line in source.splitlines() if not line.startswith("import ")]
    main = "\n".join(lines).replace("export function navigate", "function navigate")
    script = tmp_path / "shell.mjs"
    script.write_text(f"{setup}\n{main}\nconst tick = () => new Promise((r) => setTimeout(r, 5));\n"
                      f"await tick();\n{checks}", encoding="utf-8")
    done = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr[-2000:]


def test_the_secret_leaves_the_page_in_a_body_only():
    api, join = _read("api.js"), _read("views", "join.js")
    for name, route in (("checkLink", "link"), ("acceptInvite", "invite"), ("resetByLink", "reset-link")):
        call = re.search(rf"export const {name} = .*?;\n", api, re.S)[0]
        assert f'postJSON("/api/{route}", ' in call and "${" not in call
        assert f"api.{name}(" in join
    for keeps in ("localStorage", "sessionStorage", "cookie", "console."):
        assert keeps not in join
