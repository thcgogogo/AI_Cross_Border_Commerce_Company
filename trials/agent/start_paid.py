"""
start_paid.py — the paid run. The user starts it in a terminal and types their own Alibaba key.

    trials/agent/.venv/bin/python trials/agent/start_paid.py

The key is typed without being shown, stays in the memory of this program and of the small programs
it starts, and goes only to Alibaba. It is never written anywhere. All goals together stop at
5 US dollars, also when this is started again. `--pretend` plays the whole thing without a key.
"""
import argparse
import getpass
import os
import re
import shutil
import sys
import tempfile
import time
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import goals                                                            # noqa: E402
import money                                                            # noqa: E402
import runner                                                           # noqa: E402

RUNS = os.path.join(runner.HERE, "runs")
AT_ONCE = 3


def ask_key():
    """The key, or None. Nothing typed is ever shown."""
    if not sys.stdin.isatty():
        print("Please start this in a terminal window, so that the key can be typed unseen.")
        return None
    with warnings.catch_warnings():
        warnings.simplefilter("error")          # rather stop than show what is typed
        try:
            key = getpass.getpass("Paste your Alibaba key and press Return (nothing will show): ").strip()
        except getpass.GetPassWarning:
            print("This terminal cannot hide what you type, so nothing was asked.")
            return None
    if not re.fullmatch(r"[A-Za-z0-9._-]{16,200}", key):
        print("That does not look like a key: it should be one piece of letters and digits. "
              "Nothing was sent. Start again to retry.")
        return None
    return key


def find_region(key):
    """Which of Alibaba's two addresses takes the key. Asks for the list of models: that runs no
    model and costs nothing."""
    import httpx
    for region, address in money.ADDRESSES.items():
        try:
            r = httpx.get(address + "/models", headers={"Authorization": f"Bearer {key}"}, timeout=20,
                          trust_env=False, follow_redirects=False)
        except Exception as e:  # noqa: BLE001 — its text could hold the key
            print(f"  {region}: no answer ({type(e).__name__})")
            continue
        if r.status_code == 200:
            return region
    return None


def summary(records, model, engine, purse, folder):
    """A page for people: every goal, in English, with the agent's own words."""
    passed = sum(r["passed"] for r in records)
    lines = [f"# Paid run: {passed} of {len(records)} goals passed", "",
             f"Model {model}, engine {engine}. This run cost ${sum(r['cost'] for r in records):.2f}; "
             f"all runs so far ${purse.spent:.2f} of ${purse.limit:.2f}.", "",
             "| Goal | Result | Cost | Calls | Seconds |", "|---|---|---|---|---|"]
    for r in records:
        lines.append(f"| {r['en']} | {'passed' if r['passed'] else 'FAILED: ' + '; '.join(r['wrong'])[:300]} "
                     f"| {r['cost'] * 100:.1f} cents | {len(r['calls'])} | {r['seconds']} |".replace("\n", " "))
    for r in records:
        lines += ["", f"## {r['en']}", "", f"{r['zh']}", "", *(f"> {line}" for line in r["text"].split("\n")), "",
                  f"Steps: {', '.join(s['tool'] for s in r['steps'] if s['kind'] == 'tool') or 'none'}. "
                  f"Changes in the shop: {', '.join(r['changes']) or 'none'}."]
    path = os.path.join(folder, "summary.md")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return passed, path


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--model", default="qwen4-max", choices=sorted(money.PRICES["cn"]))
    p.add_argument("--engine", default="agentscope", choices=("agentscope", "own"))
    p.add_argument("--goals", default="", help="names of goals, with commas; all when left out")
    p.add_argument("--pretend", action="store_true", help="no key, no cost: prepared answers")
    a = p.parse_args(argv)
    for name in [n for n in os.environ if n.endswith(("_API_KEY", "_BASE_URL"))]:
        del os.environ[name]                    # only the typed key may be used
    chosen = [goals.BY_KEY[k] for k in a.goals.split(",")] if a.goals else goals.GOALS
    temp = tempfile.mkdtemp(prefix="tangent-paid-")
    purse = money.Purse(os.path.join(temp if a.pretend else RUNS, "spent.json"), runner.TRIAL_LIMIT)
    print(f"\n{len(chosen)} goals in a made-up shop, model {a.model}. Expected cost: about 1 US dollar.\n"
          f"It stops by itself at ${purse.limit:.0f} in all. Spent so far: ${purse.spent:.2f}.\n")
    key, region = None, "cn"
    if not a.pretend:
        key = ask_key()
        if not key:
            return 1
        print("Checking the key (free) ...")
        region = find_region(key)
        if not region:
            print("Alibaba did not accept this key. Nothing was spent. Check it and start again.")
            return 1
        print(f"The key works ({'Beijing' if region == 'cn' else 'international'} address).")
    print("Building the made-up shop ...")
    shop_from = runner.template(os.path.join(temp, "shop"))
    folder = os.path.join(temp if a.pretend else RUNS, time.strftime("%Y-%m-%d-%H%M%S"))
    print("Working. This takes about 5 to 10 minutes. Leave this window open.\n")

    def run(goal):
        if a.pretend:
            from stand_in import StandIn
            send = StandIn(goal.key)
        else:
            send = money.Send(key, region)
        return runner.apart(goal, a.engine, send, a.model, region, purse, shop_from)
    records, stop = {}, ""
    with ThreadPoolExecutor(AT_ONCE) as pool:
        waiting = {pool.submit(run, g): g for g in chosen}
        for done in as_completed(waiting):
            if done.cancelled():
                continue
            r = done.result()
            text = str(r)
            if key and key in text:             # cannot happen; if it did, it would not be kept
                r = {**r, "text": "", "steps": [], "calls": [], "passed": False, "wrong": ["showed the key"]}
            records[r["goal"]] = r
            runner.save(folder, r)
            print(f"{len(records):2}/{len(chosen)}  {'passed' if r['passed'] else 'FAILED'}  "
                  f"{r['cost'] * 100:4.1f} cents  {r['en'][:80]}", flush=True)
            if r.get("stopped") in ("key", "trial") and not stop:
                stop = r["stopped"]
                for other in waiting:
                    other.cancel()
    key = None
    records = [records[g.key] for g in chosen if g.key in records]
    if not a.pretend:
        shutil.rmtree(temp, ignore_errors=True)
    passed, path = summary(records, a.model, a.engine, purse, folder)
    if stop:
        print("\nStopped early: " + ("the limit for the whole trial is reached." if stop == "trial" else
                                     "Alibaba refused the key during the run."))
    print(f"\nDone: {passed} of {len(chosen)} passed. This run cost "
          f"${sum(r['cost'] for r in records):.2f}.\nResults: {path}\n"
          "Now go back to Claude and write: the run is finished")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nStopped by you. What was spent stays counted.")
        sys.exit(1)
