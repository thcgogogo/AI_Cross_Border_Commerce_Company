"""Shared pytest configuration: the suite runs in a sandbox.

1. Sandbox — set up BEFORE ``import app``, because the app reads all of this at
   import time:
   - ``SKIP_DOTENV=1`` makes ``config.load_env()`` a no-op, so the real provider
     keys, SMTP/SMS credentials and deployment knobs in a developer's ``.env`` can
     never reach a test (not at boot, not on the per-request re-loads).
   - Every env var the app reads for model keys, provider endpoints, delivery,
     payments-era caps or deployment is removed (a shell profile can export them
     too), so each test starts from the code defaults and sets what it needs.
   - ``DATA_DIR`` / ``UPLOAD_DIR`` / ``OUTPUT_DIR`` / ``MEMORY_DIR`` point into one
     temp root: the default SQLite DB, uploads, PDFs, attachments, job memories and
     model overrides all live there, never in the checkout.
   - ``SECRET_KEY`` is fixed, so importing the app never writes a secret file.
2. At session end the checkout's own ``data/``, ``memory_store/``, ``uploads/`` and
   ``outputs/`` must be unchanged — a file the suite created, changed or deleted
   there fails the run (``tests/test_isolation.py`` covers the pieces).
3. The rate limiter (flask-limiter) is ON by default in the app, but the suite fires
   many auth/run requests from one client and is not exercising limits. So we let it
   construct in its on-by-default state (``init_app`` runs to completion, registering
   its ``before_request`` hook and a ``memory://`` storage backend before any request)
   and then flip ``enabled = False``. Setting ``RATELIMIT_ENABLED=0`` before import
   instead would make ``init_app`` skip both, and the dedicated rate-limit test could
   not re-arm it (Flask forbids a new ``before_request`` once a request was served).
   That test just sets ``enabled = True``. An explicit ``RATELIMIT_ENABLED`` wins.
"""
import os
import shutil
import tempfile

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO_STATE_DIRS = ("data", "memory_store", "uploads", "outputs")

# Env vars removed before the app is imported. Exact names, then families.
_SCRUB_EXACT = frozenset({
    "ACCOUNT_DAILY_CAP_YUAN", "ADMIN_ALERT_WEBHOOK", "ADMIN_EMAILS",
    "ANALYTICS_IP_SALT", "APP_BASE_URL", "APP_ENV", "APP_TIMEZONE",
    "AUDIT_MODEL", "BACKUP_REMOTE", "COMPANY_BRAIN_DB", "DATABASE_URL",
    "EXTRACTION_MODEL", "FERNET_KEY", "FERNET_KEYS", "FLASK_ENV",
    "FLASK_SECRET_KEY", "ISSUES_URL", "PAYMENT_MOCK_SECRET", "PHONE_VERIFICATION",
    "PORT", "REPORT_QUOTA_ENABLED", "RUN_SCHEDULER", "SENTRY_DSN",
    "SIGNUP_ALLOWED_EMAILS", "SMS_PROVIDER", "TEAM_MODEL_PRESET", "TRUST_PROXY",
})
_SCRUB_PREFIXES = (
    "ALIPAY_", "ALIYUN_SMS_", "ANTHROPIC_", "CASH_POSITION_", "DEVICE_DAILY_",
    "DOMESTIC_", "EVOLVER_", "FUSION_", "LOCAL_", "MI_", "PLATFORM_", "PRODUCT_",
    "RATELIMIT_STORAGE", "SMTP_", "SUB_", "SUPPORT_", "TANGENT_", "WECHATPAY_",
)
_SCRUB_SUFFIXES = ("_API_KEY", "_BASE_URL", "_RATE_LIMIT")


def scrubbed(name):
    """True if `name` is an env var the sandbox removes before importing the app."""
    return (name in _SCRUB_EXACT or name.startswith(_SCRUB_PREFIXES)
            or name.endswith(_SCRUB_SUFFIXES))


def snapshot_repo_state(root=REPO_ROOT):
    """{path relative to root: (size, mtime_ns)} for every file under the checkout's
    state folders (data/, memory_store/, uploads/, outputs/)."""
    out = {}
    for top in REPO_STATE_DIRS:
        for dirpath, _dirs, files in os.walk(os.path.join(root, top)):
            for fn in files:
                path = os.path.join(dirpath, fn)
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                out[os.path.relpath(path, root)] = (st.st_size, st.st_mtime_ns)
    return out


def diff_repo_state(before, after):
    """Sorted paths that were created, changed or deleted between two snapshots."""
    return sorted(p for p in set(before) | set(after) if before.get(p) != after.get(p))


for _name in list(os.environ):
    if scrubbed(_name):
        del os.environ[_name]

SANDBOX_ROOT = tempfile.mkdtemp(prefix="tangent-tests-")
os.environ.update({
    "SKIP_DOTENV": "1",
    "SECRET_KEY": "test-only-secret-key",
    "DATA_DIR": os.path.join(SANDBOX_ROOT, "data"),
    "UPLOAD_DIR": os.path.join(SANDBOX_ROOT, "uploads"),
    "OUTPUT_DIR": os.path.join(SANDBOX_ROOT, "outputs"),
    "MEMORY_DIR": os.path.join(SANDBOX_ROOT, "memory_store"),
})
os.environ.setdefault("RATELIMIT_ENABLED", "1")

_REPO_STATE_BEFORE = snapshot_repo_state()

import app  # noqa: E402 — imported after the sandbox env above

app.limiter.enabled = False


def pytest_sessionfinish(session, exitstatus):
    """Fail the run if the suite touched the checkout's own state folders, then
    remove the sandbox."""
    changed = diff_repo_state(_REPO_STATE_BEFORE, snapshot_repo_state())
    shutil.rmtree(SANDBOX_ROOT, ignore_errors=True)
    if not changed:
        return
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    lines = ["The test run changed files in the checkout's state folders "
             "(tests must write only under their sandbox / tmp_path):"]
    lines += ["  " + p for p in changed[:30]]
    if len(changed) > 30:
        lines.append("  … and %d more" % (len(changed) - 30))
    lines.append("(A dev server running against this checkout at the same time "
                 "would also show up here.)")
    if reporter is not None:
        reporter.write_line("")
        for line in lines:
            reporter.write_line(line, red=True)
    else:
        print("\n".join(lines))
    session.exitstatus = pytest.ExitCode.TESTS_FAILED
