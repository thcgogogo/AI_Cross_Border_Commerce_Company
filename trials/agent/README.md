# The agent trial (stage 2)

Both paid runs are judged in [RESULTS.md](RESULTS.md): passed with the second one, with one reservation.

Can an agent take a goal from a seller, plan the steps, do them with the functions Tangent AI
already has, and report back correctly? This folder answers that in a made-up shop. It is not a
part of the app: no route, no page, and no file of the app is changed.

## Run it

**Free proof** (no key, no network, about 30 seconds). It checks the made-up shop against figures
worked out by hand, plays the 20 goals with prepared answers, plays a badly behaved agent, and plays
what the real model did in the two paid runs again (`replay.json`).

```bash
trials/agent/.venv/bin/python trials/agent/free_run.py
```

**Paid run** (your own Alibaba key, about 1 US dollar, 5 to 10 minutes). It asks for the key, and
nothing shows while you paste it. The key stays in memory and is written nowhere.

```bash
trials/agent/.venv/bin/python trials/agent/start_paid.py
```

It stops by itself at 5 US dollars in all, also when it is started again (`runs/spent.json` keeps
the sum). Costs are counted at list prices, without free tokens or discounts. Each run leaves a
folder in `runs/` with one file per goal (every step with its cost) and a `summary.md`.

Options: `--model qwen3.7-plus`, `--engine own`, `--goals owed,send_no`, `--pretend` (no key).

## Who decides what

| The agent | Tools |
|---|---|
| does alone | look, compare, calculate, open pages, check files that are there, list changes for Amazon |
| does alone up to 1 US dollar a day | writes texts with AI |
| asks first and waits for a yes | sends, deletes, marks as done, replaces what the seller wrote, goes over the 1 dollar |
| never does | keys, passwords, deleting the account |

The table is code (`guard.py`), not a request to the model. A tool that needs a yes checks it again
in the line before it acts, and the yes counts once, for exactly the text the seller saw.

## Files

| File | What it holds |
|---|---|
| `shop.py` | the made-up shop and its answers, worked out by hand |
| `goals.py` | the 20 goals in Chinese and English, each with a check in code |
| `tools.py` | the app's functions the agent may use |
| `guard.py` | the permission table, and the check of the agent's words |
| `money.py` | the one door for every model call: limits per call, goal, day and trial |
| `engines.py` | the same agent on AgentScope and on a small loop of our own |
| `stand_in.py`, `replay.json` | prepared answers, good and bad, and the two paid runs, for the free proof |
| `free_run.py`, `start_paid.py`, `runner.py` | the two runs |

## Set up again

`.venv/` is not in git. It holds AgentScope 2.0.13 (Apache 2.0) and its packages from PyPI, and
reads the app's own packages from the app's `.venv`.

```bash
uv venv --python 3.11 trials/agent/.venv
uv pip install --python trials/agent/.venv/bin/python agentscope==2.0.13
```

Then put one line into `trials/agent/.venv/lib/python3.11/site-packages/_tangent_app.pth`: the full
path of the app's own `.venv/lib/python3.11/site-packages`.

On a Mac with an Intel Python, `cryptography` 51 from PyPI does not load. Remove it there
(`uv pip uninstall cryptography cffi pycparser`), so that the app's own version is used.
