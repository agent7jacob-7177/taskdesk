"""deploy/ scripts (tasks 890, 615, 1656): they parse, the fallback-copy forced command refuses anything but
"deploy <sha>" before it touches a file, and the first-time setup builds a schema and can run again."""
import os
import re
import shutil
import subprocess
from pathlib import Path

import conftest
import psycopg
import pytest
from psycopg import sql

from taskdesk.pg import inline_service

DEPLOY = Path(__file__).resolve().parent.parent / "deploy"
BASH = shutil.which("bash") or "/bin/bash"


@pytest.mark.parametrize("name", ["install.sh", "setup.sh", "smoke.sh", "peer-deploy.sh", "taskdesk-password"])
def test_script_parses(name):
    path = DEPLOY / name
    if path.read_text().startswith("#!/bin/bash"):
        subprocess.run([BASH, "-n", str(path)], check=True)  # noqa: S603 - fixed repo files


@pytest.mark.parametrize("command", ["", "deploy", "deploy main", "deploy abc; rm -rf ~", "deploy 1234567 extra",
                                     "shell 1234567", "deploy ../../etc"])
def test_peer_deploy_refuses_other_commands(command, tmp_path):
    env = {**os.environ, "SSH_ORIGINAL_COMMAND": command, "HOME": str(tmp_path),
           "TASKDESK_APP_DIR": str(tmp_path / "app"), "TASKDESK_CONFIG_DIR": str(tmp_path / "cfg")}
    done = subprocess.run([BASH, str(DEPLOY / "peer-deploy.sh")], env=env,  # noqa: S603 stdin=subprocess.DEVNULL,
                          capture_output=True, text=True)
    assert done.returncode == 2
    assert "usage: deploy <commit sha>" in done.stderr
    assert not (tmp_path / "cfg").exists()


def test_peers_example_shows_the_format():
    rows = [line.split() for line in (DEPLOY / "peers.example").read_text().splitlines()
            if line.strip() and not line.startswith("#")]
    assert all(len(row) == 2 and "@" in row[1] for row in rows)
    assert ["primary-host", "deploy@fallback.example"] in rows


def test_install_reads_peers_from_the_config_dir():
    install = (DEPLOY / "install.sh").read_text()
    assert "${TASKDESK_CONFIG_DIR:-$HOME/.config/taskdesk}/peers" in install
    assert '"$HERE/peers"' not in install


def test_prune_units_and_install_wiring():
    timer = (DEPLOY / "taskdesk-attach-prune.timer").read_text()
    assert "OnCalendar=Mon *-*-* 05:30" in timer and "Persistent=true" in timer and "RandomizedDelaySec=10m" in timer
    unit = (DEPLOY / "taskdesk-attach-prune.service").read_text()
    live = (DEPLOY / "taskdesk.service").read_text()
    assert "Type=oneshot" in unit and "scripts/attach_prune.py" in unit
    for line in ("WorkingDirectory=%h/.local/share/taskdesk", "TASKDESK_DSN=service=agent_db user=taskdesk_app"):
        assert line in unit and line in live
    install = (DEPLOY / "install.sh").read_text()
    assert install.count("taskdesk-attach-prune.timer") >= 3
    assert "enable -q --now taskdesk-attach-prune.timer" in install
    assert 'TASKDESK_PEER' in install.split("enable -q --now taskdesk-attach-prune.timer")[0].rsplit("enable -q", 1)[-1]


def test_install_has_no_site_defaults():
    install = (DEPLOY / "install.sh").read_text()
    assert not re.search(r"\b(?:10|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d+\.\d+", install), "no LAN address"
    assert "${TASKDESK_SRC:-$(git -C" in install, "the clone source defaults to this checkout's origin"


def _setup(*args, env=None):
    return subprocess.run([BASH, str(DEPLOY / "setup.sh"), *args], capture_output=True, text=True,  # noqa: S603
                          stdin=subprocess.DEVNULL, env={**os.environ, **(env or {})}, timeout=300)


def test_setup_dry_run_prints_the_steps_and_changes_nothing(tmp_path):
    done = _setup("--admin-dsn", "dbname=none host=/nonexistent", "--dry-run", "--seed", "/srv/site/seed",
                  "--ref", "abc1234", env={"TASKDESK_CONFIG_DIR": str(tmp_path)})
    assert done.returncode == 0, done.stderr
    out = done.stdout
    for line in ("== 1. prerequisites", "== 2. the schema (public)", "--fresh --seed /srv/site/seed",
                 "ALTER ROLE taskdesk_app LOGIN PASSWORD '...'", "scripts/set_password.py", "install.sh abc1234",
                 "dry run: nothing was changed"):
        assert line in out, line
    assert not list(tmp_path.iterdir())


def test_setup_hashes_the_app_password_on_the_client():
    text = (DEPLOY / "setup.sh").read_text()
    assert "set_app_login.py" in text and "log_statement" not in text and "PASSWORD '%s'" not in text
    assert "SCRAM-SHA-256" in text and "-ge 160000" in text, "hash by libpq; PostgreSQL 16 or later"
    assert not re.search(r"set_app_login.py[^\n]*\$pw", text), "the password is not in argv"


def test_setup_requires_the_admin_dsn():
    done = _setup("--dry-run")
    assert done.returncode == 2 and "--admin-dsn is required" in done.stderr


@pytest.mark.skipif(not shutil.which("psql"), reason="needs psql")
def test_setup_builds_a_schema_and_runs_again(tmp_path):
    schema = f"setup_{os.getpid()}"
    dsn = inline_service(conftest.get_dsn())
    with psycopg.connect(dsn, autocommit=True) as conn:
        roles = conn.execute(
            "SELECT rolsuper OR rolcreaterole FROM pg_roles WHERE rolname = current_user").fetchone()[0]
        if not roles and not conn.execute("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'taskdesk_owner') "
                                          "AND pg_has_role(current_user, 'taskdesk_owner', 'SET')").fetchone()[0]:
            pytest.skip("--fresh builds as taskdesk_owner: needs CREATEROLE, or that role and SET on it")
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            args = ["--admin-dsn", dsn, "--schema", schema, "--no-app-login", "--no-web-password", "--no-install",
                    *([] if roles else ["--skip-roles"])]
            first = _setup(*args, env={"TASKDESK_CONFIG_DIR": str(tmp_path)})
            assert first.returncode == 0, first.stdout + first.stderr
            assert "applied  000_baseline.sql" in first.stdout and "seeded   010_people_agents.sql" in first.stdout
            owner = conn.execute(sql.SQL("SELECT key FROM {}.entity_people WHERE role = 'owner'")
                                 .format(sql.Identifier(schema))).fetchone()[0]
            assert owner == "owner"
            again = _setup(*args, env={"TASKDESK_CONFIG_DIR": str(tmp_path)})
            assert again.returncode == 0, again.stdout + again.stderr
            assert "already in" in again.stdout and "skip     000_baseline.sql" in again.stdout
            assert "seeded" not in again.stdout
        finally:
            conn.execute("SET client_min_messages = warning")
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


# --- scripts/set_app_login.py (task 1682) --------------------------------------------------------------------------

def _helper():
    import importlib.util
    path = DEPLOY.parent / "scripts" / "set_app_login.py"
    spec = importlib.util.spec_from_file_location("set_app_login", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_set_app_login_refuses_a_short_password_before_it_connects(monkeypatch, capsys):
    import io
    helper = _helper()
    monkeypatch.setattr(helper.psycopg, "connect", lambda *a, **k: pytest.fail("connected"))
    assert helper.main(["dsn"], io.StringIO("short\n")) == 2
    assert helper.main([], io.StringIO("x" * 20)) == 2


def test_set_app_login_sends_only_a_scram_verifier(monkeypatch):
    """The statement it would send holds a SCRAM-SHA-256 verifier made by libpq, never the password."""
    import io
    helper = _helper()
    real = psycopg.connect(inline_service(conftest.get_dsn()), autocommit=True)
    sent = []

    class Spy:
        pgconn = real.pgconn

        def execute(self, query, *args):
            sent.append(query.as_string(real))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(helper.psycopg, "connect", lambda *a, **k: Spy())
    try:
        assert helper.main(["dsn"], io.StringIO("a plaintext secret\n")) == 0
    finally:
        real.close()
    assert len(sent) == 1
    assert sent[0].startswith('ALTER ROLE "taskdesk_app" LOGIN PASSWORD \'SCRAM-SHA-256$4096:')
    assert "plaintext" not in sent[0] and "secret" not in sent[0]


def test_install_judges_the_new_build_with_its_own_smoke(tmp_path):
    """Run from the running checkout, as a deploy is: the old smoke script would refuse the new build."""
    src, app, stubs = tmp_path / "src", tmp_path / "app", tmp_path / "bin"
    (src / "deploy").mkdir(parents=True)
    env = {**os.environ, "HOME": str(tmp_path), "PATH": f"{stubs}:{os.environ['PATH']}", "TASKDESK_APP_DIR": str(app),
           "TASKDESK_UNIT": "taskdesk-test", "TASKDESK_PORT": "1", "GIT_CONFIG_GLOBAL": os.devnull}

    def git(*args, cwd=src):
        who = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        subprocess.run(["git", *who, *args], cwd=cwd, env=env, check=True, capture_output=True)  # noqa: S603, S607

    stubs.mkdir()
    for name, body in {"uv": "", "systemctl": "", "journalctl": "", "curl": "printf 200"}.items():
        (stubs / name).write_text(f"#!/bin/sh\n{body}\n")
        (stubs / name).chmod(0o755)
    git("init", "-q", "-b", "main")
    for name in ("install.sh", "taskdesk.service"):
        shutil.copy(DEPLOY / name, src / "deploy" / name)
    (src / "deploy" / "smoke.sh").write_text("echo OLD SMOKE; exit 1\n")
    git("add", "."), git("commit", "-qm", "running build")
    git("clone", "-q", str(src), str(app), cwd=tmp_path)
    (src / "deploy" / "smoke.sh").write_text("echo NEW SMOKE\n")
    git("commit", "-qam", "new build")
    done = subprocess.run([BASH, str(app / "deploy" / "install.sh")], env=env,  # noqa: S603
                          capture_output=True, text=True)
    assert "OLD SMOKE" not in done.stdout
    assert "NEW SMOKE" in done.stdout and "DEPLOYED" in done.stdout, done.stdout + done.stderr
    assert done.returncode == 0
