"""Phase 2b: the local SQLite store of steps, runs and sync state."""
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import astuple, fields
from pathlib import Path

from .runs import Run, Step, build_run

_STEP_COLUMNS = [f.name for f in fields(Step)]
_RUN_COLUMNS = [f.name for f in fields(Run)]


def _names(columns):
    return ", ".join(f'"{c}"' for c in columns)


_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS steps ({_names(_STEP_COLUMNS)}, PRIMARY KEY (id));
CREATE INDEX IF NOT EXISTS steps_by_run ON steps (run_id);
CREATE TABLE IF NOT EXISTS runs ({_names(_RUN_COLUMNS)}, PRIMARY KEY (id));
CREATE INDEX IF NOT EXISTS runs_by_start ON runs (start);
CREATE TABLE IF NOT EXISTS state (name TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class Store:
    """Safe to share between threads: every operation opens its own connection."""

    def __init__(self, path):
        self._path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(_SCHEMA)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self._path, timeout=30)
        try:
            with db:  # commits, or rolls back on an exception
                yield db
        finally:
            db.close()

    def save_steps(self, steps):
        """Insert or update steps and rebuild the runs they belong to, in one transaction."""
        if not steps:
            return
        with self._connect() as db:
            marks = ", ".join("?" * len(_STEP_COLUMNS))
            db.executemany(
                f"INSERT OR REPLACE INTO steps ({_names(_STEP_COLUMNS)}) VALUES ({marks})",
                [astuple(step) for step in steps],
            )
            marks = ", ".join("?" * len(_RUN_COLUMNS))
            for run_id in {step.run_id for step in steps}:
                db.execute(
                    f"INSERT OR REPLACE INTO runs ({_names(_RUN_COLUMNS)}) VALUES ({marks})",
                    astuple(build_run(self._read_steps(db, run_id))),
                )

    @staticmethod
    def _read_steps(db, run_id):
        rows = db.execute(
            f"SELECT {_names(_STEP_COLUMNS)} FROM steps WHERE run_id = ? ORDER BY start, id", (run_id,)
        )
        steps = []
        for row in rows:
            values = dict(zip(_STEP_COLUMNS, row))
            values["is_root"] = bool(values["is_root"])
            steps.append(Step(**values))
        return steps

    def steps(self, run_id):
        with self._connect() as db:
            return self._read_steps(db, run_id)

    def run(self, run_id):
        with self._connect() as db:
            row = db.execute(f"SELECT {_names(_RUN_COLUMNS)} FROM runs WHERE id = ?", (run_id,)).fetchone()
        return Run(*row) if row else None

    def runs(self, since, until, environment=None, workflow=None):
        """Return the runs that started in [since, until), oldest first."""
        where, values = self._filter(since, until, environment, workflow)
        with self._connect() as db:
            rows = db.execute(
                f"SELECT {_names(_RUN_COLUMNS)} FROM runs WHERE {where} ORDER BY start, id", values
            ).fetchall()
        return [Run(*row) for row in rows]

    def models(self, since, until, environment=None, workflow=None):
        """Return calls, tokens and cost per model, most expensive first."""
        where, values = self._filter(since, until, environment, workflow)
        with self._connect() as db:
            rows = db.execute(
                f"""SELECT COALESCE(model, 'unknown'), COUNT(*), SUM(level = 'ERROR'),
                           SUM(tokens), COALESCE(SUM(cost), 0)
                    FROM steps
                    WHERE type IN ('GENERATION', 'EMBEDDING')
                      AND run_id IN (SELECT id FROM runs WHERE {where})
                    GROUP BY 1 ORDER BY 5 DESC, 1""",
                values,
            ).fetchall()
        names = ("model", "calls", "failed_calls", "tokens", "cost")
        return [dict(zip(names, row)) for row in rows]

    def filters(self):
        """Return every environment and workflow name in the store."""
        with self._connect() as db:
            return {
                column: [r[0] for r in db.execute(f"SELECT DISTINCT {column} FROM runs ORDER BY 1")]
                for column in ("environment", "workflow")
            }

    def _filter(self, since, until, environment, workflow):
        where = ["start >= ?", "start < ?"]
        values = [since, until]
        # A run that began before the first sync has steps but no root step. It did not fail.
        where.append("(end IS NOT NULL OR start >= ?)")
        values.append(self.get("complete_from", 0))
        for column, value in (("environment", environment), ("workflow", workflow)):
            if value is not None:
                where.append(f"{column} = ?")
                values.append(value)
        return " AND ".join(where), values

    def get(self, name, default=None):
        with self._connect() as db:
            row = db.execute("SELECT value FROM state WHERE name = ?", (name,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, name, value):
        with self._connect() as db:
            db.execute("INSERT OR REPLACE INTO state VALUES (?, ?)", (name, json.dumps(value)))

    def delete_runs_before(self, moment):
        return self._delete("start < ?", moment)

    def delete_user(self, user_id):
        return self._delete("user_id = ?", user_id)

    def _delete(self, where, value):
        with self._connect() as db:
            db.execute(f"DELETE FROM steps WHERE run_id IN (SELECT id FROM runs WHERE {where})", (value,))
            return db.execute(f"DELETE FROM runs WHERE {where}", (value,)).rowcount
