"""profile/notes.py: notes for local matching, and the cleaned copy a model may see."""

import os
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from delta_radar.profile.model import Profile
from delta_radar.profile.notes import Notes, read_notes

CANARY = "DRADARCANARY"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "work" / "zebra-mill"
    folder.mkdir(parents=True)
    return folder


def profile(**fields) -> Profile:
    return Profile(**{"name": "quokka lab", **fields})


def test_no_notes(root):
    assert read_notes(root, profile()) == Notes("", "", ())


def test_notes_and_files_are_joined(root):
    (root / "a.md").write_text("\ufeffdense retrieval\n", encoding="utf-8")
    (root / "b.txt").write_bytes(b"chunking \xff text")
    notes = read_notes(root, profile(notes="reranking", notes_files=("a.md", "b.txt")))
    assert notes.raw == "reranking\n\ndense retrieval\n\n\nchunking \ufffd text"
    assert "reranking\n\ndense retrieval" in notes.clean
    assert notes.warnings == ()


def test_clean_holds_no_code_path_or_secret(root):
    (root / "a.md").write_text(
        f"We study reranking in src/{CANARY}/x.py and `{CANARY}_store`.\n"
        f"password: {CANARY}\n"
        f"def {CANARY}(x):\n",
        encoding="utf-8",
    )
    notes = read_notes(root, profile(notes_files=("a.md",)))
    assert CANARY in notes.raw
    assert CANARY not in notes.clean
    assert "We study reranking" in notes.clean


CODE_NOTES = (
    "about reranking\r\n"
    f"    run({CANARY})\n"
    f"\t{CANARY} here\n"
    f"import {CANARY}\n"
    f"x = {CANARY}\n"
    f"for {CANARY} in items:\n"
    "\n"
    "also chunking\n"
)


def test_the_same_text_is_cleaned_the_same_in_the_field_and_in_a_file(root):
    (root / "a.md").write_bytes(CODE_NOTES.encode())
    typed = read_notes(root, profile(notes=CODE_NOTES))
    filed = read_notes(root, profile(notes_files=("a.md",)))
    assert typed.clean == filed.clean == "about reranking\n\nalso chunking"


def test_an_unclosed_fence_does_not_swap_code_into_the_next_text(root):
    (root / "a.md").write_text("dense retrieval\n```\nalpha", encoding="utf-8")
    (root / "b.md").write_text(f"```\n{CANARY} plain words\n", encoding="utf-8")
    (root / "c.md").write_text("late interaction", encoding="utf-8")
    listed = ("a.md", "b.md", "c.md")
    notes = read_notes(root, profile(notes=f"reranking\n~~~\n{CANARY}", notes_files=listed))
    assert CANARY not in notes.clean
    assert notes.clean == "reranking\n\ndense retrieval\n\nlate interaction"


def test_a_resolved_folder_name_is_private_too(root, monkeypatch):
    monkeypatch.chdir(root)
    notes = read_notes(Path(), profile(notes="Zebra Mill does reranking"))
    assert notes.clean == "does reranking"


names = st.from_regex(r"[b-df-hj-np-tv-z]{3}[aeiou][b-df-hj-np-tv-z]{3}", fullmatch=True)


@given(
    name=names,
    folder=names,
    separator=st.sampled_from([" ", "-", "_", ""]),
    shape=st.sampled_from([str.lower, str.upper, str.title]),
)
def test_clean_never_holds_the_profile_or_folder_name(
    tmp_path_factory, name, folder, separator, shape
):
    root = tmp_path_factory.mktemp("zz") / f"{folder}-{name}x"
    root.mkdir()
    written = shape(f"{folder}{separator}{name}x")
    text = f"about {shape(name)} and {written} for reranking"
    clean = read_notes(root, profile(name=name, notes=text)).clean.casefold()
    assert name not in clean
    assert folder not in clean or folder == name
    assert "reranking" in clean


@pytest.mark.parametrize(
    ("length", "expected"),
    [(3999, 3999), (4000, 4000), (4003, 3999), (9000, 3999)],
)
def test_clean_is_cut_at_a_word(root, length, expected):
    text = ("word " * 2000)[: length - 1].rstrip()
    text += "d" * (length - len(text))
    (root / "a.md").write_text(text, encoding="utf-8")
    notes = read_notes(root, profile(notes_files=("a.md",)))
    assert notes.raw == text
    assert len(notes.clean) == expected
    assert text.startswith(notes.clean)


def test_one_endless_word_is_not_cut_in_half(root):
    (root / "a.md").write_text("a" * 5000, encoding="utf-8")
    assert read_notes(root, profile(notes_files=("a.md",))).clean == ""


def test_a_missing_or_refused_file_is_a_warning(root, tmp_path):
    secret = tmp_path / ".ssh" / "id_rsa"
    secret.parent.mkdir()
    secret.write_text(CANARY)
    (root / "key.md").symlink_to(secret)
    (root / "big.md").write_bytes(b"a " * 100_001)
    (root / "good.md").write_text("reranking")
    (root / "locked.md").write_text(CANARY)
    (root / "locked.md").chmod(0)
    listed = (f"{CANARY}.md", "key.md", "big.md", "../x.md", "good.md")
    notes = read_notes(root, profile(notes_files=listed))
    assert notes.raw == "reranking"
    assert [warning.split(":")[0] for warning in notes.warnings] == [
        f"Skipped notes file {n}" for n in (1, 2, 3, 4)
    ]
    assert CANARY not in "".join(notes.warnings)
    if os.name == "posix" and os.getuid() != 0:
        locked = read_notes(root, profile(notes_files=("locked.md",)))
        assert (locked.raw, len(locked.warnings)) == ("", 1)


def test_a_file_of_exactly_the_limit_is_read(root):
    (root / "a.md").write_bytes(b"ab " * 66_666 + b"ab")
    notes = read_notes(root, profile(notes_files=("a.md",)))
    assert (len(notes.raw), notes.warnings) == (200_000, ())
