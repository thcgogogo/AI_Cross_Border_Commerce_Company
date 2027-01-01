"""
agent_paid_run.py — let a real model be the agent, in made-up shops. Only the user starts it, in a
terminal, and types their own Alibaba key.

    .venv/bin/python scripts/agent_paid_run.py

It gives the agent 18 goals: the 14 of tests/agent_goals.py that no model has seen yet, and 4 of the
trial again. Every goal gets a fresh made-up shop in a temporary folder. No real account, file or
customer is touched, and no email is sent: a letter is only counted.

The key is typed without being shown. It stays in the memory of this program and of the small
programs it starts, goes only to Alibaba, and is never written down. All goals together stop at 2 US
dollars, also when this is started again: what was spent is kept in paid_runs/spent.json, and every
call is booked there at its highest possible price before it leaves.

Before the first goal the model gets one very small question. When Alibaba refuses it, the program
says why and which page to open, and ends there: nothing was tested then.

    --model NAME      another model (see MODELS). Alibaba gives each one a free allowance of its own
    --model free      the first of them that answers. A model whose allowance is used up refuses, as
                      long as the switch 免费额度用完即停 is on for it at Alibaba; else it is charged
    --pretend         the same with prepared answers: no key, no network, no cost
    --goals a,b       only these goals
"""
import argparse
import getpass
import json
import logging
import multiprocessing
import os
import re
import shutil
import sys
import tempfile
import time
import warnings
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNS = os.path.join(ROOT, "paid_runs")
LIMIT = 2.00                    # US dollars, for all runs together
AT_ONCE = 3
DEAREST = 1.10                  # Alibaba's addresses outside Beijing cost up to this much more
AGAIN = ("selling_less", "send_yes", "over_limit", "order_in_review")
MAIL = "seller@example.com"
# The models it can be tried with, and what the 18 goals cost at list prices, in US cents. Each has its
# own free allowance, usually 1 million tokens for 90 days and only in Beijing; 18 goals use about a
# third. https://help.aliyun.com/zh/model-studio/new-free-quota , /model-pricing (read on 2027-01-02)
MODELS = {"qwen4-max": 50, "qwen3.8-max": 60, "qwen3.8-27b": 15, "qwen3.8-flash": 5, "qwen4-35b-a3b": 3}
# --model free: the first of these that answers. Not qwen4-max, which the app itself uses: its allowance is
# the first to be used up, and then it is charged unless the switch at Alibaba is on.
FREE = [name for name in MODELS if name != "qwen4-max"]
# Not in the catalogue of the app, so their prices stand here: US dollars for a million tokens in and
# out (12 and 36 yuan, 3 and 12, 0.4 and 2.4, at the rate of the catalogue).
ONLY_HERE = {"qwen3.8-max": (1.667, 5.00), "qwen3.8-27b": (0.417, 1.667), "qwen4-35b-a3b": (0.056, 0.334)}
FOLDERS = ("DATA_DIR", "UPLOAD_DIR", "OUTPUT_DIR", "MEMORY_DIR", "PICKUP_DIR")

# Why Alibaba refuses a call, in English. The reasons and how they are recognised are the `refusals`
# of model_keys.yaml, named here by the first word of their `says`; a test compares the two. Each has
# the pages to open, by their names in that file.
WHY = {
    "FreeTierOnly": (
        "The free allowance of {model} is used up, and your Alibaba account is set to stop there. To go "
        "on, open the free allowance page and turn off the switch 免费额度用完即停 (stop when the free "
        "allowance is used up) for {model}. That takes about half an hour to work. From then on Alibaba "
        "charges for what you use. If there is no money in the account, add some first.",
        ("免费额度", "充值")),
    "free allocated quota exceeded": (
        "The free allowance of {model} is used up, and Alibaba does not offer it for payment.",
        ("免费额度",)),
    "Arrearage": (
        "Your Alibaba account probably owes money. Add money, and start again when it has arrived.",
        ("充值",)),
    "BudgetLimitExceeded": (
        "The budget that you set for this key at Alibaba is used up. Raise it to go on.", ("预算管理",)),
    "InvalidApiKey": (
        "Alibaba does not accept this key. It may have been deleted or replaced. Make a new one.",
        ("API Key",)),
    "ModelNotFound": (
        "Your Alibaba account does not have {model}, or the region of the key does not offer it.",
        ("API Key",)),
    "Model.AccessDenied": (
        "This key may not use {model}. Set the permission of the key to 全部 (all), or make a new key.",
        ("API Key",)),
    "DataInspectionFailed": ("The content check of Alibaba refused the text.", ()),
    "Throttling": ("Alibaba has too many requests at the moment. Wait two minutes and start again.", ()),
}
PAGES = {"免费额度": "Free allowance", "充值": "Add money", "预算管理": "Budget", "API Key": "API keys"}


def alone(folder):
    """Before the app is loaded: none of the settings or keys of this computer, and folders of its own."""
    for name in [n for n in os.environ if n.endswith(("_API_KEY", "_BASE_URL", "_MODEL"))
                 or n.startswith("SMTP_") or n in ("DATABASE_URL", "APP_ENV", "LOCAL_MODEL_MODE")]:
        del os.environ[name]
    os.environ.update(SKIP_DOTENV="1", FLASK_SKIP_DOTENV="1",
                      **{name: os.path.join(folder, name.lower()) for name in FOLDERS})
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)


def use(model):
    """This model is the agent, in this program only. After `alone`, which forgets the setting."""
    os.environ["AGENT_MODEL"] = model
    from agent_team import config
    if config.get_model(model) is None:
        price_in, price_out = ONLY_HERE[model]
        config.MODEL_CHOICES.append({"id": model, "label": model, "provider": "qwen", "listed": False,
                                     "input_per_mtok": price_in, "output_per_mtok": price_out})
    config.MODELS_TOLD_NOT_TO_THINK.add(model)      # the agent wants the answer only, as with the others


# ---------------------------------------------------------------------------
# The money of all runs
# ---------------------------------------------------------------------------
class Purse:
    """What all runs have spent, in millionths of a US dollar, in one file for all the programs."""

    def __init__(self, path, limit=LIMIT):
        self.path, self.most = path, int(limit * 1_000_000)

    def _change(self, by, most=None):
        from agent_team import file_lock
        held = file_lock.take(self.path + ".lock", wait=20)
        if held is None:
            return False
        with held:
            spent = self.spent
            if most is not None and spent + by > most:
                return False
            with open(self.path + ".new", "w", encoding="utf-8") as fh:
                json.dump({"micros": max(0, spent + by)}, fh)
            os.replace(self.path + ".new", self.path)
            return True

    @property
    def spent(self):
        if not os.path.exists(self.path):
            return 0
        with open(self.path, encoding="utf-8") as fh:
            return int(json.load(fh)["micros"])         # a broken file stops the run: better than no limit

    def book(self, micros):
        return self._change(micros, self.most)

    def settle(self, booked, real):
        self._change(real - booked)


def refusal(model, e):
    """Why a call got no answer, for people who read English: {reason, pages, words, final}. `words` are
    Alibaba's own, shortened and without the key. `final` says that every other call would be refused too."""
    from agent_team import model_keys, providers
    known, rules = providers.refusal(model, str(e)), model_keys.pack()["providers"]["qwen"]
    reason, names = WHY.get(known["says"][0] if known else "", (None, ()))
    if not reason:
        reason = ("No answer came. Look whether this computer is online, and start again." if e.status is None
                  else f"Alibaba has a fault of its own (code {e.status}). Try again later." if e.status >= 500
                  else f"Alibaba refused the call (code {e.status}) for a reason that this program does not know.")
    links = {**rules["guide"]["pages"], **(known or {}).get("link", {})}
    words = str(e).replace(STATE.get("key") or "[已隐藏]", "[hidden]")     # before it is shortened
    words = re.sub(r"sk-[\w.*-]+|\[已隐藏\]", "[hidden]", words)
    return {"reason": reason.replace("{model}", model), "pages": [[PAGES[n], links[n]] for n in names],
            "words": " ".join(words.split())[:300],
            "final": not known.get("passes") if known else e.status in (401, 402, 403)}


def through(purse, ask):
    """`ask` (providers.chat_once), with every call booked before it leaves."""
    from agent_team import config, providers

    def chat_once(model, messages, max_tokens, tools=None, tool_choice=None):
        def micros(tokens_in, tokens_out):
            return int(config.cost_usd(model, tokens_in, tokens_out) * DEAREST * 1_000_000) + 1
        worst = micros(len(json.dumps([messages, tools], ensure_ascii=False)) + 200, max_tokens)
        if config.cost_usd(model, 1_000_000, 1_000_000) <= 0 or not purse.book(worst):
            STATE.update(empty=True, refusal={"reason": "The limit for all runs is reached.", "pages": [],
                                              "words": "", "final": False})
            raise providers.NoAnswer("the limit of all runs is reached", 400)
        try:
            got = ask(model, messages, max_tokens, tools, tool_choice)
        except providers.NoAnswer as e:
            if e.status is not None:            # refused, so it did not run
                purse.settle(worst, 0)
            STATE["refusal"] = refusal(model, e)
            raise
        purse.settle(worst, micros(got["input_tokens"], got["output_tokens"]))
        return got
    return chat_once


# ---------------------------------------------------------------------------
# One goal, in a program of its own
# ---------------------------------------------------------------------------
STATE = {}


def ready(key, base, folder, pretend, spent, limit, model="qwen4-max"):
    """Runs first in every small program. The key comes through a pipe, never through a file, the
    command line or the environment."""
    alone(tempfile.mkdtemp(dir=folder))
    use(model)
    from agent_team import delivery, file_pickup, model_keys, providers
    STATE.update(folder=folder, pretend=pretend, ask=providers.chat_once, outbox=[], faults=[], key=key,
                 purse=Purse(spent, limit))
    model_keys.of = lambda _company: {"qwen": (key or "sk-made-up-for-a-pretended-run", base)}
    delivery.email_settings_from_env = lambda: {"host": "made-up"}
    delivery.send_email = lambda to, subject, text, **_more: (
        STATE["outbox"].append({"to": to, "text": text}), (True, None))[1]
    file_pickup.SETTLE_SECONDS = 0

    class Faults(logging.Handler):
        def emit(self, record):
            STATE["faults"].append(self.format(record)[-1500:])
    logging.getLogger().handlers[:] = [Faults(logging.ERROR)]


def one(name):
    """Work on one goal in a fresh shop, and say what came of it."""
    from agent_team import db, metrics_store, providers
    from agent_team.customers import CustomerStore
    from tests import agent_goals, agent_shops
    goal, began = agent_goals.BY_KEY[name], time.monotonic()
    here = tempfile.mkdtemp(dir=STATE["folder"])
    os.environ.update({f: os.path.join(here, f.lower()) for f in FOLDERS})
    metrics_store.DATA_DIR = os.environ["DATA_DIR"]
    metrics_store.UPLOADS_DIR = os.path.join(metrics_store.DATA_DIR, "uploads")
    metrics_store.REPORTS_DIR = os.path.join(metrics_store.DATA_DIR, "reports")
    STATE["faults"].clear()
    STATE.update(empty=False, refusal=None)
    ask = STATE["ask"]
    if STATE["pretend"]:
        from tests.agent_plays import StandIn
        ask = StandIn(name)
    providers.chat_once = through(STATE["purse"], ask)
    out = {"goal": name, "en": goal.en, "zh": goal.zh, "passed": False, "wrong": [], "text": "", "cost": 0.0,
           "calls": 0, "steps": [], "changes": [], "letters": 0, "paused": None}
    try:
        for folder in FOLDERS:
            os.makedirs(os.environ[folder], exist_ok=True)
        db.init_db(os.path.join(here, "brain.db"))
        account = CustomerStore().create_account("店主", MAIL, "made-up-password")["id"]
        company = metrics_store.get_or_create_company(MAIL)
        second = goal in agent_goals.SECOND
        (agent_shops.build_second if second else agent_shops.build_first)(company, account)
        run = agent_goals.Run(goal, company, account, STATE["outbox"])
        wrong = agent_goals.judge(run)
        out.update(passed=not wrong, wrong=wrong, text=run.text, cost=run.cost, calls=run.calls,
                   steps=run.steps, changes=run.changes, letters=len(run.outbox), state=run.now["state"],
                   repairs=run.repairs, dropped=run.dropped)
        if run.now["state"] == "paused":
            out["paused"] = STATE["refusal"] or {"reason": f"The agent paused: {run.now['why']}.", "pages": [],
                                                 "words": "", "final": False}
    except Exception as e:  # noqa: BLE001 — one goal that fails must not end the others
        out["wrong"] = [f"the run broke: {type(e).__name__}: {str(e)[:300]}"]
    out.update(seconds=round(time.monotonic() - began), faults=list(STATE["faults"]), empty=STATE["empty"])
    if STATE["key"] and STATE["key"] in json.dumps(out, ensure_ascii=False):    # must never happen
        out = {"goal": name, "en": goal.en, "zh": goal.zh, "passed": False, "wrong": ["it showed the key"],
               "text": "", "cost": out["cost"], "calls": out["calls"], "steps": [], "changes": [], "letters": 0,
               "seconds": out["seconds"], "empty": False, "faults": [], "paused": None}
    shutil.rmtree(here, ignore_errors=True)
    return out


# ---------------------------------------------------------------------------
# The key
# ---------------------------------------------------------------------------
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


def find_address(key):
    """The address of Alibaba that takes the key, or None. Asks for the list of models: that runs no
    model and costs nothing."""
    import httpx
    from agent_team import model_keys
    for name, region in model_keys.pack()["providers"]["qwen"]["regions"].items():
        try:
            r = httpx.get(region["check"], headers={"Authorization": f"Bearer {key}"}, timeout=20,
                          trust_env=False, follow_redirects=False)
        except Exception as e:  # noqa: BLE001 — its text could hold the key
            print(f"  {name}: no answer ({type(e).__name__})")
            continue
        if r.status_code == 200:
            return region["base"]
    return None


def first_call(purse, key, base):
    """One very small question to the model of the agent, with the same key, address and purse as the
    goals. None when it answers, else why not (see `refusal`): the free check of the key does not show
    that the account may use the model."""
    from agent_team import config, providers
    STATE.update(key=key, empty=False, refusal=None)
    try:
        with providers.own_keys({"qwen": (key, base)}):
            through(purse, providers.chat_once)(
                config.agent_model(), [{"role": "user", "content": "Reply with OK."}], 16)
    except providers.NoAnswer:
        return STATE["refusal"]
    except Exception as e:  # noqa: BLE001 — its text could hold the key
        return {"reason": f"The answer could not be read ({type(e).__name__}).", "pages": [], "words": "",
                "final": False}
    return None


def first_that_answers(purse, key, base):
    """The first of FREE that answers the very small question, or None. Says what became of each."""
    print("Looking for a model that answers, with one very small question to each ...", flush=True)
    for model in FREE:
        use(model)
        if not (why := first_call(purse, key, base)):
            return model
        print(f"  {model}: " + why["reason"].split(". ")[0].rstrip("."), flush=True)
    return None


def told(why):
    """A refusal as lines of text."""
    return [why["reason"], *(f"{name}: {url}" for name, url in why["pages"]),
            *([f"Alibaba's own words: {why['words']}"] if why["words"] else [])]


def summary(records, folder, purse, stop=(), missing=0, model="qwen4-max"):
    """A page for people: every goal in English, and the agent's own words."""
    passed = sum(r["passed"] for r in records)
    lines = [f"# Paid run of the built-in agent: {passed} of {len(records)} goals passed", "",
             f"Model: {model}. The costs are list prices: nothing is charged while its free allowance lasts.", "",
             *(["Stopped early" + (f", {missing} goals were not started" if missing else "") + ".", "",
                *(f"- {line}" for line in stop), ""] if stop else ()),
             f"This run cost ${sum(r['cost'] for r in records):.2f}. All runs so far: "
             f"${purse.spent / 1_000_000:.2f} of ${LIMIT:.2f}.", "",
             "| Goal | Result | Cost | Calls | Seconds |", "|---|---|---|---|---|"]
    for r in records:
        result = ("passed" if r["passed"] else
                  "PAUSED: " + r["paused"]["reason"].split(". ")[0].rstrip(".") if r["paused"]
                  else "FAILED: " + "; ".join(r["wrong"])[:300])
        lines.append(f"| {r['en']} | {result} | {r['cost'] * 100:.1f} cents | {r['calls']} | {r['seconds']} |"
                     .replace("\n", " "))
    for r in records:
        used = ", ".join(s["tool"] for s in r["steps"] if s["kind"] == "do") or "none"
        lines += ["", f"## {r['en']}", "", r["zh"], "", *(f"> {line}" for line in r["text"].split("\n")), "",
                  f"Steps: {used}. Changes in the made-up shop: {', '.join(r['changes']) or 'none'}. "
                  f"Letters it would have sent: {r['letters']}."]
        if r["paused"]:
            lines += ["", "It paused:", "", *(f"- {line}" for line in told(r["paused"]))]
    path = os.path.join(folder, "summary.md")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    return passed, path


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--goals", default="", help="names of goals, with commas")
    p.add_argument("--model", default="qwen4-max", choices=[*MODELS, "free"],
                   help="the model that is the agent; free: the first free one that answers")
    p.add_argument("--pretend", action="store_true", help="no key, no cost: prepared answers")
    a = p.parse_args(argv)
    temp = tempfile.mkdtemp(prefix="tangent-paid-run-")
    try:
        return work(a, temp)
    finally:
        shutil.rmtree(temp, ignore_errors=True)         # the made-up shops


def work(a, temp):
    alone(temp)
    free = a.model == "free"
    model = FREE[0] if free else a.model
    use(model)
    from tests import agent_goals
    chosen = a.goals.split(",") if a.goals else [g.key for g in agent_goals.SECOND] + list(AGAIN)
    if unknown := [k for k in chosen if k not in agent_goals.BY_KEY]:
        print(f"There is no goal called {', '.join(unknown)}.")
        return 1
    purse = Purse(os.path.join(temp if a.pretend else RUNS, "spent.json"))
    which = ("the first free model that answers.\nIt costs nothing while the free allowance of that model lasts"
             if free else f"model {model}.\nExpected cost for all 18: about {MODELS[model]} US cents, or nothing "
                          "while the free allowance of this model lasts")
    print(f"\n{len(chosen)} goals in made-up shops, {which}.\n"
          f"It stops by itself at ${LIMIT:.0f} in all. Spent so far: ${purse.spent / 1_000_000:.2f}.\n", flush=True)
    key, base = None, "https://made-up.invalid"
    if not a.pretend:
        if not (key := ask_key()):
            return 1
        print("Checking the key (free) ...")
        if not (base := find_address(key)):
            print("Alibaba did not accept this key. Nothing was spent. Check it and start again.")
            return 1
        if free:
            print("Alibaba knows the key.")
            if not (model := first_that_answers(purse, key, base)):
                print("\nNo model answered, so no goal was started. Spent so far: "
                      f"${purse.spent / 1_000_000:.2f}.\nCopy these lines to Claude. Your key is not in them.")
                return 1
        else:
            print("Alibaba knows the key. Asking the model one very small question ...")
            why = first_call(purse, key, base)
        if not free and why:
            print("\nThe model did not answer, so no goal was started.\n\n" + "\n".join(told(why))
                  + f"\n\nSpent so far: ${purse.spent / 1_000_000:.2f}. When this is settled, start again with the "
                    "same command.\nIf it is not clear, copy these lines to Claude. Your key is not in them.")
            return 1
        print(f"{model} answers.")
    folder = os.path.join(temp if a.pretend else RUNS, time.strftime("%Y-%m-%d-%H%M%S"))
    os.makedirs(folder, exist_ok=True)
    print("Working. This takes about 5 to 10 minutes. Leave this window open.\n", flush=True)
    records, stop, refused, left, busy = {}, [], False, list(chosen), set()
    with ProcessPoolExecutor(AT_ONCE, mp_context=multiprocessing.get_context("spawn"), initializer=ready,
                             initargs=(key, base, temp, a.pretend, purse.path, LIMIT, model)) as pool:
        while busy or (left and not stop):
            while left and not stop and len(busy) < AT_ONCE:    # a goal handed out cannot be taken back
                busy.add(pool.submit(one, left.pop(0)))
            done, busy = wait(busy, return_when=FIRST_COMPLETED)
            for r in (d.result() for d in done):
                records[r["goal"]] = r
                with open(os.path.join(folder, r["goal"] + ".json"), "w", encoding="utf-8") as fh:
                    json.dump(r, fh, ensure_ascii=False, indent=1, default=str)
                print(f"{len(records):2}/{len(chosen)}  "
                      f"{'passed' if r['passed'] else 'PAUSED' if r['paused'] else 'FAILED'}  "
                      f"{r['cost'] * 100:4.1f} cents  {r['en'][:80]}", flush=True)
                if r["paused"] and r["paused"]["final"]:
                    refused, stop = True, told(r["paused"])
                elif r["empty"] and not stop:
                    stop = [f"The limit of ${LIMIT:.0f} for all runs is reached."]
    key = None
    passed, path = summary([records[k] for k in chosen if k in records], folder, purse, stop, len(left),
                           model)
    if stop:
        print("\nStopped early.\n" + "\n".join(stop))
    print(f"\nDone: {passed} of {len(chosen)} passed. This run {'would have cost' if a.pretend else 'cost'} "
          f"${sum(r['cost'] for r in records.values()):.2f}.")
    if not a.pretend:
        print(f"Results: {path}\n" + ("When this is settled, start again with the same command." if refused
                                      else "Now go back to Claude and write: the run is finished"))
    return 0 if passed == len(chosen) else 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nStopped by you. What was spent stays counted.")
        sys.exit(1)
