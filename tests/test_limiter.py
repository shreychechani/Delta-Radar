"""The rate limiter: one request at a time, a pause after each, between processes."""

import os
import signal
import sqlite3
import stat
import tempfile
import threading
import time
from contextlib import closing
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from delta_radar.sources.base import SourceError
from delta_radar.sources.limiter import RateLimiter

BUSY = "Another delta-radar is using arXiv right now. Try again in a few minutes."


class FakeTime:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def limiter(self, path: Path) -> RateLimiter:
        return RateLimiter(path, 3.0, clock=self.clock, sleep=self.sleep)

    def waited(self, limiter: RateLimiter) -> float:
        """Take a slot and return how long it waited."""
        start = self.now
        with limiter.slot():
            return self.now - start


@pytest.fixture
def fake() -> FakeTime:
    return FakeTime()


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "cache" / "arxiv-limit.db"


def test_first_slot_does_not_wait(fake: FakeTime, path: Path) -> None:
    assert fake.waited(fake.limiter(path)) == 0


def test_second_slot_waits_the_rest_of_the_pause(fake: FakeTime, path: Path) -> None:
    fake.waited(fake.limiter(path))
    fake.now += 1
    # A second limiter on the same file, as another process would have.
    assert fake.waited(fake.limiter(path)) == pytest.approx(2)


def test_pause_counts_from_the_end_of_the_request(fake: FakeTime, path: Path) -> None:
    limiter = fake.limiter(path)
    with limiter.slot():
        fake.now += 50
    assert fake.waited(limiter) == pytest.approx(3)


def test_back_off_makes_a_longer_pause_only_once(fake: FakeTime, path: Path) -> None:
    limiter = fake.limiter(path)
    with limiter.slot():
        limiter.back_off(30)
        limiter.back_off(10)
    assert fake.waited(limiter) == pytest.approx(30)
    assert fake.waited(limiter) == pytest.approx(3)


def test_back_off_never_shortens_the_pause(fake: FakeTime, path: Path) -> None:
    limiter = fake.limiter(path)
    with limiter.slot():
        limiter.back_off(1)
    assert fake.waited(limiter) == pytest.approx(3)


@pytest.mark.parametrize(
    "error", [ValueError, OSError, sqlite3.OperationalError, KeyboardInterrupt]
)
def test_time_is_recorded_when_the_request_fails(
    fake: FakeTime, path: Path, error: type[BaseException]
) -> None:
    limiter = fake.limiter(path)
    with pytest.raises(error), limiter.slot():
        raise error
    assert fake.waited(limiter) == pytest.approx(3)


def test_a_clock_set_back_does_not_block_for_hours(fake: FakeTime, path: Path) -> None:
    limiter = fake.limiter(path)
    fake.waited(limiter)
    fake.now -= 86_400
    assert fake.waited(limiter) == pytest.approx(120)


@settings(max_examples=25, deadline=None)
@given(
    st.lists(st.tuples(st.floats(0, 10), st.floats(0, 10), st.booleans()), min_size=2, max_size=8)
)
def test_each_start_is_a_pause_after_the_previous_end(
    steps: list[tuple[float, float, bool]],
) -> None:
    fake = FakeTime()
    with tempfile.TemporaryDirectory() as folder:
        limiter = fake.limiter(Path(folder) / "limit.db")
        previous_end = None
        for gap, duration, restart in steps:
            if restart:
                limiter = fake.limiter(Path(folder) / "limit.db")
            fake.now += gap
            with limiter.slot():
                if previous_end is not None:
                    assert fake.now - previous_end >= 3 - 1e-6
                fake.now += duration
                previous_end = fake.now


def test_two_threads_never_overlap(path: Path) -> None:
    active = 0
    seen: list[int] = []

    def work() -> None:
        nonlocal active
        limiter = RateLimiter(path, 0.0, sleep=lambda _: None)
        for _ in range(5):
            with limiter.slot():
                active += 1
                seen.append(active)
                time.sleep(0.005)
                active -= 1

    threads = [threading.Thread(target=work) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert seen == [1] * 10


def test_a_held_lock_is_never_passed(fake: FakeTime, path: Path) -> None:
    fake.waited(fake.limiter(path))
    limiter = RateLimiter(path, 3.0, patience=0.1, clock=fake.clock, sleep=fake.sleep)
    fake.sleeps.clear()
    with closing(sqlite3.connect(path, isolation_level=None)) as other:
        other.execute("BEGIN EXCLUSIVE")
        with pytest.raises(SourceError) as caught, limiter.slot():
            pytest.fail("ran without the lock")
    assert str(caught.value) == BUSY
    assert fake.sleeps == []


def test_a_broken_file_is_reported_without_its_path(fake: FakeTime, path: Path) -> None:
    path.parent.mkdir()
    path.write_bytes(b"not a database, " * 100)
    with pytest.raises(SourceError) as caught, fake.limiter(path).slot():
        pytest.fail("ran without the lock")
    assert str(caught.value) == "The arXiv rate limit file could not be used (DatabaseError)."


def test_an_unusable_folder_is_reported_without_its_path(fake: FakeTime, tmp_path: Path) -> None:
    (tmp_path / "file").write_text("")
    with pytest.raises(SourceError) as caught, fake.limiter(tmp_path / "file" / "l.db").slot():
        pytest.fail("ran without the lock")
    assert str(caught.value).startswith("The arXiv rate limit file could not be used (")
    assert str(tmp_path) not in str(caught.value)


def test_folder_and_file_are_private(fake: FakeTime, path: Path) -> None:
    fake.waited(fake.limiter(path))
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_time_and_sleep_are_looked_up_at_call_time(
    fake: FakeTime, path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    limiter = RateLimiter(path, 3.0)
    monkeypatch.setattr(time, "time", fake.clock)
    monkeypatch.setattr(time, "sleep", fake.sleep)
    fake.waited(limiter)
    assert fake.waited(limiter) == pytest.approx(3)


@pytest.mark.parametrize("statement", ["INSERT", "COMMIT"])
@pytest.mark.parametrize("error", [None, ValueError, KeyboardInterrupt])
def test_a_time_that_cannot_be_saved_is_waited_out_under_the_lock(
    fake: FakeTime,
    path: Path,
    monkeypatch: pytest.MonkeyPatch,
    statement: str,
    error: type[BaseException] | None,
) -> None:
    class Failing(sqlite3.Connection):
        def execute(self, sql: str, parameters: Any = ()) -> sqlite3.Cursor:
            if sql.startswith(statement):
                raise sqlite3.OperationalError(f"disk I/O error at {path}")
            return super().execute(sql, parameters)

    real_connect = sqlite3.connect
    held: list[bool] = []

    def sleep(seconds: float) -> None:
        if seconds:  # not the wait before the request
            with closing(real_connect(path, timeout=0, isolation_level=None)) as other:
                try:
                    other.execute("BEGIN EXCLUSIVE")
                    held.append(False)
                except sqlite3.OperationalError:
                    held.append(True)
        fake.sleep(seconds)

    monkeypatch.setattr(sqlite3, "connect", partial(real_connect, factory=Failing))
    limiter = RateLimiter(path, 3.0, clock=fake.clock, sleep=sleep)

    def request() -> None:
        with limiter.slot():
            limiter.back_off(30)
            if error:
                raise error

    with pytest.raises(error or SourceError) as caught:
        request()
    assert fake.sleeps == [0, 30]
    assert held == [True]
    if not error:
        assert str(caught.value) == (
            "The arXiv rate limit file could not be used (OperationalError)."
        )
        assert caught.value.__context__ is None


def test_an_existing_file_is_never_opened(
    fake: FakeTime, path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Closing any other handle to the file would drop SQLite's locks in this process."""
    fake.waited(fake.limiter(path))
    real_open = os.open
    opened: list[str] = []

    def spy(file: str, flags: int, mode: int = 0o777) -> int:
        handle = real_open(file, flags, mode)
        opened.append(str(file))
        return handle

    def refuse(*_: object) -> None:
        raise OSError("utime refused")  # makes a plain touch() fall back to opening

    monkeypatch.setattr(os, "open", spy)
    monkeypatch.setattr(os, "utime", refuse)
    fake.waited(fake.limiter(path))
    assert str(path) not in opened


def test_ctrl_c_works_while_queued(fake: FakeTime, path: Path) -> None:
    fake.waited(fake.limiter(path))
    limiter = RateLimiter(path, 3.0, patience=10, clock=fake.clock, sleep=fake.sleep)

    def interrupt(*_: object) -> None:
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGALRM, interrupt)
    try:
        with closing(sqlite3.connect(path, isolation_level=None)) as other:
            other.execute("BEGIN EXCLUSIVE")
            start = time.monotonic()
            signal.setitimer(signal.ITIMER_REAL, 0.1)
            with pytest.raises(KeyboardInterrupt), limiter.slot():
                pytest.fail("ran without the lock")
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
    assert time.monotonic() - start < 3


def test_a_queued_slot_keeps_trying_until_the_lock_is_free(fake: FakeTime, path: Path) -> None:
    fake.waited(fake.limiter(path))
    limiter = RateLimiter(path, 3.0, patience=30, clock=fake.clock, sleep=fake.sleep)
    with closing(sqlite3.connect(path, isolation_level=None, check_same_thread=False)) as other:
        other.execute("BEGIN EXCLUSIVE")
        release = threading.Timer(1.2, other.rollback)
        release.start()
        start = time.monotonic()
        fake.waited(limiter)
        release.join()
    assert time.monotonic() - start >= 1.1


def test_a_reported_error_carries_no_path(fake: FakeTime, tmp_path: Path) -> None:
    (tmp_path / "file").write_text("")
    with pytest.raises(SourceError) as caught, fake.limiter(tmp_path / "file" / "l.db").slot():
        pytest.fail("ran without the lock")
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
