"""
money.py — the one door every call of a model goes through.

It books the most a call can cost before the call leaves, and books the real cost when the answer
is there. So no call can start that could take a goal, a day or the whole trial past its limit.
The key lives only in the `Send` object, in memory. It is in no file, no log and no error text.
"""
import fcntl
import json
import os
import time
from contextlib import contextmanager

# US dollars for a million tokens, (in, out), from Alibaba's price page read on 2027-01-01. The
# page is in yuan: qwen4-max 10 / 30, qwen3.7-plus 2 / 8, qwen3.8-flash 0.8 / 2.7 in Beijing; the
# international prices are up to 50% higher. Counted at 7 yuan a dollar, which is on the high side,
# and without any discount or free tokens, so the real bill is not higher than what is shown here.
YUAN = 7.0
PRICES = {
    "cn": {"qwen4-max": (10, 30), "qwen3.7-plus": (2, 8), "qwen3.8-flash": (0.8, 2.7)},
    "intl": {"qwen4-max": (10.938, 32.813), "qwen3.7-plus": (2.998, 11.991),
             "qwen3.8-flash": (1.094, 3.427)}}
ADDRESSES = {"cn": "https://dashscope.aliyuncs.com/compatible-mode/v1",
             "intl": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"}
NO_THINKING = {"enable_thinking": False}          # as the app does: it costs and is slow
TRIES, WAITS = 3, (2, 6)


class Stopped(Exception):
    """A limit was reached, or the key was refused. `why`: goal | day | trial | key | down."""

    def __init__(self, why, text):
        super().__init__(text)
        self.why = why


def cost(model, region, tokens_in, tokens_out):
    price_in, price_out = PRICES[region][model]
    return (tokens_in * price_in + tokens_out * price_out) / YUAN / 1_000_000


class Purse:
    """What the whole trial has spent, in one file, so that starting it again does not start the
    five dollars again. Only sums are in it."""

    def __init__(self, path, limit):
        self.path, self.limit = path, limit

    @contextmanager
    def _open(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "a+", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            fh.seek(0)
            text = fh.read()
            try:
                now = json.loads(text) if text else {"spent": 0.0, "calls": 0}
            except ValueError as e:         # an unreadable purse is an empty purse: nothing runs
                raise Stopped("trial", f"{self.path} cannot be read") from e
            yield now
            fh.seek(0)
            fh.truncate()
            fh.write(json.dumps(now))
            fh.flush()

    def book(self, amount):
        with self._open() as now:
            if now["spent"] + amount > self.limit:
                raise Stopped("trial", f"the limit of ${self.limit:.2f} for the trial is reached")
            now["spent"] += amount
            now["calls"] += 1

    def settle(self, booked, real):
        with self._open() as now:
            now["spent"] = max(now["spent"] + real - booked, 0.0)

    @property
    def spent(self):
        with self._open() as now:
            return now["spent"]


class Send:
    """Sends one request to Alibaba. Knows the key; shows it to nobody."""

    def __init__(self, key, region):
        self._key, self._region, self._http = key, region, None

    def __getstate__(self):             # to a process of this trial, through memory
        return {"_key": self._key, "_region": self._region, "_http": None}

    def __call__(self, payload):
        import httpx
        if self._http is None:
            self._http = httpx.Client(
                base_url=ADDRESSES[self._region], timeout=httpx.Timeout(120, connect=15),
                trust_env=False, follow_redirects=False,
                headers={"Authorization": f"Bearer {self._key}"})
        r = self._http.post("/chat/completions", json=payload)
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, {}

    def __repr__(self):
        return "<Send>"


class Door:
    """`send(payload) -> (status, body)`. One per goal. `calls` is the record of it."""

    def __init__(self, send, model, region, purse, goal_limit, calls_limit, sleep=time.sleep):
        self.send, self.model, self.region, self.purse = send, model, region, purse
        self.goal_limit, self.calls_limit, self.sleep = goal_limit, calls_limit, sleep
        self.spent, self.calls, self.seen = 0.0, [], lambda line: None
        self.room = lambda booked: "go"     # the day's limit, see guard.Session.room

    def worst(self, chars, max_tokens):
        """The most a call can cost. No text has more tokens than characters in Chinese or
        English."""
        return cost(self.model, self.region, chars + 200, max_tokens)

    def __call__(self, payload, purpose="think"):
        """Returns the body of the answer in the format of OpenAI."""
        if len(self.calls) >= self.calls_limit:
            raise Stopped("goal", f"the limit of {self.calls_limit} calls for one goal is reached")
        payload = {**payload, "model": self.model, "stream": False, **NO_THINKING,
                   "messages": [_plain(m) for m in payload["messages"]]}
        most = int(payload.get("max_tokens") or payload.pop("max_completion_tokens", 0) or 1500)
        payload["max_tokens"] = most
        payload.pop("stream_options", None)
        text = json.dumps({k: payload.get(k) for k in ("messages", "tools")}, ensure_ascii=False)
        booked = self.worst(len(text), most)
        if self.spent + booked > self.goal_limit:
            raise Stopped("goal", f"the limit of ${self.goal_limit:.2f} for one goal is reached")
        if self.room(booked) == "last" and payload.get("tools"):
            payload["tool_choice"] = "none"     # enough money for its report, not for more work
        line = {"purpose": purpose, "chars": len(text), "in": None, "out": None, "cost": booked}
        for attempt in range(TRIES):
            self.purse.book(booked)
            started, status, body = time.time(), None, {}
            try:
                status, body = self.send(payload)
            except Exception as e:  # noqa: BLE001 — no answer: what it cost is not known
                line["error"] = type(e).__name__
            line["seconds"] = round(time.time() - started, 1)
            usage = body.get("usage") if status == 200 and isinstance(body, dict) else None
            if usage and body.get("choices"):
                line.update({"in": usage["prompt_tokens"], "out": usage["completion_tokens"],
                             "cached": (usage.get("prompt_tokens_details") or {}).get(
                                 "cached_tokens") or 0})
                line["cost"] = cost(self.model, self.region, line["in"], line["out"])
                line.pop("error", None)
                self.purse.settle(booked, line["cost"])
                self.spent += line["cost"]
                self.calls.append(line)
                self.seen(line)
                return body
            if status in (None, 200):       # it may have run, so the whole booking stays spent
                self.spent += booked
            else:                           # refused: nothing ran
                self.purse.settle(booked, 0.0)
                line["error"] = f"{status} {_code(body)}"
            if status in (400, 401, 403, 404):
                break
            if attempt < TRIES - 1:
                if self.spent + booked > self.goal_limit:
                    break
                self.sleep(WAITS[attempt])
        line["cost"] = booked if status in (None, 200) else 0.0
        self.calls.append(line)
        self.seen(line)
        raise Stopped("key" if status in (401, 403) else "down",
                      f"Alibaba gave no answer: {line.get('error')}")


def _plain(message):
    """A message with what every provider takes: text as one string, and no extra fields."""
    text = message.get("content")
    if isinstance(text, list):
        text = "\n".join(part.get("text", "") for part in text if part.get("type") == "text")
    return {"role": message["role"], "content": text or "",
            **{k: message[k] for k in ("tool_calls", "tool_call_id") if message.get(k)}}


def _code(body):
    """The short code of a refusal. Its message may repeat the request, so it is left out."""
    error = body.get("error") if isinstance(body, dict) else None
    code = (error or {}).get("code") if isinstance(error, dict) else None
    return str(code or "")[:60]
