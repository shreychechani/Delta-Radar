"""The local SQLite database: papers, runs, cards, history and model usage.

Times are UTC ISO 8601 text, always in one format so that text order is time order.
Lists are JSON text. A StoreError message holds the database path: never return it
from an MCP tool.
"""

import json
import re
import sqlite3
import unicodedata
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal, NamedTuple, Self

from pydantic import AwareDatetime, BaseModel, JsonValue, field_validator

from delta_radar.cards.model import Card, Claim
from delta_radar.cards.sentences import SPLITTER, Sentence
from delta_radar.sources.base import Paper, PaperSignal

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
    (
        """CREATE TABLE fetched_days (source TEXT NOT NULL, category TEXT NOT NULL,
          day TEXT NOT NULL, papers INTEGER NOT NULL, fetched_at TEXT NOT NULL,
          PRIMARY KEY (source, category, day))""",
        # NULL: never seen on Hugging Face Daily Papers.
        "ALTER TABLE papers ADD COLUMN hf_upvotes INTEGER",
        "CREATE INDEX papers_by_published ON papers (published)",
    ),
    (
        "ALTER TABLE papers ADD COLUMN comment TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE papers ADD COLUMN journal_ref TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE papers ADD COLUMN first_seen TEXT NOT NULL DEFAULT ''",
        "UPDATE papers SET first_seen = fetched_at",
        # Votes and code links, kept for papers that have not arrived yet.
        """CREATE TABLE hf_signals (paper_id TEXT PRIMARY KEY, upvotes INTEGER NOT NULL,
          code_url TEXT, seen_at TEXT NOT NULL)""",
        "ALTER TABLE runs ADD COLUMN params_json TEXT NOT NULL DEFAULT '{}'",
        # Ask for recent days once more, which fills the new columns.
        "DELETE FROM fetched_days",
    ),
    (
        # Its own copy of the text, so that updating a paper can't break the index.
        """CREATE VIRTUAL TABLE shown_text USING fts5(title, abstract, why,
          tokenize = 'porter unicode61 remove_diacritics 2')""",
        """INSERT INTO shown_text (rowid, title, abstract, why)
          SELECT shown.id, papers.title, papers.abstract, COALESCE(shown.why, '')
          FROM shown JOIN papers ON papers.id = shown.paper_id""",
        # A trigger, so that no later writer can forget the index.
        """CREATE TRIGGER shown_text_add AFTER INSERT ON shown BEGIN
          INSERT INTO shown_text (rowid, title, abstract, why)
          SELECT NEW.id, title, abstract, COALESCE(NEW.why, '') FROM papers
          WHERE id = NEW.paper_id; END""",
    ),
    (
        """CREATE TABLE full_texts (paper_id TEXT PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
          version INTEGER NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('html','pdf','none')),
          splitter INTEGER NOT NULL, fetched_at TEXT NOT NULL)""",
        "ALTER TABLE sentences ADD COLUMN anchor TEXT",
        "ALTER TABLE sentences ADD COLUMN top TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE cards ADD COLUMN paper_version INTEGER NOT NULL DEFAULT 1",
        # A claim carries its own evidence, so a new text never moves it to another sentence.
        "ALTER TABLE claims ADD COLUMN section TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE claims ADD COLUMN sentence TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE claims ADD COLUMN anchor TEXT",
    ),
)

_NO_FTS5 = (
    "This Python's SQLite has no full-text search (FTS5)."
    " Install delta-radar with uv, which can bring its own Python."
)

_APPLY_WAITING_SIGNAL = """UPDATE papers SET (hf_upvotes, code_url) =
  (SELECT upvotes, COALESCE(papers.code_url, hf_signals.code_url) FROM hf_signals
   WHERE hf_signals.paper_id = papers.id)
WHERE id = ? AND EXISTS (SELECT 1 FROM hf_signals WHERE hf_signals.paper_id = papers.id)"""

# A paper has no vector from this model yet.
_NOT_EMBEDDED = """NOT EXISTS (SELECT 1 FROM embeddings
  WHERE embeddings.paper_id = papers.id AND embeddings.model = ?)"""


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


class SaveCounts(NamedTuple):
    new: int = 0
    updated: int = 0


class FetchedDay(NamedTuple):
    papers: int
    fetched_at: datetime


class PaperText(NamedTuple):
    paper_id: str
    version: int
    title: str
    abstract: str


class WindowPaper(NamedTuple):
    """A stored paper with what the local score reads."""

    paper_id: str
    title: str
    abstract: str
    authors: tuple[str, ...]
    comment: str
    journal_ref: str
    published: datetime
    first_seen: datetime
    code_url: str | None
    upvotes: int | None


class StoredPaper(NamedTuple):
    paper_id: str
    version: int
    source: str
    title: str
    abstract: str
    authors: tuple[str, ...]
    published: datetime
    code_url: str | None


class StoredText(NamedTuple):
    version: int
    kind: str
    splitter: int
    fetched_at: datetime
    sentences: tuple[Sentence, ...]


class ClaimRow(NamedTuple):
    """A claim as the checks left it."""

    text: str
    sid: str
    quote: str
    section: str
    sentence: str
    anchor: str | None
    problem: str | None
    """None: it passed. Else one of our own reason codes, never a model's words."""


class RunCost(BaseModel):
    calls: int
    usd: float
    """Sum of the priced calls."""
    unpriced_calls: int


class Run(BaseModel):
    run_id: str
    kind: Literal["radar", "search", "ask"]
    run_mode: Literal["key", "agent", "basic"]
    profile: str
    """The ref, p1."""
    created_at: AwareDatetime
    params: dict[str, JsonValue]
    shortlist: list[dict[str, JsonValue]]
    picks: list[dict[str, JsonValue]]


class Shown(NamedTuple):
    paper_id: str
    why: str
    score: float
    ranked_by: str


class HistoryRow(BaseModel):
    paper_id: str
    title: str
    profile: str
    mode: str
    set_name: str | None
    why: str
    score: float | None
    shown_at: datetime
    ranked_by: str
    feedback: Literal["useful", "skip"] | None

    @field_validator("feedback", mode="before")
    @classmethod
    def _decode(cls, value: object) -> object:
        # The column is read as bytes, which pydantic turns into str but not into a Literal.
        return value.decode() if isinstance(value, bytes) else value


def default_db_path() -> Path:
    return Path.home() / ".cache/delta/delta.db"


def _timestamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def _window_paper(row: tuple) -> WindowPaper:
    """A TypeError or ValueError means the row is damaged."""
    paper_id, title, abstract, authors, comment, journal_ref, published, first_seen = row[:8]
    code_url, upvotes = row[8:]
    names = json.loads(authors)
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise ValueError
    arrived = datetime.fromisoformat(first_seen)
    submitted = datetime.fromisoformat(published)
    if submitted.utcoffset() is None or arrived.utcoffset() is None:
        raise ValueError
    return WindowPaper(
        paper_id,
        title,
        abstract,
        tuple(names),
        comment,
        journal_ref,
        submitted,
        arrived,
        code_url,
        upvotes,
    )


def _run(row: tuple) -> Run | None:
    """None when the row is damaged."""
    run_id, kind, run_mode, profile, created_at, params, shortlist, picks = row
    try:
        return Run(
            run_id=run_id,
            kind=kind,
            run_mode=run_mode,
            profile=profile,
            created_at=created_at,
            params=json.loads(params),
            shortlist=json.loads(shortlist),
            picks=json.loads(picks),
        )
    except (TypeError, ValueError, RecursionError):
        return None


def _decoded(value: bytes | None) -> str | None:
    return None if value is None else value.decode()


def _stored_paper(row: tuple) -> StoredPaper:
    """A TypeError or ValueError means the row is damaged."""
    paper_id, version, source, title, abstract, authors, published, code_url = row
    names = json.loads(authors)
    if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
        raise ValueError
    submitted = datetime.fromisoformat(published.decode())
    if not isinstance(version, int) or submitted.utcoffset() is None:
        raise ValueError
    return StoredPaper(
        paper_id.decode(),
        version,
        source.decode(),
        title.decode(),
        abstract.decode(),
        tuple(names),
        submitted,
        _decoded(code_url),
    )


def _stored_text(rows: list[tuple]) -> StoredText:
    """A full_texts row joined to its sentences. A TypeError or ValueError means damage."""
    version, kind, splitter, fetched_at = rows[0][:4]
    at = datetime.fromisoformat(fetched_at.decode())
    if not isinstance(version, int) or not isinstance(splitter, int) or at.utcoffset() is None:
        raise ValueError
    sentences = tuple(
        Sentence(sid.decode(), section.decode(), text.decode(), _decoded(anchor), top.decode())
        for *_, sid, section, text, anchor, top in rows
        if sid is not None
    )
    return StoredText(version, kind.decode(), splitter, at, sentences)


def _card(paper_id: str, rows: list[tuple]) -> Card:
    """A cards row joined to its checked claims. A TypeError or ValueError means damage."""
    stored, version = rows[0][:2]
    data = json.loads(stored)
    if not isinstance(data, dict):
        raise ValueError
    claims = tuple(
        Claim.model_validate(
            {
                "text": text,
                "sid": sid,
                "section": section,
                "sentence": sentence,
                "anchor": anchor,
                "checked_by": _decoded(checked_by),
            }
        )
        for _, _, text, sid, section, sentence, anchor, checked_by in rows
        if text is not None
    )
    if data.get("state") != "ready" or len(claims) < 2:
        data.update(state="few_claims", one_liner="", plain="", what_to_try=(), read_first=())
        claims = ()
    return Card.model_validate(
        data | {"paper_id": paper_id, "paper_version": version, "claims": claims}
    )


_MAX_TOKENS = 32


def _match_query(words: Sequence[str]) -> str:
    """An FTS5 query for rows with every word, or a word that starts with it.

    Only letters and digits are kept and each word is quoted, so no input is query syntax.
    """
    # NFC first: a decomposed accent would otherwise split its word in two.
    tokens = re.findall(r"[^\W_]+", unicodedata.normalize("NFC", " ".join(words)))
    if not tokens:
        raise ValueError("Give at least one word to search for.")
    # Repeats change nothing and cost time that grows faster than their number.
    unique = list(dict.fromkeys(tokens))[:_MAX_TOKENS]
    return " ".join(f'"{token}" *' for token in unique)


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
        failure = None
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
            if "no such module: fts5" not in str(error):
                raise StoreError(f"Can't open the database at {self._path}: {error}") from error
            failure = _NO_FTS5
        if failure is not None:
            raise StoreError(failure)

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

    def save_papers(self, papers: Iterable[Paper], *, at: datetime) -> SaveCounts:
        papers = list(papers)  # first: a source may be on the network while we'd hold the lock
        with self._transaction():
            return self._upsert(papers, at)

    def save_day(
        self,
        papers: Sequence[Paper],
        *,
        source: str,
        day: date,
        categories: Sequence[str],
        at: datetime,
    ) -> SaveCounts:
        """Save one request's papers and mark its day as fetched, both or neither."""
        count = len({paper.id for paper in papers})
        with self._transaction():
            counts = self._upsert(papers, at)
            for category in categories:
                self._mark_fetched(source, category, day, count, at)
        return counts

    def save_signals(
        self, signals: Sequence[PaperSignal], *, source: str, day: date, at: datetime
    ) -> None:
        """Add votes and code links to stored papers, and keep them for later arrivals."""
        with self._transaction():
            self._db.executemany(
                "INSERT OR REPLACE INTO hf_signals (paper_id, upvotes, code_url, seen_at)"
                " VALUES (?, ?, ?, ?)",
                [(s.paper_id, s.upvotes, s.code_url, _timestamp(at)) for s in signals],
            )
            self._db.executemany(
                "UPDATE papers SET hf_upvotes = ?, code_url = COALESCE(code_url, ?) WHERE id = ?",
                [(signal.upvotes, signal.code_url, signal.paper_id) for signal in signals],
            )
            count = len({signal.paper_id for signal in signals})
            self._mark_fetched(source, "*", day, count, at)

    def fetched_days(self, source: str, since: date) -> dict[tuple[str, date], FetchedDay]:
        """What was fetched for that day and later, keyed by (category, day)."""
        rows = self._query(
            "SELECT category, day, papers, fetched_at FROM fetched_days"
            " WHERE source = ? AND day >= ?",
            (source, since.isoformat()),
        )
        # Raise outside the except block, as elsewhere: the error holds text from the file.
        try:
            found = {
                (category, date.fromisoformat(day)): FetchedDay(papers, datetime.fromisoformat(at))
                for category, day, papers, at in rows
            }
        except (TypeError, ValueError):
            found = None
        if found is None or any(last.fetched_at.utcoffset() is None for last in found.values()):
            raise StoreError(f"The database at {self._path} holds a damaged fetch record.")
        return found

    def count_papers(self, since: datetime) -> int:
        """Papers published at or after since."""
        sql = "SELECT COUNT(*) FROM papers WHERE published >= ?"
        return self._query(sql, (_timestamp(since),))[0][0]

    def window_papers(self, since: datetime, limit: int = 50_000) -> list[WindowPaper]:
        """Papers published at or after since, newest first."""
        rows = self._query(
            "SELECT id, title, abstract, authors, comment, journal_ref, published, first_seen,"
            " code_url, hf_upvotes FROM papers WHERE published >= ?"
            " ORDER BY published DESC, id DESC LIMIT ?",
            (_timestamp(since), limit),
        )
        # Raise outside the except block, as elsewhere: the error holds text from the file.
        try:
            return [_window_paper(row) for row in rows]
        except (TypeError, ValueError):
            pass
        raise StoreError(f"The database at {self._path} holds a damaged paper record.")

    def vectors(self, model: str, ids: Sequence[str]) -> dict[str, bytes]:
        """The stored vectors from model among these IDs."""
        rows = self._query(
            "SELECT paper_id, vector FROM embeddings"
            " WHERE model = ? AND paper_id IN (SELECT value FROM json_each(?))",
            (model, json.dumps(list(ids))),
        )
        return dict(rows)

    def count_to_embed(self, model: str) -> int:
        sql = f"SELECT COUNT(*) FROM papers WHERE {_NOT_EMBEDDED}"  # noqa: S608 (constant)
        return self._query(sql, (model,))[0][0]

    def papers_to_embed(self, model: str, limit: int) -> list[PaperText]:
        """Papers without a vector from model, newest published first."""
        rows = self._query(
            f"SELECT id, version, title, abstract FROM papers WHERE {_NOT_EMBEDDED}"  # noqa: S608 (constant)
            " ORDER BY published DESC, id DESC LIMIT ?",
            (model, limit),
        )
        return [PaperText(*row) for row in rows]

    def recent_texts(self, since: datetime, limit: int = 20_000) -> list[PaperText]:
        """Papers published at or after since, newest first."""
        rows = self._query(
            "SELECT id, version, title, abstract FROM papers WHERE published >= ?"
            " ORDER BY published DESC, id DESC LIMIT ?",
            (_timestamp(since), limit),
        )
        return [PaperText(*row) for row in rows]

    def papers_by_id(self, ids: Sequence[str]) -> dict[str, PaperText]:
        """The stored papers among these IDs."""
        rows = self._query(
            "SELECT id, version, title, abstract FROM papers"
            " WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(list(ids)),),
        )
        return {row[0]: PaperText(*row) for row in rows}

    def paper(self, paper_id: str) -> StoredPaper | None:
        rows = self._query(
            # As bytes: SQLite's error for text that is not UTF-8 quotes the stored value.
            "SELECT CAST(id AS BLOB), version, CAST(source AS BLOB), CAST(title AS BLOB),"
            " CAST(abstract AS BLOB), CAST(authors AS BLOB), CAST(published AS BLOB),"
            " CAST(code_url AS BLOB) FROM papers WHERE id = ?",
            (paper_id,),
        )
        if not rows:
            return None
        # Raise outside the except block, as elsewhere: the error holds text from the file.
        try:
            return _stored_paper(rows[0])
        except (AttributeError, TypeError, ValueError, RecursionError):
            pass
        raise StoreError(f"The database at {self._path} holds a damaged paper record.")

    def save_text(
        self,
        paper_id: str,
        version: int,
        kind: str,
        sentences: Sequence[Sentence],
        *,
        at: datetime,
    ) -> None:
        """Replace the paper's text and sentences."""
        with self._transaction():
            self._db.execute("DELETE FROM sentences WHERE paper_id = ?", (paper_id,))
            self._db.execute(
                "INSERT OR REPLACE INTO full_texts (paper_id, version, kind, splitter, fetched_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (paper_id, version, kind, SPLITTER, _timestamp(at)),
            )
            self._db.executemany(
                "INSERT INTO sentences (paper_id, sid, section, text, anchor, top)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                [(paper_id, *sentence) for sentence in sentences],
            )

    def text(self, paper_id: str) -> StoredText | None:
        rows = self._query(
            # One query, so that no writer can come between the text and its sentences.
            # By rowid: as text, s10 would sort before s2.
            "SELECT f.version, CAST(f.kind AS BLOB), f.splitter, CAST(f.fetched_at AS BLOB),"
            " CAST(s.sid AS BLOB), CAST(s.section AS BLOB), CAST(s.text AS BLOB),"
            " CAST(s.anchor AS BLOB), CAST(s.top AS BLOB)"
            " FROM full_texts AS f LEFT JOIN sentences AS s ON s.paper_id = f.paper_id"
            " WHERE f.paper_id = ? ORDER BY s.rowid",
            (paper_id,),
        )
        if not rows:
            return None
        # Raise outside the except block, as in paper.
        try:
            return _stored_text(rows)
        except (AttributeError, TypeError, ValueError):
            pass
        raise StoreError(f"The database at {self._path} holds a damaged text record.")

    def save_card(
        self,
        card: Card,
        claims: Sequence[ClaimRow],
        *,
        profile: str,
        written_by: Literal["key", "agent"],
    ) -> None:
        """Replace the earlier card of this paper, profile and writer.

        The claims are taken from claims, dropped ones too, never from card.claims.
        """
        with self._transaction():
            self._db.execute(
                "DELETE FROM cards WHERE paper_id = ? AND profile = ? AND written_by = ?",
                (card.paper_id, profile, written_by),
            )
            card_id = self._db.execute(
                "INSERT INTO cards (paper_id, profile, json, model, written_by, created_at,"
                " paper_version) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    card.paper_id,
                    profile,
                    # Without the claims: the claims table is the only place they are read from.
                    card.model_dump_json(exclude={"claims"}),
                    card.model,
                    written_by,
                    _timestamp(card.made_at),
                    card.paper_version,
                ),
            ).lastrowid
            self._db.executemany(
                "INSERT INTO claims (card_id, idx, text, sid, quote, section, sentence, anchor,"
                " verified, reason, verified_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        card_id,
                        idx,
                        c.text,
                        c.sid,
                        c.quote,
                        c.section,
                        c.sentence,
                        c.anchor,
                        c.problem is None,
                        c.problem,
                        written_by if c.problem is None else None,
                    )
                    for idx, c in enumerate(claims)
                ],
            )

    def card(self, paper_id: str, profile: str) -> Card | None:
        """The newest card, with its checked claims only. The only reader of claims."""
        rows = self._query(
            # One query, so that a card being replaced is never read half.
            "SELECT CAST(c.json AS BLOB), c.paper_version, CAST(claims.text AS BLOB),"
            " CAST(claims.sid AS BLOB), CAST(claims.section AS BLOB),"
            " CAST(claims.sentence AS BLOB), CAST(claims.anchor AS BLOB),"
            " CAST(claims.verified_by AS BLOB)"
            " FROM (SELECT id, json, paper_version FROM cards WHERE paper_id = ? AND profile = ?"
            " ORDER BY created_at DESC, id DESC LIMIT 1) AS c"
            " LEFT JOIN claims ON claims.card_id = c.id AND claims.verified = 1"
            " AND claims.verified_by IS NOT NULL AND claims.sentence != ''"
            " ORDER BY claims.idx",
            (paper_id, profile),
        )
        if not rows:
            return None
        # Raise outside the except block, as in paper.
        try:
            return _card(paper_id, rows)
        except (AttributeError, TypeError, ValueError, RecursionError):
            pass
        raise StoreError(f"The database at {self._path} holds a damaged card record.")

    def run_cost(self, run_id: str) -> RunCost:
        """What a run's model calls cost."""
        [(calls, usd, unpriced)] = self._query(
            "SELECT COUNT(*), TOTAL(cost_usd), COUNT(*) - COUNT(cost_usd) FROM usage"
            " WHERE run_id = ?",
            (run_id,),
        )
        return RunCost(calls=calls, usd=usd, unpriced_calls=unpriced)

    def profile_refs(self) -> set[str]:
        """Every profile ref the database holds."""
        sql = " UNION ".join(
            f"SELECT profile FROM {table} WHERE profile IS NOT NULL"  # noqa: S608 (constant)
            for table in ("runs", "cards", "shown", "feedback")
        )
        return {row[0] for row in self._query(sql, ())}

    def save_embeddings(self, model: str, rows: Sequence[tuple[PaperText, bytes]]) -> None:
        """Store vectors, skipping papers whose version, title or abstract changed meanwhile."""
        with self._transaction():
            self._db.executemany(
                "INSERT OR REPLACE INTO embeddings (paper_id, model, vector)"
                " SELECT id, ?, ? FROM papers"
                " WHERE id = ? AND version = ? AND title = ? AND abstract = ?",
                [(model, vector, *text) for text, vector in rows],
            )

    def save_run(self, run: Run, shown: Sequence[Shown]) -> None:
        """Save a finished run and what it showed, both or neither."""
        at = _timestamp(run.created_at)
        with self._transaction():
            self._db.execute(
                "INSERT INTO runs (run_id, kind, run_mode, profile, step, created_at,"
                " params_json, shortlist_json, picks_json)"
                " VALUES (?, ?, ?, ?, 'done', ?, ?, ?, ?)",
                (
                    run.run_id,
                    run.kind,
                    run.run_mode,
                    run.profile,
                    at,
                    json.dumps(run.params, ensure_ascii=False),
                    json.dumps(run.shortlist, ensure_ascii=False),
                    json.dumps(run.picks, ensure_ascii=False),
                ),
            )
            self._db.executemany(
                "INSERT INTO shown (paper_id, profile, mode, why, score, shown_at, run_id,"
                " ranked_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (s.paper_id, run.profile, run.kind, s.why, s.score, at, run.run_id, s.ranked_by)
                    for s in shown
                ],
            )

    def last_run(self, profile: str, before: datetime) -> datetime | None:
        """When the newest complete radar run before this was made, else the oldest run.

        Runs with --days don't count. An incomplete run (no fetch, arXiv down, no model)
        must not move the window past papers it never compared.
        """
        # CASE, because json_extract fails on damaged JSON and AND has no set order.
        runs = self._radar_runs(
            "created_at < ? AND CASE WHEN json_valid(params_json)"
            " THEN json_extract(params_json, '$.days') IS NULL ELSE 0 END",
            (profile, _timestamp(before)),
        )
        found = list(runs)  # newest first
        complete = (run for run in found if run.params.get("complete") is True)
        last = next(complete, found[-1] if found else None)
        return None if last is None else last.created_at

    def find_run(self, profile: str, since: datetime, fingerprint: str) -> Run | None:
        """The newest radar run made since then with this fingerprint."""
        runs = self._radar_runs(
            "created_at >= ? AND CASE WHEN json_valid(params_json)"
            " THEN json_extract(params_json, '$.fingerprint') = ? ELSE 0 END",
            (profile, _timestamp(since), fingerprint),
        )
        return next(runs, None)

    def shown_ids(self, profile: str, before: datetime) -> set[str]:
        """The papers this profile was shown before then."""
        rows = self._query(
            "SELECT paper_id FROM shown WHERE profile = ? AND shown_at < ?",
            (profile, _timestamp(before)),
        )
        return {row[0] for row in rows}

    def feedback(self, profile: str) -> dict[str, Literal["useful", "skip"]]:
        sql = "SELECT paper_id, value FROM feedback WHERE profile = ?"
        return dict(self._query(sql, (profile,)))

    def set_feedback(
        self, paper_id: str, profile: str, value: Literal["useful", "skip"], at: datetime
    ) -> None:
        """Replaces an earlier value."""
        with self._transaction():
            self._db.execute(
                "INSERT OR REPLACE INTO feedback (paper_id, profile, value, at)"
                " VALUES (?, ?, ?, ?)",
                (paper_id, profile, value, _timestamp(at)),
            )

    def history(
        self,
        *,
        words: Sequence[str] = (),
        profile: str | None = None,
        since: datetime | None = None,
        feedback: Literal["useful", "skip"] | None = None,
        limit: int = 100,
    ) -> list[HistoryRow]:
        """What was shown, one row per paper and profile: its newest, or with words its best.

        With words the best match is first, else the newest. ValueError: no word in words.
        """
        source, order = "shown", "shown.shown_at DESC, shown.id DESC"
        conditions: list[str] = []
        parameters: list[object] = []
        if words:
            source = "shown_text JOIN shown ON shown.id = shown_text.rowid"
            # Title, abstract, why-line. Lower is better.
            order = f"bm25(shown_text, 5.0, 1.0, 5.0), {order}"
            conditions.append("shown_text MATCH ?")
            parameters.append(_match_query(words))
        for condition, value in (
            ("shown.profile = ?", profile),
            ("shown.shown_at >= ?", None if since is None else _timestamp(since)),
            ("feedback.value = ?", feedback),
        ):
            if value is not None:
                conditions.append(condition)
                parameters.append(value)
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        rows = self._query(
            # As bytes: SQLite's error for text that is not UTF-8 quotes the stored value.
            "SELECT CAST(shown.paper_id AS BLOB), CAST(papers.title AS BLOB),"  # noqa: S608 (constants)
            " CAST(shown.profile AS BLOB), CAST(shown.mode AS BLOB),"
            " CAST(shown.set_name AS BLOB), CAST(COALESCE(shown.why, '') AS BLOB), shown.score,"
            " CAST(shown.shown_at AS BLOB), CAST(shown.ranked_by AS BLOB), CAST(feedback.value AS BLOB)"
            f" FROM {source} JOIN papers ON papers.id = shown.paper_id"
            " LEFT JOIN feedback ON feedback.paper_id = shown.paper_id"
            f" AND feedback.profile = shown.profile {where} ORDER BY {order}",
            tuple(parameters),
        )
        # Raise outside the except block, as elsewhere: the error holds text from the file.
        try:
            found = [
                HistoryRow.model_validate(dict(zip(HistoryRow.model_fields, row, strict=True)))
                for row in rows
            ]
        except ValueError:
            found = None
        if found is None:
            raise StoreError(f"The database at {self._path} holds a damaged history record.")
        first: dict[tuple[str, str], HistoryRow] = {}
        for row in found:
            first.setdefault((row.paper_id, row.profile), row)
        return list(first.values())[:limit]

    def shown_in(self, paper_id: str) -> list[str]:
        """The refs of the profiles that were shown this paper, the first one shown first."""
        rows = self._query(
            "SELECT CAST(profile AS BLOB) FROM shown WHERE paper_id = ?"
            " GROUP BY profile ORDER BY MIN(shown_at), MIN(id)",
            (paper_id,),
        )
        # Raise outside the except block, as in history.
        try:
            refs = [row[0].decode() for row in rows]
        except (AttributeError, UnicodeDecodeError):
            refs = None
        if refs is None:
            raise StoreError(f"The database at {self._path} holds a damaged history record.")
        return refs

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        """All writes inside happen, or none. Takes the write lock at the start."""
        try:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
        except sqlite3.Error as error:
            raise StoreError(f"Can't write to the database at {self._path}: {error}") from error

    def _query(self, sql: str, parameters: tuple[object, ...]) -> list[tuple]:
        try:
            return self._db.execute(sql, parameters).fetchall()
        except sqlite3.Error as error:
            raise StoreError(f"Can't read the database at {self._path}: {error}") from error

    def _radar_runs(self, condition: str, parameters: tuple[object, ...]) -> Iterator[Run]:
        """A profile's finished radar runs that can be read back, newest first."""
        rows = self._query(
            # As bytes: SQLite's error for text that is not UTF-8 quotes the stored value.
            "SELECT run_id, kind, run_mode, profile, created_at, CAST(params_json AS BLOB),"  # noqa: S608 (constant)
            " CAST(shortlist_json AS BLOB), CAST(picks_json AS BLOB)"
            " FROM runs WHERE profile = ? AND kind = 'radar'"
            f" AND step = 'done' AND {condition} ORDER BY created_at DESC, rowid DESC",
            parameters,
        )
        return (run for row in rows if (run := _run(row)) is not None)

    def _upsert(self, papers: Iterable[Paper], at: datetime) -> SaveCounts:
        """Insert or update inside the caller's transaction. An older version is ignored."""
        new = updated = 0
        for paper in papers:
            stored = self._db.execute(
                "SELECT version, source, title, abstract, authors, categories, published,"
                " comment, journal_ref, code_url FROM papers WHERE id = ?",
                (paper.id,),
            ).fetchone()
            if stored is not None and paper.version < stored[0]:
                continue
            code_url = paper.code_url or (stored[-1] if stored else None)
            incoming = (
                paper.version,
                paper.source,
                paper.title,
                paper.abstract,
                json.dumps(paper.authors, ensure_ascii=False),
                json.dumps(paper.categories, ensure_ascii=False),
                _timestamp(paper.published),
                paper.comment,
                paper.journal_ref,
                code_url,
            )
            if stored == incoming:
                continue
            if stored is None:
                self._db.execute(
                    "INSERT INTO papers (version, source, title, abstract, authors, categories,"
                    " published, comment, journal_ref, code_url, fetched_at, first_seen, id)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (*incoming, _timestamp(at), _timestamp(at), paper.id),
                )
                self._db.execute(_APPLY_WAITING_SIGNAL, (paper.id,))
                new += 1
                continue
            # UPDATE, not REPLACE: a replaced row would take its cards and claims with it.
            self._db.execute(
                "UPDATE papers SET version = ?, source = ?, title = ?, abstract = ?,"
                " authors = ?, categories = ?, published = ?, comment = ?, journal_ref = ?,"
                " code_url = ?, fetched_at = ? WHERE id = ?",
                (*incoming, _timestamp(at), paper.id),
            )
            if stored[0] != paper.version:
                # The cached text is the old version's. Cards stay: history keeps them.
                self._db.execute("DELETE FROM full_texts WHERE paper_id = ?", (paper.id,))
                self._db.execute("DELETE FROM sentences WHERE paper_id = ?", (paper.id,))
            if stored[2:4] != (paper.title, paper.abstract):
                self._db.execute("DELETE FROM embeddings WHERE paper_id = ?", (paper.id,))
            updated += 1
        return SaveCounts(new, updated)

    def _mark_fetched(
        self, source: str, category: str, day: date, papers: int, at: datetime
    ) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO fetched_days (source, category, day, papers, fetched_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (source, category, day.isoformat(), papers, _timestamp(at)),
        )
