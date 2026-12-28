"""The Markdown digest: the wording, the escaping and the file."""

import os
import re
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from delta_radar.deliver.markdown import escape, render_radar
from delta_radar.profile.model import ProfileError, save_digest
from delta_radar.radar import Pick, RadarResult
from delta_radar.sources.base import clean_text

MADE = datetime(2030, 1, 31, 12, tzinfo=UTC)
NAME = "radar-2030-01-31.md"
OPINION = "(model's opinion, not checked against the paper)"
SPECIAL = "\\`*_[]<>#|~&!@"


@pytest.fixture(autouse=True)
def _utc(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def make_pick(paper_id: str = "2512.01234", **fields: Any) -> Pick:
    values: dict[str, Any] = {
        "paper_id": paper_id,
        "title": "Late-interaction rerankers",
        "abstract": "We study rerankers.",
        "published": MADE,
        "code_url": "https://github.com/x/y",
        "why": "Matches your work on: reranking",
        "why_is_local": True,
        "matched": ("reranking",),
        "score": 0.9,
        "trusted": (),
    }
    return Pick.model_validate(values | fields)


def make_result(*picks: Pick, **fields: Any) -> RadarResult:
    values: dict[str, Any] = {
        "ref": "p1",
        "name": "my-rag-app",
        "run_id": "abc",
        "made_at": MADE,
        "start": MADE - timedelta(days=7),
        "days": 7,
        "ranked_by": "basic",
        "considered": 412,
        "picks": picks,
    }
    return RadarResult.model_validate(values | fields)


def unescaped(text: str) -> str:
    """What is left once every backslash pair is gone."""
    return re.sub(r"\\.", "\0", text)


@given(
    st.text()
    | st.lists(
        st.sampled_from(
            [
                *SPECIAL,
                "://",
                "www.",
                "WWW.",
                "-",
                "+",
                "=",
                " ",
                "\n",
                "\x00",
                "a",
                "1",
                "2030",
                ".",
                ")",
            ]
        )
    ).map("".join)
)
@example("1. a list")
@example("12) a list")
def test_nothing_special_survives_escape(value: str) -> None:
    out = escape(value)
    left = unescaped(out)

    assert not set(left) & set(SPECIAL)
    assert "://" not in left
    assert "www." not in left.lower()
    assert not out.startswith(("-", "+", "="))
    assert not re.match(r"\d{1,9}[.)]", out)  # no numbered list
    assert "\n" not in out
    # Nothing is lost: a reader sees the text as it was.
    assert re.sub(r"\\(.)", r"\1", out) == clean_text(value)


@pytest.mark.parametrize(
    ("given_text", "expected"),
    [
        ("- not a list", r"\- not a list"),
        ("a - b + c = d", "a - b + c = d"),
        ("1. not a list", r"1\. not a list"),
        ("2030) not a list", r"2030\) not a list"),
        ("Section 1. stays", "Section 1. stays"),
        ("see https://x.io and www.x.io", r"see https\://x.io and www\.x.io"),
    ],
)
def test_escape(given_text: str, expected: str) -> None:
    assert escape(given_text) == expected


def test_the_whole_digest() -> None:
    second = make_pick(
        "2512.09999",
        title="A second paper",
        abstract="word " * 200 + "end",
        code_url=None,
        why="It touches your reranking.",
        why_is_local=False,
        trusted=("author", "venue"),
    )
    abstract = " ".join(["word"] * 200 + ["end"])

    shown = render_radar(make_result(make_pick(), second, ranked_by="key:m"))

    assert shown == (
        "# dradar · radar · my-rag-app · week of 24 Jan 2030 · 2 of 412 new papers\n\n"
        "ranked by m (key mode)\n\n"
        "## Late-interaction rerankers\n\n"
        "Matches your work on: reranking\n\n"
        "We study rerankers.\n\n"
        "<https://arxiv.org/abs/2512.01234> · code: <https://github.com/x/y>\n\n"
        "useful: `dradar useful 2512.01234` · skip: `dradar skip 2512.01234`\n\n"
        "## A second paper\n\n"
        f"Why for you: It touches your reranking. {OPINION}\n\n"
        "From an author you trust\n\n"
        "From a venue you trust\n\n"
        f"{abstract}\n\n"
        "<https://arxiv.org/abs/2512.09999>\n\n"
        "useful: `dradar useful 2512.09999` · skip: `dradar skip 2512.09999`\n"
    )


def test_an_empty_digest_says_so() -> None:
    shown = render_radar(make_result())

    assert shown.endswith("Nothing relevant this week. That's the point.\n")


def test_hostile_text_stays_text() -> None:
    hostile = "x](javascript:alert(1)) <script>s()</script> ![i](https://evil.example/p.png)"
    pick = make_pick("other:123", title=hostile, abstract=hostile, why=hostile, code_url=None)

    shown = render_radar(make_result(pick, name=hostile, ranked_by="key:[m](u)"))
    left = unescaped(
        shown.replace("`dradar useful other:123`", "").replace("`dradar skip other:123`", "")
    )

    assert not set(left) & set("[]<>!")
    assert "://" not in left


def test_the_digest_file(tmp_path: Path) -> None:
    path = save_digest(tmp_path, NAME, "first\n")
    save_digest(tmp_path, NAME, "second\n")

    assert path == tmp_path / ".delta" / "digests" / NAME
    assert path.read_text(encoding="utf-8") == "second\n"
    assert (tmp_path / ".delta/.gitignore").read_text() == "*\n"
    assert [p.name for p in path.parent.iterdir()] == [NAME]


@pytest.mark.parametrize("linked", [".delta", ".delta/digests"])
def test_a_linked_folder_is_refused(tmp_path: Path, linked: str) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "project"
    (root / linked).parent.mkdir(parents=True)
    os.symlink(outside, root / linked)

    with pytest.raises(ProfileError, match="is a link"):
        save_digest(root, NAME, "text\n")

    assert list(outside.iterdir()) == []


def test_a_linked_digest_file_is_replaced_not_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("mine", encoding="utf-8")
    (tmp_path / ".delta/digests").mkdir(parents=True)
    os.symlink(outside, tmp_path / ".delta/digests" / NAME)

    save_digest(tmp_path, NAME, "text\n")

    assert outside.read_text(encoding="utf-8") == "mine"


def test_digests_that_is_a_file_is_an_error(tmp_path: Path) -> None:
    (tmp_path / ".delta").mkdir()
    (tmp_path / ".delta/digests").write_text("", encoding="utf-8")

    with pytest.raises(ProfileError):
        save_digest(tmp_path, NAME, "text\n")
