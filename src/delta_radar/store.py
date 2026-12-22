"""The local SQLite database: papers, runs, cards, history and model usage.

Times are UTC ISO 8601 text, always in one format so that text order is time order.
Lists are JSON text. A StoreError message holds the database path: never return it
from an MCP tool.
"""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Self

from pydantic import BaseModel

# Index 0 is version 1. One SQL statement per string. Never edit a released version: add one.
MIGRATIONS: tuple[tuple[str, ...], ...] = (
    (
        """CREATE TABLE papers (id TEXT PRIMARY KEY, version INTEGER NOT NULL DEFAULT 1,
          source TEXT NOT NULL, title TEXT NOT NULL, abstract TEXT NOT NULL,
          authors TEXT NOT NULL DEFAULT '[]', categories TEXT NOT NULL DEFAULT '[]',
          published TEXT NOT NULL, code_url TEXT, fetched_at TEXT NOT NULL)""",
        """CREATE TABLE embeddings (
          paper_id TEXT NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
          model TEXT NOT NULL, vector BLOB NOT NULL, PRIMARY KEY (paper_id, model))""",
        """CREATE TABLE sentences (
          paper_id TEXT NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
          sid TEXT NOT NULL, section TEXT NOT NULL, text TEXT NOT NULL,
          PRIMARY KEY (paper_id, sid))""",
        """CREATE TABLE runs (run_id TEXT PRIMARY KEY,
          kind TEXT NOT NULL CHECK (kind IN ('radar','search','ask')),
          run_mode TEXT NOT NULL CHECK (run_mode IN ('key','agent','basic')),
          profile TEXT, step TEXT NOT NULL,
          shortlist_json TEXT NOT NULL DEFAULT '[]', picks_json TEXT NOT NULL DEFAULT '[]',
          created_at TEXT NOT NULL, expires_at TEXT, host_app TEXT, host_version TEXT,
          host_model TEXT, eval_id TEXT)""",
        """CREATE TABLE cards (id INTEGER PRIMARY KEY,
          paper_id TEXT NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
          profile TEXT NOT NULL, json TEXT NOT NULL, model TEXT,
          written_by TEXT NOT NULL CHECK (written_by IN ('key','agent')),
          created_at TEXT NOT NULL, UNIQUE (paper_id, profile, written_by))""",
        """CREATE TABLE claims (
          card_id INTEGER NOT NULL REFERENCES cards(id) ON DELETE CASCADE, idx INTEGER NOT NULL,
          text TEXT NOT NULL, sid TEXT NOT NULL, quote TEXT NOT NULL,
          verified INTEGER NOT NULL DEFAULT 0 CHECK (verified IN (0,1)), reason TEXT,
          verified_by TEXT CHECK (verified_by IN ('key','agent')), PRIMARY KEY (card_id, idx),
          CHECK (verified = 0 OR verified_by IS NOT NULL))""",
        """CREATE TABLE sets (name TEXT PRIMARY KEY, idea TEXT NOT NULL,
          created_at TEXT NOT NULL, params_json TEXT NOT NULL DEFAULT '{}')""",
        """CREATE TABLE shown (id INTEGER PRIMARY KEY,
          paper_id TEXT NOT NULL REFERENCES papers(id), profile TEXT NOT NULL,
          mode TEXT NOT NULL CHECK (mode IN ('radar','search','ask')),
          set_name TEXT REFERENCES sets(name), why TEXT, score REAL, shown_at TEXT NOT NULL,
          run_id TEXT REFERENCES runs(run_id), ranked_by TEXT NOT NULL)""",
        "CREATE INDEX shown_by_profile ON shown (profile, shown_at)",
        """CREATE TABLE feedback (paper_id TEXT NOT NULL REFERENCES papers(id),
          profile TEXT NOT NULL, value TEXT NOT NULL CHECK (value IN ('useful','skip')),
          at TEXT NOT NULL, PRIMARY KEY (paper_id, profile))""",
        """CREATE TABLE usage (id INTEGER PRIMARY KEY, at TEXT NOT NULL, task TEXT NOT NULL,
          provider TEXT NOT NULL, model TEXT NOT NULL, in_tokens INTEGER NOT NULL,
          out_tokens INTEGER NOT NULL, cost_usd REAL, run_id TEXT)""",
        "CREATE INDEX usage_by_time ON usage (at)",
    ),
)


class StoreError(Exception):
    """The database can't be used."""


class UsageRow(BaseModel):
    task: str
    provider: str
    model: str
    calls: int
    in_tokens: int
    out_tokens: int
    cost_usd: float
    """Sum of the priced calls."""
    unpriced_calls: int


def default_db_path() -> Path:
    return Path.home() / ".cache/delta/delta.db"


def _timestamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def _version(db: sqlite3.Connection) -> int:
    """The schema version, refusing a database newer than this code."""
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version > len(MIGRATIONS):
        raise StoreError("This database was made by a newer delta-radar. Update delta-radar.")
    return version


def _migrate(db: sqlite3.Connection) -> None:
    db.execute("BEGIN IMMEDIATE")
    try:
        version = _version(db)  # again, now that no one else can write
        for statements in MIGRATIONS[version:]:
            for statement in statements:
                db.execute(statement)
        db.execute(f"PRAGMA user_version = {len(MIGRATIONS)}")
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


class Store:
    def __init__(self, path: Path | None = None) -> None:
        self._path = default_db_path() if path is None else path
        try:
            self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Private before SQLite opens it; its -wal and -shm files copy this mode.
            # touch() doesn't open an existing file, which would drop SQLite's locks.
            self._path.touch(mode=0o600)
            self._path.chmod(0o600)
            self._db = sqlite3.connect(self._path, timeout=5, isolation_level=None)
            try:
                self._db.execute("PRAGMA foreign_keys=ON")
                _version(self._db)  # before WAL, which would change a refused database
                self._db.execute("PRAGMA journal_mode=WAL")
                _migrate(self._db)
            except BaseException:
                self._db.close()
                raise
        except (OSError, sqlite3.Error) as error:
            raise StoreError(f"Can't open the database at {self._path}: {error}") from error

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def log_usage(
        self,
        *,
        task: str,
        provider: str,
        model: str,
        in_tokens: int,
        out_tokens: int,
        cost_usd: float | None,
        run_id: str | None = None,
    ) -> None:
        now = _timestamp(datetime.now(UTC))
        try:
            self._db.execute(
                "INSERT INTO usage (at, task, provider, model, in_tokens, out_tokens,"
                " cost_usd, run_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (now, task, provider, model, in_tokens, out_tokens, cost_usd, run_id),
            )
        except sqlite3.Error as error:
            raise StoreError(f"Can't write to the database at {self._path}: {error}") from error

    def usage_since(self, since: datetime) -> list[UsageRow]:
        try:
            rows = self._db.execute(
                "SELECT task, provider, model, COUNT(*), SUM(in_tokens), SUM(out_tokens),"
                " TOTAL(cost_usd), SUM(cost_usd IS NULL) FROM usage WHERE at >= ?"
                " GROUP BY task, provider, model ORDER BY task, provider, model",
                (_timestamp(since),),
            ).fetchall()
        except sqlite3.Error as error:
            raise StoreError(f"Can't read the database at {self._path}: {error}") from error
        return [UsageRow(**dict(zip(UsageRow.model_fields, row, strict=True))) for row in rows]

    def close(self) -> None:
        self._db.close()
