"""
test_fixed_test_names.py — the name of a test is the same on every day.

The evaluator pins the names of all tests (improvement/runner.py). A parametrised test without
`ids` is named after its values, so a value made from today's date gives it a new name every day.
Five such names made baseline v8 measurable on one day only. Collecting runs no test.

Network-free, no real model. Run from the project root:
    .venv/bin/python -m pytest tests/test_fixed_test_names.py -v
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

COLLECT = """
import datetime, sys
ahead = datetime.timedelta(days=int(sys.argv[1]))
real_date, real_datetime = datetime.date, datetime.datetime

class date(real_date):
    @classmethod
    def today(cls):
        return real_date.today() + ahead

class later(real_datetime):
    @classmethod
    def now(cls, tz=None):
        return real_datetime.now(tz) + ahead

    @classmethod
    def utcnow(cls):
        return real_datetime.now(datetime.timezone.utc).replace(tzinfo=None) + ahead

    @classmethod
    def today(cls):
        return real_datetime.now() + ahead

if ahead:
    datetime.date, datetime.datetime = date, later
sys.path.insert(0, ".")
import pytest
sys.exit(pytest.main(["--collect-only", "-q", "-p", "no:cacheprovider", *sys.argv[2:]]))
"""


def _names(folder, *days):
    """The names of the tests in `folder`, as they are that many days from now."""
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    runs = [subprocess.Popen([sys.executable, "-c", COLLECT, str(n), str(folder)], cwd=ROOT, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) for n in days]
    printed = [run.communicate(timeout=300)[0] for run in runs]
    assert [run.returncode for run in runs] == [0] * len(runs), "\n".join(text[-2000:] for text in printed)
    return [{line for line in text.splitlines() if "::" in line} for text in printed]


def test_no_test_is_named_after_the_date():
    today, later = _names("tests", 0, 40)
    assert len(today) > 2000 and today ^ later == set()


def test_a_name_with_a_date_would_be_seen(tmp_path):
    (tmp_path / "test_one.py").write_text(
        "from datetime import date, datetime\nimport pytest\n\n"
        "@pytest.mark.parametrize('day', [str(date.today()), datetime.now().strftime('%b %d %Y'), 'fixed'])\n"
        "def test_it(day):\n    pass\n", encoding="utf-8")
    today, later = _names(tmp_path, 0, 40)
    assert len(today) == len(later) == 3 and len(today & later) == 1
