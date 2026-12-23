"""036_project_repos_sponsors.sql (task 2150): project repos, one primary, repo format, sponsors, re-apply."""
import psycopg
import pytest

from tests.conftest import SQL_DIR

MIGRATION = (SQL_DIR / "036_project_repos_sponsors.sql").read_text()


@pytest.fixture
def project(db):
    db.execute("INSERT INTO agent_projects (key, name) VALUES ('p1', 'P1')")
    return "p1"


def add(db, project, repo, primary=False):
    db.execute("INSERT INTO agent_project_repos (project, repo, is_primary) VALUES (%s, %s, %s)",
               (project, repo, primary))


def test_two_repos_on_one_project(db, project):
    add(db, project, "example/one", True)
    add(db, project, "example/two")
    rows = db.execute("SELECT repo, is_primary FROM agent_project_repos WHERE project = %s ORDER BY repo",
                      (project,)).fetchall()
    assert rows == [{"repo": "example/one", "is_primary": True}, {"repo": "example/two", "is_primary": False}]


def test_second_primary_is_refused(db, project):
    add(db, project, "example/one", True)
    with pytest.raises(psycopg.errors.UniqueViolation):
        add(db, project, "example/two", True)


def test_primary_is_per_project(db, project):
    db.execute("INSERT INTO agent_projects (key, name) VALUES ('p2', 'P2')")
    add(db, project, "example/one", True)
    add(db, "p2", "example/one", True)


@pytest.mark.parametrize("bad", ["noslash", "a/b/c", "/name", "owner/", "own er/name", "", "owner/na me"])
def test_bad_repo_format_is_refused(db, project, bad):
    with pytest.raises(psycopg.errors.CheckViolation):
        add(db, project, bad)


def test_duplicate_repo_and_unknown_project_are_refused(db, project):
    add(db, project, "example/one")
    with pytest.raises(psycopg.errors.UniqueViolation):
        add(db, project, "example/one")
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        add(db, "missing", "example/one")


def test_sponsors(db, project):
    owner = db.execute("SELECT key FROM entity_people WHERE role = 'owner'").fetchone()["key"]
    db.execute("INSERT INTO agent_project_sponsors (project, person) VALUES (%s, %s)", (project, owner))
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute("INSERT INTO agent_project_sponsors (project, person) VALUES (%s, %s)", (project, owner))
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        db.execute("INSERT INTO agent_project_sponsors (project, person) VALUES (%s, 'nobody')", (project,))


def test_agent_projects_repo_is_unchanged(db):
    db.execute("INSERT INTO agent_projects (key, name, repo) VALUES ('p3', 'P3', 'example/old')")
    assert db.execute("SELECT repo FROM agent_projects WHERE key = 'p3'").fetchone()["repo"] == "example/old"


def test_migration_applies_twice(db, project):
    add(db, project, "example/one", True)
    db.execute(MIGRATION)
    assert db.execute("SELECT count(*) AS n FROM agent_project_repos").fetchone()["n"] == 1
