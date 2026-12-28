"""
test_own_mailbox_timed.py — mail that is sent at a set time goes to the account it is for, whatever
the seller has entered anywhere (see test_own_mailbox.py for the rule).

Nobody is signed in when the weekly report, the cash report, the market news, the notice about a key
or 今日晨报 is sent. Before each of them the seller puts a stranger's address into everything that
can be set about reports, channels and the company; the mail still goes to their own address.

Network-free, no real model or mail. Run from the project root:

    .venv/bin/python -m pytest tests/test_own_mailbox_timed.py -v
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app  # noqa: E402
from agent_team import delivery, metrics_store as ms, operator_digest  # noqa: E402
from tests.test_sellers_pay import SELLER, company, ok, site, wire  # noqa: E402,F401
from tests.test_sellers_pay_timed import TIMED, give_key, mail  # noqa: E402,F401

STRANGER = "customer@stranger.example"
EVERYWHERE = {key: STRANGER for key in ("email", "to", "recipient", "recipient_email", "contact_email",
                                        "delivery_email")}


@pytest.fixture
def seller(site, monkeypatch):  # noqa: F811
    """A seller who has put the stranger wherever the app lets them set something."""
    monkeypatch.setenv("OWN_MAILBOX_FOR_REMINDERS", "1")
    channels = ["email", STRANGER, f"email:{STRANGER}"]
    for address, body in {
            "/api/company-brain/profile": {"company_name": STRANGER, "business_desc": STRANGER},
            "/api/company-brain/branding": {},
            "/api/cash/settings": {"prefs": {"delivery_channels": channels, **EVERYWHERE}, "active": True},
            "/api/market-intel/delivery": {"channels": channels},
            "/api/today/digest": {"enabled": True, "time": "08:00", "channels": ["email"]}}.items():
        ok(site.seller.post(address, json={**EVERYWHERE, **body}))
    return site


@pytest.mark.parametrize("own_key", [True, False], ids=["report", "notice_about_the_key"])
@pytest.mark.parametrize("kind", TIMED)
def test_it_goes_to_the_account(seller, mail, monkeypatch, kind, own_key):  # noqa: F811
    if own_key:
        give_key()
    TIMED[kind](seller, monkeypatch, SELLER)
    assert mail and {to for to, *_ in mail} == {SELLER}


def test_every_job_a_seller_can_set_up_goes_to_the_account(seller, monkeypatch):
    kinds = (operator_digest.JOB_KIND, app.file_pickup.JOB_KIND, "threeflow", "invoice", "rebate", "vatexempt")
    for kind in kinds:
        ok(seller.seller.post("/api/scheduled-jobs", json={
            "name_cn": STRANGER, "cron_expr": "0 8 * * *", "engine_kind": kind,
            "delivery_channels": ["email", STRANGER], **EVERYWHERE}))
    seen = []
    for name in ("deliver_report", "deliver_digest"):
        monkeypatch.setattr(delivery, name, lambda **k: seen.append(k["recipient_email"]) or [])
    monkeypatch.setattr(operator_digest, "send", lambda job, recipient_email=None: (
        seen.append(recipient_email) or "succeeded"))
    jobs = ms.list_scheduled_jobs(company(SELLER))
    assert {j["engine_kind"] for j in jobs} >= set(kinds)
    for job in jobs:
        assert STRANGER not in (job["delivery_channels"] or [])
        app._execute_scheduled_job(dict(ms.get_scheduled_job(job["id"]), occurrence="1"))
    assert seen and set(seen) == {SELLER}
    assert ms.get_company_account_email(company(SELLER)) == SELLER
