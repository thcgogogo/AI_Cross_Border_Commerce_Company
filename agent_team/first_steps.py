"""
first_steps.py — the three things a new seller does first, on top of the chat (/chat).

The list begins on the first visit of an account that has done none of the three. One that has done
any of them already uses the app and never gets it. Each step ticks itself off from what is stored
already, so nothing has to be reported and no table was added. Once every step is ticked the page
shows the list one last time and it is gone; the seller can put it away earlier, because somebody
who only checks finance files never fills in a product.

The one thing kept is `profile_json["first_steps"]`: True while the list is there, False once it
is over.

The order (chat.yaml) is ours: the reports are judged with the costs, so costs come first and
give a first figure at once. The key comes last, because only words need it.
"""
import os

from . import acq_costs, config, metrics_store, model_keys, onboarding
from .db import session_scope
from .models import (RUN_KIND_REPORT, AcqCreatorOrder, AcqSearchTerm, AcqTraffic, DiscMarketRow,
                     DiscTrendPoint, Metric, Run, UploadCoverage)

PROFILE_KEY = "first_steps"
COSTS, FILE, KEY = "costs", "file", "key"
STEPS = (COSTS, FILE, KEY)
# Rows that only a file of the seller can have made. The cost sheet is a step of its own, and a
# photo answers no question about the shop.
_FROM_FILES = (AcqSearchTerm, AcqTraffic, AcqCreatorOrder, UploadCoverage, DiscTrendPoint,
               DiscMarketRow)


def put_away(company_id):
    metrics_store.merge_profile(company_id, {PROFILE_KEY: False})


def _costs(products):
    """One product whose costs are complete gives the first answer."""
    return any(p["limit"]["state"] != acq_costs.STATE_MISSING for p in products)


def _file(company_id):
    with session_scope() as session:
        def some(model, *where):
            return session.query(model.id).filter(
                model.company_id == company_id, *where).first() is not None
        # A file of the report team is known by the figures of its report. The sample file of its
        # wizard is not one of the seller.
        sample = os.path.splitext(onboarding.DEMO_FILE_NAME)[0]
        return any(some(m) for m in _FROM_FILES) or some(
            Metric, Metric.run_id == Run.id, Run.kind == RUN_KIND_REPORT,
            ~Metric.source_file.contains(sample))


def payload(company_id, texts):
    """The list for the page, or None. `texts` is `start` of chat.yaml. When every step is ticked,
    this is the last time it is shown."""
    going = metrics_store.get_profile(company_id).get(PROFILE_KEY)
    if going is False:
        return None
    products = acq_costs.list_products(company_id)
    done = {COSTS: _costs(products), FILE: _file(company_id), KEY: model_keys.works(company_id)}
    if config.local_model_mode():
        del done[KEY]                           # a model on this computer needs no key
    if going is None:
        if any(done.values()):
            return None                         # somebody who has used the app before
        metrics_store.merge_profile(company_id, {PROFILE_KEY: True})
    finished = all(done.values())
    if finished:
        put_away(company_id)
    return {"finished": finished, "steps": [
        {"step": name, "done": done[name], **texts[name],
         "half": texts[name].get("half", "") if name == COSTS and products else ""}
        for name in STEPS if name in done]}
