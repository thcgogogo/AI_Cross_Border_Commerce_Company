"""
test_backup_told.py — the owner of a server learns that the nightly backup did not work.

backup.sh leaves the time of a good backup beside the other files of the app, restore.sh the day it
brought back. /owner shows that time, and one email is sent when it is too long ago. The scripts run
against the stand-in for Docker of test_backup_scripts.py.

    .venv/bin/python -m pytest tests/test_backup_told.py -v
"""
import os
import tarfile
from datetime import datetime, timedelta

import pytest

from agent_team import owner_watch
from tests.test_access import OWNER, ask, owner, seller  # noqa: F401
from tests.test_account_mail import post  # noqa: F401
from tests.test_backup_scripts import _backup, server  # noqa: F401
from tests.test_owner_watch import HOUR, healthy, look  # noqa: F401
from tests.test_usage_records import site  # noqa: F401

TOLD = "There has been no good backup of the site for too long."


def left(server):  # noqa: F811
    return (server.box / "app/memory_store/last_backup").read_text().strip()


def mark(at):
    os.makedirs(os.environ["MEMORY_DIR"], exist_ok=True)
    with open(os.path.join(os.environ["MEMORY_DIR"], "last_backup"), "w", encoding="ascii") as f:
        f.write(at if isinstance(at, str) else at.strftime("%Y-%m-%dT%H:%M:%SZ\n"))


@pytest.fixture
def on_a_server(monkeypatch):
    monkeypatch.setattr(owner_watch.config, "is_production", lambda: True)


# ---- the scripts ---------------------------------------------------------------------------------

def test_a_good_backup_leaves_its_time_and_the_copy_does_not_hold_it(server):  # noqa: F811
    server.run("backup.sh")
    first = datetime.strptime(left(server), "%Y-%m-%dT%H:%M:%SZ")
    assert abs(datetime.utcnow() - first) < timedelta(minutes=5)
    server.run("backup.sh")                                 # the mark is there by now
    with tarfile.open(next(server.backups.glob("20*.files.tar.gz"))) as packed:
        assert "memory_store/run.json" in packed.getnames()
        assert "memory_store/last_backup" not in packed.getnames()


@pytest.mark.parametrize("broken", ["the database", "the copy elsewhere"])
def test_a_backup_that_did_not_work_leaves_the_old_time(server, broken):  # noqa: F811
    (server.box / "app/memory_store/last_backup").write_text("2001-01-01T00:00:00Z\n")
    if broken == "the database":
        server.database.write_text("row 1\n")
    else:
        with open(server.home / ".env", "a", encoding="utf-8") as env:
            env.write("BACKUP_REMOTE=there:shop\n")
        (server.home / "bin/rclone").write_text("#!/bin/sh\nexit 1\n")
        (server.home / "bin/rclone").chmod(0o755)
    server.run("backup.sh", code=1)
    assert left(server) == "2001-01-01T00:00:00Z"


@pytest.mark.parametrize("files", [True, False], ids=["with its files", "only the database"])
def test_after_a_restore_the_time_is_the_day_that_was_brought_back(server, files):  # noqa: F811
    _backup(server, "2001-02-03")
    if not files:
        (server.backups / "2001-02-03.files.tar.gz").unlink()
    server.run("restore.sh", "2001-02-03", say="yes\n")
    assert left(server) == "2001-02-03T00:00:00Z"


# ---- /owner and the email ------------------------------------------------------------------------

def backup_on_the_page(owner):  # noqa: F811
    return ask(owner, "GET", "/api/owner/problems")["health"].get("backup")


def test_nothing_is_said_on_a_computer_of_ones_own(owner, look):  # noqa: F811
    mark(datetime(2001, 1, 1))
    assert backup_on_the_page(owner) is None and look(6) == []


def test_a_site_that_never_made_one_is_told_on_the_page_only(owner, look, on_a_server):  # noqa: F811
    shown = backup_on_the_page(owner)
    assert shown["ok"] is None and "None has been made yet" in shown["text"]
    assert look(6) == [] and look(60 * 24 * 8) == []


@pytest.mark.parametrize("text", ["", "yesterday", "2001-01-01"])
def test_a_time_that_cannot_be_read_is_not_a_fault(owner, on_a_server, text):  # noqa: F811
    mark(text)
    assert backup_on_the_page(owner)["ok"] is None


def test_the_owner_gets_one_email_when_the_last_one_is_too_old(owner, look, on_a_server):  # noqa: F811
    mark(look.begin)
    assert backup_on_the_page(owner)["ok"] is True
    assert look(35 * 60) == []
    mails = look(37 * 60)
    assert len(mails) == 1 and TOLD in str(mails[0])
    assert len(look(39 * 60)) == 1                          # not every hour
    mark(look.begin + 40 * HOUR)
    assert len(look(41 * 60)) == 1                          # it works again
    mark(datetime.utcnow() - 40 * HOUR)
    shown = backup_on_the_page(owner)
    assert shown["ok"] is False and shown["at"]


def test_how_long_is_too_long_can_be_set(owner, on_a_server, monkeypatch):  # noqa: F811
    mark(datetime.utcnow() - 5 * 24 * HOUR)
    monkeypatch.setenv("BACKUP_LATE_HOURS", "200")
    assert backup_on_the_page(owner)["ok"] is True
