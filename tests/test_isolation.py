"""The test suite's sandbox (see conftest.py): no developer .env, no real keys, and
no writes into the checkout's data/, memory_store/, uploads/ or outputs/."""
import os

import app
import conftest
from agent_team import config, db, metrics_store


def _inside(path, root):
    path, root = os.path.realpath(path), os.path.realpath(root)
    return os.path.commonpath([path, root]) == root


def test_load_env_is_a_noop_under_skip_dotenv():
    # The checkout may hold a real .env; under SKIP_DOTENV nothing from it loads.
    assert os.environ.get("SKIP_DOTENV") == "1"
    before = dict(os.environ)
    assert config.load_env() is False
    assert dict(os.environ) == before


def test_load_env_reads_the_project_env_file_when_allowed(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("TANGENT_ISOLATION_PROBE=from-file\n")
    monkeypatch.setattr(config, "PROJECT_ROOT", str(tmp_path))
    monkeypatch.delenv("SKIP_DOTENV")
    monkeypatch.setenv("TANGENT_ISOLATION_PROBE", "from-shell")
    try:
        assert config.load_env() is True
        # override=True: the file wins over a stale shell value.
        assert os.environ["TANGENT_ISOLATION_PROBE"] == "from-file"
    finally:
        monkeypatch.setenv("SKIP_DOTENV", "1")


def test_data_path_follows_env_else_project_default(tmp_path, monkeypatch):
    monkeypatch.delenv("ISOLATION_PROBE_DIR", raising=False)
    assert config.data_path("ISOLATION_PROBE_DIR", "data") == os.path.join(
        config.PROJECT_ROOT, "data")
    monkeypatch.setenv("ISOLATION_PROBE_DIR", str(tmp_path / "elsewhere"))
    assert config.data_path("ISOLATION_PROBE_DIR", "data") == str(tmp_path / "elsewhere")


def test_app_state_lives_in_the_sandbox():
    root = conftest.SANDBOX_ROOT
    for path in (app.UPLOAD_DIR, app.MEMORY_DIR, app.OUTPUT_DIR,
                 metrics_store.DATA_DIR, metrics_store.UPLOADS_DIR,
                 metrics_store.REPORTS_DIR, db.default_db_path(),
                 app.MODEL_OVERRIDES_PATH):
        assert _inside(path, root), path
        assert not _inside(path, os.path.join(conftest.REPO_ROOT, "data")), path
    assert app.app.secret_key == "test-only-secret-key"


def test_no_provider_key_or_endpoint_reaches_the_suite():
    for provider in config.PROVIDERS.values():
        key = provider.get("env_key")
        if key:
            assert conftest.scrubbed(key), key
            assert key not in os.environ, key
            base = key[:-len("_API_KEY")] + "_BASE_URL" if key.endswith("_API_KEY") else ""
            if base:
                assert base not in os.environ, base
    for name in ("DATABASE_URL", "COMPANY_BRAIN_DB", "SMTP_HOST", "SMTP_PASS",
                 "ALIYUN_SMS_ACCESS_KEY_SECRET", "FERNET_KEYS", "TEAM_MODEL_PRESET"):
        assert name not in os.environ, name


def test_repo_state_diff_reports_created_changed_and_deleted(tmp_path):
    for top in conftest.REPO_STATE_DIRS:
        (tmp_path / top).mkdir()
    (tmp_path / "data" / "keep.db").write_text("x")
    (tmp_path / "outputs" / "gone.pdf").write_text("x")
    before = conftest.snapshot_repo_state(str(tmp_path))
    assert conftest.diff_repo_state(before, conftest.snapshot_repo_state(str(tmp_path))) == []

    (tmp_path / "memory_store" / "new.json").write_text("{}")
    (tmp_path / "data" / "keep.db").write_text("changed")
    (tmp_path / "outputs" / "gone.pdf").unlink()
    changed = conftest.diff_repo_state(before, conftest.snapshot_repo_state(str(tmp_path)))
    assert changed == sorted([os.path.join("data", "keep.db"),
                              os.path.join("memory_store", "new.json"),
                              os.path.join("outputs", "gone.pdf")])
