"""Paperclip badge on board cards, list rows and the task panel header (task 996)."""
import re

import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from taskdesk import deps
from taskdesk.app import create_app
from taskdesk.config import Settings
from taskdesk.db import Database


@pytest.fixture
def data(db, schema, test_dsn):
    database = Database(Settings(dsn=test_dsn, schema=schema, actor="owner"))
    yield database
    database.close()


@pytest.fixture
def client(data, tmp_path, monkeypatch):
    monkeypatch.setenv("TASKDESK_CONFIG_DIR", str(tmp_path))
    app = create_app()
    app.state.db = data
    app.dependency_overrides[deps.require_login] = lambda: "owner"
    return TestClient(app)


@pytest.fixture
def task(data):
    return data.create({"title": "badge me", "assignee": "worker"})


def attach(db, task, review=False, removed=False):
    cols = {"task_id": task, "kind": "url", "title": "x", "ref": "https://example.com/", "added_by": "beta",
            "review": review}
    if removed:
        cols["removed_at"] = sql.SQL("now()")
    names = sql.SQL(", ").join(map(sql.Identifier, cols))
    values = sql.SQL(", ").join(v if isinstance(v, sql.Composable) else sql.Placeholder() for v in cols.values())
    db.execute(sql.SQL("INSERT INTO agent_task_attachments ({}) VALUES ({})").format(names, values),
               [v for v in cols.values() if not isinstance(v, sql.Composable)])


def badges(html):
    return re.findall(r'<span class="(clip[^"]*)" title="([^"]*)" aria-label="([^"]*)">', html)


PAGES = ["/board/columns", "/list?state=all", "/task/{id}"]


@pytest.mark.parametrize("page", PAGES)
def test_absent_at_zero(client, task, page):
    assert badges(client.get(page.format(id=task)).text) == []


@pytest.mark.parametrize("page", PAGES)
def test_count_and_no_amber_without_review(client, db, task, page):
    attach(db, task)
    attach(db, task)
    found = badges(client.get(page.format(id=task)).text)
    assert found == [("clip", "2 attachments", "2 attachments")]


@pytest.mark.parametrize("page", PAGES)
def test_amber_class_and_label_with_review(client, db, task, page):
    attach(db, task, review=True)
    attach(db, task)
    attach(db, task)
    found = badges(client.get(page.format(id=task)).text)
    assert found == [("clip review", "3 attachments, 1 for review", "3 attachments, 1 for review")]


def test_singular_label(client, db, task):
    attach(db, task, review=True)
    assert badges(client.get("/board/columns").text)[0][1] == "1 attachment, 1 for review"


@pytest.mark.parametrize("page", PAGES)
def test_removed_rows_not_counted(client, db, task, page):
    attach(db, task, removed=True)
    attach(db, task, review=True, removed=True)
    assert badges(client.get(page.format(id=task)).text) == []
    attach(db, task)
    assert badges(client.get(page.format(id=task)).text) == [("clip", "1 attachment", "1 attachment")]
