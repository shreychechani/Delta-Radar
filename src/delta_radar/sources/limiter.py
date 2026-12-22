"""One request at a time, a pause after each, for every delta-radar on this machine.

A small SQLite file is the lock: an exclusive transaction stays open for the whole
request, and the system frees it if the process dies. The file keeps the earliest
time the next request may start. It is written after the request, so a process
killed in the middle of a request leaves no pause.
"""

import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from pathlib import Path

from delta_radar.sources.base import SourceError

# A changed clock must not block for hours.
_MAX_WAIT = 120.0
# Ctrl-C is only seen between calls into SQLite, so each one waits this long at most.
_BUSY_STEP = 0.5


def _is_busy(error: Exception) -> bool:
    return getattr(error, "sqlite_errorname", "").startswith("SQLITE_BUSY")


def _error(error: Exception) -> SourceError:
    if _is_busy(error):
        return SourceError(
            "Another delta-radar is using arXiv right now. Try again in a few minutes."
        )
    return SourceError(f"The arXiv rate limit file could not be used ({type(error).__name__}).")


class RateLimiter:
    def __init__(
        self,
        path: Path,
        seconds: float,
        *,
        patience: float = 300.0,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._path = path
        self._seconds = seconds
        self._patience = patience
        self._clock = clock
        self._sleep = sleep
        self._pause = seconds

    def _lock(self) -> tuple[sqlite3.Connection, float]:
        """An open connection that holds the lock, and the earliest next start."""
        try:
            return self._open_locked()
        except (OSError, sqlite3.Error) as error:
            failure = _error(error)
        # Raised outside the except block: an OSError's text holds the path.
        raise failure

    def _open_locked(self) -> tuple[sqlite3.Connection, float]:
        self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Never open an existing file: closing that handle would drop SQLite's locks.
        with suppress(FileExistsError):
            self._path.touch(mode=0o600, exist_ok=False)
        self._path.chmod(0o600)
        timeout = min(_BUSY_STEP, self._patience)
        db = sqlite3.connect(self._path, timeout=timeout, isolation_level=None)
        try:
            deadline = time.monotonic() + self._patience
            while True:
                try:
                    db.execute("BEGIN EXCLUSIVE")
                    break
                except sqlite3.OperationalError as error:
                    if not _is_busy(error) or time.monotonic() >= deadline:
                        raise
            db.execute(
                "CREATE TABLE IF NOT EXISTS slot"
                " (id INTEGER PRIMARY KEY CHECK (id = 1), next_at REAL NOT NULL)"
            )
            row = db.execute("SELECT next_at FROM slot").fetchone()
        except BaseException:
            db.close()
            raise
        return db, 0.0 if row is None else row[0]

    @contextmanager
    def slot(self) -> Iterator[None]:
        """Wait for the turn, then hold it until the block ends."""
        clock = self._clock or time.time
        sleep = self._sleep or time.sleep
        db, next_at = self._lock()
        # Closing without COMMIT rolls back, so an interrupted wait records nothing.
        with closing(db):
            failure: SourceError | None = None
            # A clock that jumps forward ends the pause early: processes share only wall time.
            sleep(min(max(next_at - clock(), 0.0), _MAX_WAIT))
            self._pause = self._seconds
            try:
                yield
            finally:
                # The pause counts from the end of the request.
                try:
                    db.execute(
                        "INSERT OR REPLACE INTO slot (id, next_at) VALUES (1, ?)",
                        (clock() + self._pause,),
                    )
                    db.execute("COMMIT")
                except sqlite3.Error as error:
                    failure = _error(error)
                    # The next process can't read the time, so wait it out, still under the lock
                    # where SQLite kept it (some write errors roll back and free it).
                    sleep(self._pause)
            # Not reached if the block raised: its own exception goes on.
            if failure:
                raise failure

    def back_off(self, seconds: float) -> None:
        """Make the pause after the current slot longer. Call only inside a slot."""
        self._pause = max(self._pause, seconds)
