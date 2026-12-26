"""
test_page_shell.py — the page shell (frontend/js/main.js): what one page may leave to the next.

All pages used to be drawn into one element that was never thrown away. The click handler of a
report stayed on it, so feedback on the next report was stored for the first one as well, and a
report that was left while it loaded was drawn over the page the seller had gone to.

The shell is run here in node with a stand-in for the browser. Without node (the evaluator has
none) only its source is checked. Run from the project root:

    .venv/bin/python -m pytest tests/test_page_shell.py -v
"""
import os
import shutil
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# main.js with its imports replaced: two pages that load when told to, and count their clicks.
HARNESS = r"""
import assert from "node:assert";
class El {
  constructor() { this.kids = []; this.on = {}; this.html = ""; this.classList = { add() {}, remove() {}, toggle() {}, contains: () => false }; }
  addEventListener(name, f) { (this.on[name] ||= []).push(f); }
  replaceChildren(...kids) { this.kids = kids; }
  before() {} remove() {} setAttribute() {} querySelector() { return new El(); }
  set innerHTML(v) { this.html = v; } get innerHTML() { return this.html; }
  click() { (this.on.click || []).forEach((f) => f()); }
}
const ids = {}; const listeners = {};
globalThis.location = { pathname: "/reports/1", search: "" };
globalThis.history = { length: 2, pushState: (a, b, p) => { location.pathname = p; }, replaceState: (a, b, p) => { location.pathname = p; } };
globalThis.window = { scrollTo() {}, addEventListener() {} };
globalThis.document = { title: "", body: new El(), createElement: () => new El(), querySelector: () => new El(),
  getElementById: (id) => (id === "backToChat" ? null : ids[id] ||= new El()), addEventListener() {} };

const gates = {}; const votes = []; const closed = [];
const opened = (id) => { let go; const wait = new Promise((r) => { go = r; }); gates[id] = go; return wait; };
const reportView = { async mount(el, { params }) {
  el.innerHTML = "loading";
  await opened(params.runId);
  if (params.runId === "9") throw new Error("its elements are gone");
  el.innerHTML = `report ${params.runId}`;
  el.addEventListener("click", () => votes.push(params.runId));
  return () => closed.push(params.runId);
} };
const settings = { mount(el) { el.innerHTML = "settings"; } };
const other = { mount() {} };
const [landing, fusion, workflow, workflowHub, crossBorder, marketIntel, today, acquisition, studio, chat] = Array(10).fill(other);
const state = { account: { id: 1, name: "a", email: "a@example.com" }, meta: {} };
const bus = { addEventListener() {} };
const [loadMeta, loadMe, loadChangelogState] = Array(3).fill(async () => {});
const esc = String;
const auth = { init() {}, renderAccountWidget() {} };
const onboarding = { init() {} };
process.on("unhandledRejection", (e) => { console.error("unhandled", e); process.exit(1); });

/* MAIN */

const tick = () => new Promise((r) => setTimeout(r, 5));
const shown = () => ids.view.kids[0] || ids.view;
await tick();
gates["1"](); await tick();
assert.equal(shown().html, "report 1");
"""
RUN = {
    "a vote on the second report is only for the second": r"""
navigate("/reports/2"); await tick(); gates["2"](); await tick();
shown().click();
assert.deepEqual(votes, ["2"]);
assert.deepEqual(closed, ["1"]);
""",
    "a report that was left while it loaded stays away": r"""
navigate("/reports/2"); await tick();
navigate("/settings"); await tick();
gates["2"](); await tick();
assert.equal(shown().html, "settings");
shown().click();
assert.deepEqual(votes, []);
assert.deepEqual(closed, ["1", "2"]);      // and it is closed, so that no timer goes on
navigate("/reports/1"); await tick(); gates["1"](); await tick();
assert.equal(shown().html, "report 1");
""",
    "one that fails after it was left disturbs nobody": r"""
navigate("/reports/9"); await tick();
navigate("/settings"); await tick();
gates["9"](); await tick();
assert.equal(shown().html, "settings");
""",
}


@pytest.mark.parametrize("name", RUN)
def test_a_page_leaves_nothing_to_the_next(name, tmp_path):
    with open(os.path.join(ROOT, "frontend", "js", "main.js"), encoding="utf-8") as fh:
        source = fh.read()
    assert '$("view").replaceChildren(el);' in source and 'el = $("view")' not in source
    if not shutil.which("node"):
        return
    lines = [line for line in source.splitlines() if not line.startswith("import ")]
    main = "\n".join(lines).replace("export function navigate", "function navigate")
    script = tmp_path / "shell.mjs"
    script.write_text(HARNESS.replace("/* MAIN */", main) + RUN[name], encoding="utf-8")
    done = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr[-2000:]
