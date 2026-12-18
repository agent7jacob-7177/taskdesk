"""Data layer for project notes, task comments and project edits (phase 6).

Reuses the connection pool from the existing Database object.
"""
from psycopg.errors import CheckViolation, NoDataFound
from psycopg.types.json import Jsonb

from taskdesk.db import Database

# Every thread row, with two links from SQL 014 (agent questions): ``asker`` is who asked the question an
# answer note replies to; ``answer_*`` is the first answer to an agent question (kind 'ask').
_NOTE_SELECT = (
    "SELECT n.*, q.created_by AS asker, a.id AS answer_id, a.body AS answer_body, a.created_by AS answer_by,"
    " a.created_at AS answer_at"
    " FROM agent_notes n LEFT JOIN agent_notes q ON q.id = n.reply_to"
    " LEFT JOIN LATERAL (SELECT id, body, created_by, created_at FROM agent_notes x"
    "                    WHERE x.reply_to = n.id ORDER BY x.id LIMIT 1) a ON true "
)
# Open agent questions come first in the open list, then everything else oldest first.
_OPEN_ORDER = "ORDER BY (n.kind = 'ask' AND n.state = 'question') DESC, n.created_at, n.id"


class NotesStore:
    def __init__(self, db: Database, actor: str):
        self._db = db
        self.actor = actor

    # -- reads -----------------------------------------------------------------

    def project(self, key: str) -> dict | None:
        with self._db.pool.connection() as conn:
            row = conn.execute(
                "SELECT key, name, repo, status, description, created_at, updated_at "
                "FROM agent_projects WHERE key = %s", (key,)
            ).fetchone()
            return dict(row) if row else None

    def thread(self, *, project: str | None = None, task_id: int | None = None) -> dict:
        if (project is None) == (task_id is None):
            raise ValueError("exactly one of project or task_id must be given")

        # Collect all task_ids referenced across all notes (open + tray) for one query.
        all_ids: list[int] = []

        with self._db.pool.connection() as conn:
            # Open notes: state in ('open','question'), ordered by created_at, id.
            if project is not None:
                open_rows = conn.execute(
                    _NOTE_SELECT + "WHERE n.project = %s AND n.task_id IS NULL AND n.state IN ('open','question') "
                    + _OPEN_ORDER,
                    (project,),
                ).fetchall()
            else:
                open_rows = conn.execute(
                    _NOTE_SELECT + "WHERE n.task_id = %s AND n.state IN ('open','question') " + _OPEN_ORDER,
                    (task_id,),
                ).fetchall()
            for r in open_rows:
                all_ids.extend(r["task_ids"] or [])

            # Tray notes: state 'ingested', ordered by ingested_at DESC, id DESC.
            if project is not None:
                tray_rows = conn.execute(
                    _NOTE_SELECT + "WHERE n.project = %s AND n.task_id IS NULL AND n.state = 'ingested' "
                    "ORDER BY n.ingested_at DESC, n.id DESC",
                    (project,),
                ).fetchall()
            else:
                tray_rows = conn.execute(
                    _NOTE_SELECT + "WHERE n.task_id = %s AND n.state = 'ingested' "
                    "ORDER BY n.ingested_at DESC, n.id DESC",
                    (task_id,),
                ).fetchall()
            for r in tray_rows:
                all_ids.extend(r["task_ids"] or [])

            # One query for all referenced tasks, in task_ids order; missing ids dropped.
            task_map: dict[int, dict] = {}
            if all_ids:
                unique_ids = sorted(set(all_ids), key=lambda x: all_ids.index(x))
                for t in conn.execute(
                    "SELECT id, title, state FROM agent_task_dash WHERE id = ANY(%s)",
                    (unique_ids,),
                ).fetchall():
                    task_map[t["id"]] = {"id": t["id"], "title": t["title"], "state": t["state"]}

        def _build(notes):
            result = []
            for n in notes:
                note = dict(n)
                note["tasks"] = [
                    task_map[tid] for tid in (n["task_ids"] or []) if tid in task_map
                ]
                result.append(note)
            return result

        return {
            "open": _build(open_rows),
            "tray": _build(tray_rows),
        }

    def note(self, note_id: int) -> dict | None:
        with self._db.pool.connection() as conn:
            row = conn.execute(
                "SELECT * FROM agent_notes WHERE id = %s", (note_id,)
            ).fetchone()
            return dict(row) if row else None

    def open_questions(self, project: str) -> int:
        """How many agent questions on the project itself (not its tasks) wait for an answer."""
        with self._db.pool.connection() as conn:
            return conn.execute(
                "SELECT count(*) AS n FROM agent_notes "
                "WHERE project = %s AND task_id IS NULL AND kind = 'ask' AND state = 'question'",
                (project,),
            ).fetchone()["n"]

    # -- writes ----------------------------------------------------------------

    def project_edit(self, key: str, changes: dict, expected_updated_at: str | None) -> str:
        with self._db.pool.connection() as conn:
            return conn.execute(
                "SELECT project_edit(%s, %s, %s, %s::timestamptz) AS result",
                (key, self.actor, Jsonb(changes), expected_updated_at),
            ).fetchone()["result"]

    def add(self, body: str, *, project: str | None = None, task_id: int | None = None) -> int:
        try:
            with self._db.pool.connection() as conn:
                row = conn.execute(
                    "SELECT note_add(p_actor => %s, p_body => %s, p_project => %s, p_task_id => %s::bigint) AS result",
                    (self.actor, body, project, task_id),
                ).fetchone()
                return row["result"]
        except CheckViolation as exc:
            raise ValueError(exc.diag.message_primary) from exc

    def edit(self, note_id: int, body: str) -> str:
        with self._db.pool.connection() as conn:
            return conn.execute(
                "SELECT note_edit(%s, %s, %s) AS result",
                (note_id, self.actor, body),
            ).fetchone()["result"]

    def delete(self, note_id: int) -> str:
        with self._db.pool.connection() as conn:
            return conn.execute(
                "SELECT note_delete(%s, %s) AS result",
                (note_id, self.actor),
            ).fetchone()["result"]

    def restore(self, note_id: int) -> str:
        with self._db.pool.connection() as conn:
            return conn.execute(
                "SELECT note_restore(%s, %s) AS result",
                (note_id, self.actor),
            ).fetchone()["result"]

    def answer(self, note_id: int, body: str) -> int:
        """Answer an agent question (note_answer): returns the id of the new answer note.
        Raises ValueError("invalid:body" | "not_question" | "not_found")."""
        try:
            with self._db.pool.connection() as conn:
                return conn.execute(
                    "SELECT note_answer(%s, %s, %s) AS result", (note_id, self.actor, body)
                ).fetchone()["result"]
        except (CheckViolation, NoDataFound) as exc:
            raise ValueError(exc.diag.message_primary) from exc
