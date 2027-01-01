"""
agent_money.py — the one door every model call of the agent goes through, its own thinking and the
writers of texts it uses (acq_writer.router, the reminders of 应收账款).

Before a call leaves, the most it can cost is booked against the limit of the goal and of the day
(agent_store.book); when the answer is there, what it really cost. So no call can start that could
take a goal or a day past its limit, whichever process makes it. The same booking asks whether the
goal is still being worked on: after a click on 停 no further call leaves.

Prices are the catalog's. An account whose key is not of Beijing pays a little more (agent.yaml).
"""
import json
import math
import time
from contextlib import contextmanager

from . import acq_writer, agent_store, config, providers
from .agent_store import MICROS, NoRoom

TRIES, WAITS = 3, (2, 6)


class Stopped(Exception):
    """No more model calls for now. `why`: goal | calls | day | gone | key | down. The text is for the
    seller."""

    def __init__(self, why, text=""):
        super().__init__(text or why)
        self.why, self.text = why, text


class Halt(BaseException):
    """A Stopped that the code of a writer must not take for a bad answer of the model."""

    def __init__(self, stopped):
        super().__init__(stopped.why)
        self.stopped = stopped


class Door:
    def __init__(self, g, model, rules, limit, tally, sleep=time.sleep):
        self.g, self.model, self.rules, self.limit = g, model, rules, limit
        self.tally, self.sleep = tally, sleep
        self.stopped = None             # the last Stopped, also when a writer caught it
        base = providers._base_url(config.provider_for(model)) or ""
        self.dearer = rules["intl"] if "intl" in base else 1

    @contextmanager
    def open(self):
        """Inside, the writers of the app go through this door too."""
        token = acq_writer.STAND_IN.set(lambda cost_listener: Writer(self, cost_listener))
        try:
            yield self
        finally:
            acq_writer.STAND_IN.reset(token)

    # -- what it costs ---------------------------------------------------------
    def micros(self, tokens_in, tokens_out):
        return math.ceil(config.cost_usd(self.model, tokens_in, tokens_out) * self.dearer * MICROS)

    def worst(self, chars, max_tokens):
        """The most a call can cost. No Chinese or English text has more tokens than characters."""
        return self.micros(chars + 200, max_tokens)

    def day_limit(self):
        """The day's limit for this goal: a yes of the seller to more counts for this goal only."""
        return int(self.limit * MICROS) + int(self.g.memory.get("extra") or 0)

    def left(self):
        """What may still be spent today, in millionths of a dollar."""
        return self.day_limit() - agent_store.spent(self.g.company_id)

    # -- one call ----------------------------------------------------------------
    def __call__(self, messages, max_tokens, tools=None, tool_choice=None, tally=None):
        """What providers.chat_once returns. Raises Stopped."""
        try:
            return self._ask(messages, max_tokens, tools, tool_choice, tally or self.tally)
        except Stopped as e:
            self.stopped = e
            raise

    def _ask(self, messages, max_tokens, tools, tool_choice, tally):
        text = json.dumps([messages, tools], ensure_ascii=False)
        booked, payer, why = self.worst(len(text), max_tokens), providers.current_payer(), ""
        for attempt in range(TRIES):
            if self.g.memory.get("calls", 0) >= self.rules["calls"]:
                raise Stopped("calls")
            try:
                day = agent_store.book(self.g, booked, int(self.rules["goal_limit"] * MICROS),
                                       self.day_limit())
            except NoRoom as e:
                raise Stopped(e.why) from None
            self.g.memory["calls"] = self.g.memory.get("calls", 0) + 1
            try:
                got = providers.chat_once(self.model, messages, max_tokens, tools, tool_choice)
            except providers.ProviderKeyMissing:
                agent_store.settle(self.g, day, booked, 0)
                raise Stopped("key", providers.why_no_model() or providers.NO_KEY) from None
            except providers.NoAnswer as e:
                # Without a clear refusal it may have run, so the whole booking stays spent.
                if e.status is not None:
                    agent_store.settle(self.g, day, booked, 0)
                known = providers.refusal(self.model, str(e))
                if known and not known.get("passes"):
                    if payer:
                        payer.refused = known["tell"]
                    raise Stopped("key", known["tell"]) from None
                why = known["tell"] if known else ""
                if e.status in (400, 401, 403, 404):
                    break
                if attempt < TRIES - 1:
                    self.sleep(WAITS[attempt])
                continue
            real = self.micros(got["input_tokens"], got["output_tokens"])
            agent_store.settle(self.g, day, booked, real)
            if tally:
                tally(self.model, got["input_tokens"], got["output_tokens"])
            if payer:
                payer.answered = True
            return got
        raise Stopped("down", why or "模型现在没有回答。")


class Writer:
    """Stands where the app's ModelRouter stands: the writers of the app ask it, and it asks the
    door, so what they cost counts too. `hard` is for a writer that makes up for a failed call by
    itself: then a stop goes through it."""
    fusion_enabled, last_stop_reason = False, None

    def __init__(self, door, tally=None, hard=False):
        self.door, self.cost_listener, self.hard = door, tally, hard

    def complete(self, system_prompt, user_content, model=None, effort=None, max_tokens=8000, **_more):
        try:
            got = self.door([{"role": "system", "content": system_prompt},
                             {"role": "user", "content": user_content}],
                            min(max_tokens, self.door.rules["writer_tokens"]),
                            tally=self.cost_listener)
        except Stopped as e:
            if self.hard:
                raise Halt(e) from None
            raise
        self.last_stop_reason = got["stop_reason"]
        return got["message"]["content"]
