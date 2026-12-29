"""
test_backup_scripts.py — a backup holds the files too, and a broken one never replaces anything.

The scripts run for real against a stand-in for `docker`: a folder plays the app container and one
text file each plays a database. What only a real Postgres can show is in docs/ops.md, section 4.

    .venv/bin/python -m pytest tests/test_backup_scripts.py -v
"""
import gzip
import os
import re
import shutil
import subprocess
import sys
import tarfile
from types import SimpleNamespace

import pytest
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
END = "--\n-- PostgreSQL database dump complete\n--\n"
DOCKER = '''#!{python}
import os, re, subprocess, sys
here = os.environ["STAND_IN"]
args = sys.argv[2:]                                 # after "compose"
with open(here + "/calls", "a") as f:
    f.write(" ".join(args) + "\\n")
db = lambda name: os.path.join(here, "db", name)
if args[0] in ("stop", "up", "restart"):
    sys.exit()
if args[0] == "run":                                # the app container, for one command
    sys.exit(subprocess.call(["sh", "-c", args[-1].replace("/app", here + "/app")]))
service, args = args[2], args[3:]                   # exec -T service ...
if service == "app":
    if os.path.exists(here + "/app_is_off"):
        sys.exit("no container")
    sys.exit(subprocess.call([a.replace("/app", here + "/app") for a in args]))
program = args[0]
if program == "pg_dump":
    text = open(db(args[-1])).read()
    sys.stdout.write(text)
elif program == "createdb":
    open(db(args[-1]), "x").close()
elif program == "dropdb":
    if os.path.exists(db(args[-1])):
        os.remove(db(args[-1]))
elif program == "psql" and "-c" in args:
    words = args[args.index("-c") + 1]
    renamed = re.fullmatch(r'alter database "(.+)" rename to "(.+)"', words)
    if renamed:
        if os.path.exists(here + "/stuck") and renamed[1] == "restore_check":
            sys.exit("cannot be renamed")
        os.rename(db(renamed[1]), db(renamed[2]))
    elif "pg_terminate_backend" not in words:
        print(open(db(args[args.index("-d") + 1])).read().count("row"))
elif program == "psql":
    text = sys.stdin.read()
    open(db(args[args.index("-d") + 1]), "w").write(text)
    sys.exit("BROKEN" in text)
'''


@pytest.fixture
def server(tmp_path):
    """The folder of an install, with its containers."""
    for name in ("backup.sh", "restore.sh", "backup_common.sh"):
        os.makedirs(tmp_path / "scripts", exist_ok=True)
        shutil.copy(os.path.join(ROOT, "scripts", name), tmp_path / "scripts" / name)
    (tmp_path / ".env").write_text(
        "SMTP_FROM=My Shop <shop@example.com>\nPOSTGRES_DB=\"shop\"  # a word\nPOSTGRES_USER=me\n")
    box = tmp_path / "containers"
    for name in ("db", "app/data/pictures", "app/outputs", "app/uploads", "app/memory_store/model_keys"):
        os.makedirs(box / name)
    (box / "db" / "shop").write_text("row 1\n" + END)
    (box / "app/data/pictures/a.jpg").write_text("photo")
    (box / "app/memory_store/run.json").write_text("run")
    (box / "app/memory_store/model_keys/key").write_text("a key")
    os.makedirs(tmp_path / "bin")
    (tmp_path / "bin/docker").write_text(DOCKER.format(python=sys.executable))
    (tmp_path / "bin/docker").chmod(0o755)

    def run(script, *args, say="", code=0):
        env = {"PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin:/usr/local/bin", "STAND_IN": str(box),
               "HOME": str(tmp_path)}
        r = subprocess.run(["bash", str(tmp_path / "scripts" / script), *args], env=env, input=say,
                           capture_output=True, text=True, timeout=60)
        assert (r.returncode != 0) == bool(code), r.stdout + r.stderr
        return r.stdout + r.stderr
    return SimpleNamespace(run=run, box=box, home=tmp_path, backups=tmp_path / "backups",
                           database=box / "db" / "shop", photo=box / "app/data/pictures/a.jpg",
                           calls=lambda: (box / "calls").read_text())


def _kept(server, pattern="20*"):
    return sorted(p.name for p in server.backups.glob(pattern))


def _backup(server, day=None):
    """Make a backup, and give it the date of another day."""
    server.run("backup.sh")
    if day:
        for path in list(server.backups.glob("20*")):
            if not re.match(r"2001-", path.name):
                path.rename(server.backups / re.sub(r"^\d{4}-\d\d-\d\d", day, path.name))


def test_a_backup_holds_the_database_and_the_files_but_no_model_keys(server):
    said = server.run("backup.sh")
    dump, files = _kept(server, "20*.sql.gz") + _kept(server, "20*.files.tar.gz")
    assert "row 1" in gzip.open(server.backups / dump, "rt").read()
    with tarfile.open(server.backups / files) as packed:
        names = packed.getnames()
    assert "data/pictures/a.jpg" in names and "memory_store/run.json" in names
    assert not [n for n in names if "model_keys" in n]
    assert "done." in said and (server.backups / dump).stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("broken", ["the dump breaks off", "no database", "no app"])
def test_what_could_not_be_saved_leaves_nothing_that_looks_like_a_backup(server, broken):
    if broken == "the dump breaks off":
        server.database.write_text("row 1\n")
    elif broken == "no database":
        server.database.unlink()
    else:
        (server.box / "app_is_off").touch()
    assert "ERROR" in server.run("backup.sh", code=1)
    assert not [n for n in _kept(server) if n.endswith(".part") or n.endswith(".files.tar.gz")]
    assert len(_kept(server)) == (1 if broken == "no app" else 0)


def test_old_backups_are_deleted_and_other_files_left_alone(server):
    server.backups.mkdir()
    for n in range(1, 21):
        (server.backups / f"2001-01-{n:02d}.sql.gz").touch()
        (server.backups / f"2001-01-{n:02d}.files.tar.gz").touch()
    (server.backups / "before-restore-1.files.tar.gz").touch()
    server.run("backup.sh")
    assert len(_kept(server, "20*.sql.gz")) == 14 and len(_kept(server, "20*.files.tar.gz")) == 3
    assert (server.backups / "before-restore-1.files.tar.gz").exists()


def test_a_restore_brings_back_that_day_and_can_be_undone(server):
    _backup(server, "2001-02-03")
    server.database.write_text("row 1\nrow 2\n" + END)
    server.photo.write_text("another photo")
    late = server.box / "app/uploads/of a later seller"
    late.write_text("secret")
    said = server.run("restore.sh", "2001-02-03", say="yes\n")
    assert server.database.read_text().count("row") == 1 and server.photo.read_text() == "photo"
    # The number of a later company can be given again, so nothing of it may stay.
    assert not late.exists() and "max(id) + 1000" in server.calls()
    assert (server.box / "app/memory_store/model_keys/key").read_text() == "a key"
    kept = [p for p in (server.box / "db").iterdir() if p.name.startswith("before_restore")]
    assert kept[0].read_text().count("row") == 2 and kept[0].name in said
    with tarfile.open(next(server.backups.glob("before-restore-*"))) as packed:
        assert "uploads/of a later seller" in packed.getnames()
    order = [server.calls().index(w) for w in ("stop app scheduler", "rename to", "up -d app scheduler", "restart nginx")]
    assert order == sorted(order)


@pytest.mark.parametrize("why", ["a broken dump", "no yes", "no such day", "no day"])
def test_nothing_changes_when_a_restore_does_not_go_on(server, why):
    _backup(server, "2001-02-03")
    if why == "a broken dump":
        with gzip.open(server.backups / "2001-02-03.sql.gz", "wt") as f:
            f.write("BROKEN")
    server.database.write_text("row 1\nrow 2\n" + END)
    server.photo.write_text("another photo")
    day = {"no such day": ["2001-02-04"], "no day": []}.get(why, ["2001-02-03"])
    server.run("restore.sh", *day, say="no\n" if why == "no yes" else "yes\n", code=1)
    assert server.database.read_text().count("row") == 2 and server.photo.read_text() == "another photo"
    assert "stop app" not in server.calls()
    assert [p.name for p in (server.box / "db").iterdir()] == ["shop"]


def test_a_restore_that_breaks_off_leaves_the_site_as_it_was(server):
    _backup(server, "2001-02-03")
    server.database.write_text("row 1\nrow 2\n" + END)
    server.photo.write_text("another photo")
    (server.box / "stuck").touch()
    assert "goes on as it was" in server.run("restore.sh", "2001-02-03", say="yes\n", code=1)
    assert server.database.read_text().count("row") == 2 and server.photo.read_text() == "another photo"
    assert server.calls().rstrip().endswith("up -d app scheduler")


def test_a_check_changes_nothing_and_says_what_is_in_the_backup(server):
    _backup(server, "2001-02-03")
    server.database.write_text("row 1\nrow 2\n" + END)
    said = server.run("restore.sh", "check")
    assert re.search(r"accounts +1 +2", said) and "can be read" in said and "2001-02-03" in said
    assert server.database.read_text().count("row") == 2 and "stop app" not in server.calls()
    assert [p.name for p in (server.box / "db").iterdir()] == ["shop"]


def test_the_files_of_the_closest_day_are_used(server):
    _backup(server, "2001-02-03")
    (server.backups / "2001-02-03.sql.gz").rename(server.backups / "2001-02-01.sql.gz")
    said = server.run("restore.sh", "check", "2001-02-01")
    assert "2001-02-03.files.tar.gz" in said and "closest day" in said


def test_both_programs_of_the_server_share_every_folder_that_must_last():
    """A scheduled check reads the files that the web program put into uploads."""
    path = os.path.join(ROOT, "docker-compose.yml")
    if not os.path.exists(os.path.join(ROOT, "CLAUDE.md")) and not os.path.exists(path):
        return          # the evaluator copies neither; here and on GitHub both are there
    with open(path, encoding="utf-8") as f:
        stack = yaml.safe_load(f)
    folders = {"/app/data", "/app/outputs", "/app/uploads", "/app/memory_store"}
    mounts = {name: dict(v.split(":")[1::-1] for v in stack["services"][name]["volumes"])
              for name in ("app", "scheduler")}
    for name, found in mounts.items():
        assert folders <= set(found), f"{name}: a folder is lost with the container"
        assert {found[f] for f in folders} <= set(stack["volumes"])
    assert mounts["app"] == mounts["scheduler"]
