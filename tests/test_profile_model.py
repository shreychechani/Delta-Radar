"""profile/model.py: the profile file, the scan file, the registry, and hostile folders."""

import contextlib
import json
import os
import stat
import traceback
from datetime import UTC, datetime
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from delta_radar.profile.model import (
    Profile,
    ProfileError,
    Registered,
    create_profile,
    find_root,
    load_profile,
    load_scan,
    profile_path,
    project_file,
    register,
    registered,
    save_scan,
    scan_path,
)
from delta_radar.profile.repo_scan import Hit, Kind, RepoScan
from delta_radar.sources.base import clean_text
from delta_radar.taxonomy.loader import load_taxonomy, normalize_package

CANARY = "DRADARCANARY"
NOW = datetime(2030, 1, 2, 3, 4, 5, tzinfo=UTC)

# Line breaks, indentation and characters that are dropped: what the notes cleaner works on.
note_texts = st.lists(
    st.one_of(
        st.characters(),
        st.sampled_from(
            ["\n", "\r\n", "\r", "\t", "    ", " ", "\x0c", "\x00", "\u2028", "\u200b", "\x85"]
        ),
    ),
    max_size=300,
).map("".join)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "work" / "my-rag-app"
    folder.mkdir(parents=True)
    return folder


def write(root: Path, text: str | bytes) -> None:
    path = profile_path(root)
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)


def assert_hidden(error: BaseException, secret: str) -> None:
    """The secret is nowhere in the exception chain."""
    chain: BaseException | None = error
    while chain is not None:
        assert secret not in str(chain)
        assert secret not in repr(chain)
        chain = chain.__cause__ or chain.__context__
    assert secret not in "".join(traceback.format_exception(error))


def error_for(root: Path, text: str | bytes) -> str:
    write(root, text)
    with pytest.raises(ProfileError) as info:
        load_profile(root)
    assert_hidden(info.value, CANARY)
    message = str(info.value)
    assert message.startswith(".delta/profile.yaml: ")
    return message


def test_paths(root):
    assert profile_path(root) == root / ".delta" / "profile.yaml"
    assert scan_path(root) == root / ".delta" / "scan.json"


# --- loading ---


def test_a_full_profile(root):
    write(
        root,
        """
name: "  my \t app "
notes: |
  speeding up
  reranking
notes_files: [notes.md, docs/plan.TXT]
seeds: [2410.12340, "https://arxiv.org/abs/2106.09685v2", hep-th/9901001]
bibtex: refs.bib
trusted_authors: [Ada  Lovelace]
trusted_venues: [NeurIPS]
techniques: {reranking: 0.9, "state space tokenizer": 0.7, tokenization: 0}
""",
    )
    assert load_profile(root) == Profile(
        name="my app",
        notes="speeding up\nreranking",
        notes_files=("notes.md", "docs/plan.TXT"),
        seeds=("2410.12340", "2106.09685", "hep-th/9901001"),
        bibtex="refs.bib",
        trusted_authors=("Ada Lovelace",),
        trusted_venues=("NeurIPS",),
        techniques={"reranking": 0.9, "state space tokenizer": 0.7, "tokenization": 0.0},
    )


def test_blank_fields_mean_none(root):
    write(
        root,
        "name: x\nnotes:\nnotes_files:\nseeds:\nbibtex:\ntrusted_authors:\n"
        "trusted_venues:\ntechniques:\n",
    )
    assert load_profile(root) == Profile(name="x")


def test_a_byte_order_mark_is_read(root):
    write(root, "\ufeffname: x\n".encode())
    assert load_profile(root).name == "x"


def test_no_profile(root):
    with pytest.raises(ProfileError, match="no such file"):
        load_profile(root)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", "name: Field required"),
        (f"- {CANARY}\n", "not a list of settings"),
        (f"{CANARY}\n", "not a list of settings"),
        (f"name: x\nname: {CANARY}\n", "line 2: this key appears twice"),
        (f"name: &a {CANARY}\nnotes: *a\n", "line 2: aliases are not supported"),
        (f"name: [{CANARY}\n", "is not valid YAML"),
        ("name: x\n" + "#" * 70_000, "is too large"),
        (f"name: x\n{CANARY}: 1\n", "?: Extra inputs are not permitted"),
        ("name: x\nthreshold: 1\n", "threshold: Extra inputs are not permitted"),
        (f"name: [{CANARY}]\n", "name: "),
        (f"name: x\nseeds: 2106.09685 {CANARY}\n", "seeds: "),
        (f"name: x\nseeds: [2106.09685, 2201.00001, {CANARY}]\n", "seeds: not an arXiv ID (item 3)"),
        ("name: x\nseeds: [2113.00001]\n", "seeds: not an arXiv ID (item 1)"),
        ("name: x\nseeds: [nope/9901001]\n", "seeds: not an arXiv ID (item 1)"),
        (f"name: x\nseeds: [{'1' * 5000}]\n", "seeds: "),
        (f"name: x\nnotes_files: [{CANARY}.pdf]\n", "notes_files: "),
        (f"name: x\nbibtex: {CANARY}.txt\n", "bibtex: "),
        (f"name: x\ntechniques: {{reranking: {CANARY}}}\n", "techniques: "),
        ("name: x\ntechniques: {reranking: 1.5}\n", "techniques: "),
        ("name: x\ntechniques: {reranking: -0.1}\n", "techniques: "),
        ("name: x\ntechniques: {reranking: nan}\n", "techniques: "),
        ("name: x\ntechniques: {reranking: inf}\n", "techniques: "),
        ("name: x\ntechniques: {reranking: }\n", "techniques: "),
        (f"name: x\ntechniques: {{{CANARY}_x: 1}}\n", "techniques: use a name from the list"),
        (f"name: x\ntechniques: {{'{CANARY} a b.py': 1}}\n", "techniques: use a name from the list"),
        (f"name: x\ntechniques: {{'{CANARY}{'a' * 60}': 1}}\n", "techniques: use a name from the list"),
        ("name: x\ntechniques: {ab: 1}\n", "techniques: use a name from the list"),
        ("name: x\ntechniques: {GraphDRADARCANARY: 1}\n", "techniques: use a name from the list"),
        ("name: x\ntechniques: {'aaa  b': 1, 'aaa b': 0}\n", "techniques: a name appears twice"),
    ],
)  # fmt: skip
def test_bad_profiles(root, text, expected):
    assert expected in error_for(root, text)


def test_bytes_that_are_not_text(root):
    assert "is not UTF-8 text" in error_for(root, b"name: \xff\xfe")


@pytest.mark.parametrize(
    ("field", "good", "bad"),
    [
        ("name", "a" * 60, "a" * 61),
        ("name", "a", "  "),
        ("notes", "a" * 2000, "a" * 2001),
        ("notes_files", ["a.md", "b.txt", "c.rst", "d.org", "e.md"], ["a.md"] * 6),
        ("seeds", ["2106.09685"] * 200, ["2106.09685"] * 201),
        ("trusted_authors", ["a" * 80] * 50, ["a"] * 51),
        ("trusted_authors", ["a"], ["a" * 81]),
        ("trusted_venues", ["a" * 80] * 50, ["a"] * 51),
        ("trusted_venues", ["a"], [""]),
        ("techniques", {f"term {i}": 1 for i in range(100)}, {f"term {i}": 1 for i in range(101)}),
        ("techniques", {"abc": 0, "a" * 60: 1}, {"a" * 61: 1}),
    ],
)
def test_each_limit(root, field, good, bad):
    write(root, json.dumps({"name": "x", field: good}))
    load_profile(root)
    assert f"{field}: " in error_for(root, json.dumps({"name": "x", field: bad}))


@pytest.mark.parametrize("key", ["my-rag-app", "my rag app", "My Rag App"])
def test_a_technique_called_like_the_folder_is_refused(root, key):
    message = error_for(root, f"name: x\ntechniques: {{'{key}': 1}}\n")
    assert "techniques: use a name from the list or plain words" in message
    assert key not in message
    with pytest.raises(ProfileError, match="plain words"):
        create_profile(root.parent / "my-rag-app", Profile(name="x", techniques={key: 1.0}))


@pytest.mark.parametrize("term", ["C++", "C#"])
def test_a_term_that_would_match_a_lone_letter_never_reaches_the_matcher(root, term):
    assert "plain words" in error_for(root, f"name: x\ntechniques: {{'{term}': 1}}\n")


def test_a_technique_called_like_the_profile_is_refused(root):
    text = "name: zebra lab\ntechniques: {zebra lab: 1}\n"
    assert "plain words" in error_for(root, text)


def test_a_listed_technique_is_allowed_in_a_folder_of_that_name(tmp_path):
    folder = tmp_path / "work" / "reranking"
    folder.mkdir(parents=True)
    write(folder, "name: reranking\ntechniques: {reranking: 1}\n")
    assert load_profile(folder).techniques == {"reranking": 1.0}


def test_notes_keep_lines_and_indentation():
    notes = "\n\n  plan:  \r\n\tcode\u200b\x00 here\r   \nend \n\n"
    assert Profile(name="x", notes=notes).notes == "  plan:\n    code here\n\nend"


@given(text=note_texts)
def test_cleaning_notes_twice_changes_nothing(text):
    once = Profile(name="x", notes=text).notes
    assert Profile(name="x", notes=once).notes == once


def test_only_the_first_problems_are_shown(root):
    seeds = ", ".join(["nope"] * 8)
    message = error_for(root, f"name: x\nseeds: [{seeds}]\n")
    assert "(item 5)" in message
    assert "(item 6)" not in message
    assert message.endswith("; and 3 more")
    assert "more" not in error_for(root, "name: x\nseeds: [a, a, a, a, a]\n")


# --- writing ---


def test_the_template(root):
    create_profile(
        root,
        Profile(name="my-rag-app", notes="speeding up reranking", seeds=("2106.09685",)),
    )
    assert profile_path(root).read_text(encoding="utf-8") == (
        "# Your delta-radar profile. Edit it freely: delta-radar never changes this file.\n"
        "# The name stays on this machine. Notes, technique names, seed titles and trusted names\n"
        "# can be sent to the model you chose. Your code never is.\n"
        'name: "my-rag-app"\n'
        'notes: "speeding up reranking"\n'
        "notes_files: []          # .md, .txt, .rst or .org files in this project\n"
        'seeds: ["2106.09685"]    # arXiv IDs of papers you value\n'
        "bibtex:                  # a .bib file in this project\n"
        "trusted_authors: []\n"
        "trusted_venues: []\n"
        'techniques: {}           # your weights win: {reranking: 0.9, "my own term": 0.7, tokenization: 0}\n'
    )
    assert (root / ".delta" / ".gitignore").read_text(encoding="utf-8") == "*\n"
    if os.name == "posix":
        for name in ("profile.yaml", ".gitignore"):
            assert stat.S_IMODE((root / ".delta" / name).stat().st_mode) == 0o600
    assert sorted(p.name for p in (root / ".delta").iterdir()) == [".gitignore", "profile.yaml"]


def test_an_existing_profile_is_never_overwritten(root):
    write(root, "name: mine\n# my comment\n")
    with pytest.raises(ProfileError, match="already exists"):
        create_profile(root, Profile(name="other"))
    assert profile_path(root).read_text() == "name: mine\n# my comment\n"


@pytest.mark.parametrize("old", ["", "!profile.yaml\n", "*\n!*\n", "*"])
def test_create_rewrites_a_gitignore_that_hides_less(root, old):
    (root / ".delta").mkdir()
    (root / ".delta" / ".gitignore").write_text(old)
    create_profile(root, Profile(name="x"))
    assert (root / ".delta" / ".gitignore").read_text() == "*\n"


def test_a_refused_create_changes_nothing(root):
    write(root, "name: mine\n")
    with pytest.raises(ProfileError, match="already exists"):
        create_profile(root, Profile(name="other"))
    assert [p.name for p in (root / ".delta").iterdir()] == ["profile.yaml"]


def test_a_profile_too_large_to_read_back_is_not_written(root):
    names = tuple("\U000f0000" * 80 for _ in range(50))
    huge = Profile(name="x", trusted_authors=names, trusted_venues=names)
    with pytest.raises(ProfileError, match="too large"):
        create_profile(root, huge)
    assert not profile_path(root).exists()


def valid(text: str) -> str:
    return clean_text(text)


def texts(max_size: int, min_size: int = 0) -> st.SearchStrategy[str]:
    awkward = st.sampled_from(['"', "\\", "#", ":", "{", "]", "&", "*", "\x85", "\u2028", "\ufeff"])
    one = st.one_of(st.characters(), awkward, st.characters(categories=["Co", "Cn"]))
    return (
        st.text(one, max_size=max_size).map(valid).filter(lambda t: min_size <= len(t) <= max_size)
    )


def file_names(*endings: str) -> st.SearchStrategy[str]:
    names = st.builds(lambda stem, end: valid(stem + end), texts(20, 1), st.sampled_from(endings))
    return names.filter(lambda name: os.path.splitext(name)[1] in endings)  # not "..md"


own_terms = st.from_regex(r"qx[a-z]{1,8}( [a-z]{2,8}){0,3}", fullmatch=True)
terms = st.one_of(st.sampled_from(sorted(load_taxonomy().techniques)), own_terms)
seed_ids = st.from_regex(
    r"(07(0[4-9]|1[0-2])|(0[89]|1[0-4])(0[1-9]|1[0-2]))\.[0-9]{4}"  # 0704 to 1412
    r"|(1[5-9]|[2-9][0-9])(0[1-9]|1[0-2])\.[0-9]{5}"
    r"|hep-th/99(0[1-9])[0-9]{3}",
    fullmatch=True,
)

profiles = st.builds(
    Profile,
    name=texts(60, 1).filter(lambda t: not t.casefold().startswith("qx")),
    notes=note_texts,
    notes_files=st.lists(file_names(".md", ".txt", ".rst", ".org"), max_size=5).map(tuple),
    seeds=st.lists(seed_ids, max_size=5).map(tuple),
    bibtex=st.none() | file_names(".bib"),
    trusted_authors=st.lists(texts(80, 1), max_size=3).map(tuple),
    trusted_venues=st.lists(texts(80, 1), max_size=3).map(tuple),
    techniques=st.dictionaries(terms, st.floats(0, 1), max_size=5),
)


@given(profile=profiles)
def test_load_gives_back_what_was_created(tmp_path_factory, profile):
    folder = tmp_path_factory.mktemp("zz")
    try:
        create_profile(folder, profile)
    except ProfileError as error:
        # The only profile refused: a technique that is also the profile's name.
        assert "plain words" in str(error)  # noqa: PT017
        return
    assert load_profile(folder) == profile


@given(data=st.binary(max_size=300) | st.text(max_size=300).map(lambda t: t.encode()))
def test_any_bytes_load_or_fail_cleanly(tmp_path_factory, data):
    folder = tmp_path_factory.mktemp("zz")
    write(folder, data)
    with contextlib.suppress(ProfileError):
        load_profile(folder)


@pytest.mark.parametrize(
    "text",
    [
        "name: " + "[" * 30_000,
        "? [a, b]\n: c\n",
        "name: x\ntechniques: {[a]: 1}\n",
        "name: x\ntechniques: [1]\n",
        "name: x\ntrusted_authors: {a: b}\n",
        "name: x\ntrusted_authors: [[a]]\n",
        'name: "\\UFFFFFFFF"\n',
        "name: x\x00\n",
    ],
)
def test_odd_shapes_fail_cleanly(root, text):
    error_for(root, text)


# --- links and other odd files ---


@pytest.fixture
def private(tmp_path: Path) -> Path:
    path = tmp_path / ".ssh" / "id_rsa"
    path.parent.mkdir()
    path.write_text(f"name: {CANARY}\n")
    return path


def test_a_linked_profile_is_refused(root, private):
    (root / ".delta").mkdir()
    profile_path(root).symlink_to(private)
    with pytest.raises(ProfileError, match="link") as info:
        load_profile(root)
    assert_hidden(info.value, CANARY)
    with pytest.raises(ProfileError, match="link"):
        create_profile(root, Profile(name="x"))
    assert private.read_text() == f"name: {CANARY}\n"


def test_a_linked_delta_folder_is_refused(root, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "profile.yaml").write_text("name: theirs\n")
    (root / ".delta").symlink_to(elsewhere)
    for call in (
        lambda: load_profile(root),
        lambda: create_profile(root, Profile(name="x")),
        lambda: save_scan(root, SCAN, at=NOW),
    ):
        with pytest.raises(ProfileError, match="link"):
            call()
    (elsewhere / "scan.json").write_text(json.dumps({"at": NOW.isoformat(), "scan": {"files": 0, "complete": True, "hits": []}}))  # fmt: skip
    assert load_scan(root) is None
    assert sorted(p.name for p in elsewhere.iterdir()) == ["profile.yaml", "scan.json"]


def test_a_linked_gitignore_is_replaced_not_written_through(root, private):
    (root / ".delta").mkdir()
    (root / ".delta" / ".gitignore").symlink_to(private)
    create_profile(root, Profile(name="x"))
    assert not (root / ".delta" / ".gitignore").is_symlink()
    assert private.read_text() == f"name: {CANARY}\n"


@pytest.mark.parametrize("make", [lambda p: p.mkdir(), lambda p: os.mkfifo(p)])
def test_a_profile_that_is_not_a_file(root, make):
    (root / ".delta").mkdir()
    make(profile_path(root))
    with pytest.raises(ProfileError, match="not a normal file"):
        load_profile(root)
    assert load_scan(root) is None


def test_delta_that_is_a_file(root):
    (root / ".delta").write_text("x")
    with pytest.raises(ProfileError):
        load_profile(root)
    with pytest.raises(ProfileError):
        create_profile(root, Profile(name="x"))
    with pytest.raises(ProfileError):
        save_scan(root, SCAN, at=NOW)
    assert load_scan(root) is None


# --- scan.json ---

SCAN = RepoScan(
    files=3,
    complete=True,
    hits=(Hit(slug="reranking", kind="symbol", term="CrossEncoder", files=2),),
)


def test_a_scan_is_saved_and_read_back(root):
    assert load_scan(root) is None
    save_scan(root, SCAN, at=NOW)
    assert load_scan(root) == (SCAN, NOW)
    assert (root / ".delta" / ".gitignore").read_text() == "*\n"
    save_scan(root, SCAN.model_copy(update={"files": 4}), at=NOW)
    loaded = load_scan(root)
    assert loaded is not None
    assert loaded[0].files == 4


def test_a_linked_scan_file_leaves_its_target_alone(root, private):
    (root / ".delta").mkdir()
    scan_path(root).symlink_to(private)
    assert load_scan(root) is None
    save_scan(root, SCAN, at=NOW)
    assert private.read_text() == f"name: {CANARY}\n"
    assert not scan_path(root).is_symlink()
    assert load_scan(root) == (SCAN, NOW)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"{",
        b"[]",
        b"null",
        b"\xff\xfe",
        b"[" * 500_000,
        b'{"at": "2030-01-02T03:04:05", "scan": {"files": 0, "complete": true, "hits": []}}',
        b'{"at": "2030-01-02T03:04:05Z", "scan": {"files": 0, "complete": true}}',
        b'{"at": "2030-01-02T03:04:05Z", "scan": {"files": 0, "complete": true, "hits": []}, "x": 1}',
        b'{"at": 1, "scan": []}',
        b'{"files": ' + b"9" * 10_000 + b"}",
        b" " * 2_000_000,
    ],
)
def test_a_bad_scan_file_counts_as_none(root, data):
    (root / ".delta").mkdir()
    scan_path(root).write_bytes(data)
    assert load_scan(root) is None


def every_hit() -> list[Hit]:
    """Each thing a real scan can report."""
    hits = []
    for slug, technique in load_taxonomy().techniques.items():
        terms: list[tuple[Kind, str]] = [
            *(("import", normalize_package(name)) for name in technique.packages),
            *(("declared", normalize_package(name)) for name in technique.packages),
            *(("import", name) for name in technique.npm),
            *(("declared", name) for name in technique.npm),
            *(("symbol", name) for name in technique.symbols),
            *(("model", start) for start in technique.models),
            ("readme", "README"),
        ]
        hits += [Hit(slug=slug, kind=kind, term=term, files=0) for kind, term in terms]
    return hits


def test_everything_a_scan_can_report_is_read_back(root):
    scan = RepoScan(files=0, complete=False, hits=tuple(every_hit()))
    save_scan(root, scan, at=NOW)
    assert load_scan(root) == (scan, NOW)


@pytest.mark.parametrize(
    "change",
    [
        {"slug": CANARY},
        {"slug": "lora"},  # listed, but CrossEncoder is not its term
        {"term": CANARY},
        {"term": "README"},  # only for kind readme
        {"term": "crossencoder"},
        {"kind": "readme"},
        {"kind": "model"},
        {"kind": "import"},
        {"files": -1},
    ],
)
def test_a_scan_naming_anything_else_counts_as_none(root, change):
    hit = SCAN.hits[0].model_copy(update=change)
    save_scan(root, SCAN.model_copy(update={"hits": (SCAN.hits[0], hit)}), at=NOW)
    assert load_scan(root) is None


def test_a_negative_file_count_counts_as_none(root):
    save_scan(root, SCAN.model_copy(update={"files": -1}), at=NOW)
    assert load_scan(root) is None


# --- finding the project ---


def test_find_root(tmp_path, root):
    deeper = root / "a" / "b"
    deeper.mkdir(parents=True)
    assert find_root(deeper) is None
    write(root, "name: x\n")
    assert find_root(deeper) == root.resolve()
    assert find_root(root) == root.resolve()


def test_find_root_never_returns_home_or_above(tmp_path, monkeypatch):
    home = tmp_path / "users" / "me"
    other = tmp_path / "users" / "other"
    for folder in (home, other):
        folder.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    write(home, "name: home\n")
    write(tmp_path / "users", "name: above\n")
    assert find_root(home) is None
    assert find_root(other) is None
    write(other, "name: mine\n")
    assert find_root(other) == other.resolve()


@pytest.mark.parametrize("app", [".claude", ".codex", ".Gemini", ".agents", ".cursor"])
def test_find_root_stays_out_of_ai_app_folders(tmp_path, root, app):
    inside = root / app / "skills"
    inside.mkdir(parents=True)
    write(root / app, "name: theirs\n")
    assert find_root(inside) is None
    assert find_root(root / app) is None
    write(root, "name: mine\n")
    assert find_root(inside) == root.resolve()


def test_find_root_in_a_worktree(root):
    worktree = root / ".claude" / "worktrees" / "wt"
    (worktree / "src").mkdir(parents=True)
    write(worktree, "name: x\n")
    assert find_root(worktree / "src") == worktree.resolve()


def test_find_root_never_looks_inside_an_ai_app_folder_in_home(tmp_path, root):
    theirs = tmp_path / ".claude" / "projects" / "p"
    theirs.mkdir(parents=True)
    write(theirs, "name: theirs\n")
    write(theirs.parent, "name: theirs\n")
    assert find_root(theirs) is None
    (root / "link").symlink_to(theirs)
    assert find_root(root / "link") is None


# --- files a profile may point at ---


def refused(root: Path, name: str, suffixes=(".md",), max_bytes: int = 100) -> str:
    with pytest.raises(ProfileError) as info:
        project_file(root, name, suffixes, max_bytes)
    assert_hidden(info.value, CANARY)
    return str(info.value)


def test_a_file_in_the_project(root):
    (root / "docs").mkdir()
    (root / "docs" / "a.MD").write_text("x")
    assert project_file(root, "docs/a.MD", (".md",), 1) == (root / "docs" / "a.MD").resolve()
    (root / "link.md").symlink_to(root / "docs" / "a.MD")
    assert project_file(root, "link.md", (".md",), 1) == (root / "docs" / "a.MD").resolve()


def test_every_refusal(root, tmp_path):
    outside = root.parent / "x.md"
    outside.write_text(CANARY)
    (root / ".env").write_text(CANARY)
    (root / ".hidden").mkdir()
    (root / ".hidden" / "a.md").write_text(CANARY)
    (root / "a.md").write_text("x" * 101)
    (root / "id_rsa").write_text(CANARY)
    (root / "dir.md").mkdir()
    os.mkfifo(root / "pipe.md")
    ssh = tmp_path / ".ssh" / "id_rsa"
    ssh.parent.mkdir()
    ssh.write_text(CANARY)
    (root / "key.md").symlink_to(ssh)
    (root / "out.md").symlink_to(outside)
    (root / "env.md").symlink_to(root / ".env")
    (root / "kind.md").symlink_to(root / "id_rsa")
    (root / "hidden.md").symlink_to(root / ".hidden" / "a.md")
    (root / "up").symlink_to(root.parent)
    (root / "loop.md").symlink_to(root / "loop.md")
    (root / ".dot.md").symlink_to(root / "a.md")

    assert "relative" in refused(root, str(root / "a.md"))
    assert "relative" in refused(root, str(ssh))
    assert "hidden" in refused(root, "../x.md")
    assert "hidden" in refused(root, ".env")
    assert "hidden" in refused(root, ".hidden/a.md")
    assert "hidden" in refused(root, ".dot.md", max_bytes=200)
    assert "hidden" in refused(root, "env.md")
    assert "hidden" in refused(root, "hidden.md")
    assert "not inside" in refused(root, "key.md")
    assert "not inside" in refused(root, "out.md")
    assert "not inside" in refused(root, "up/x.md")
    assert "kind of file" in refused(root, "kind.md")
    assert "kind of file" in refused(root, "id_rsa")
    assert "too large" in refused(root, "a.md")
    assert "not a normal file" in refused(root, "dir.md")
    assert "not a normal file" in refused(root, "pipe.md")
    assert "no such file" in refused(root, f"{CANARY}.md")
    refused(root, "loop.md")
    refused(root, "a\x00.md")
    refused(root, "a" * 5000 + ".md")
    refused(root, "")


# --- the registry ---


def registry(tmp_path: Path) -> Path:
    return tmp_path / ".config" / "delta" / "profiles.json"


def test_registry(tmp_path):
    folders = [tmp_path / name for name in ("a", "b", "c")]
    for folder in folders:
        folder.mkdir()
    assert registered() == []
    assert [register(folder) for folder in folders] == ["p1", "p2", "p3"]
    assert register(folders[1]) == "p2"
    (tmp_path / "also-b").symlink_to(folders[1])
    assert register(tmp_path / "also-b") == "p2"
    assert registered()[1] == Registered("p2", folders[1].resolve())
    data = json.loads(registry(tmp_path).read_text())
    assert data["next"] == 4
    assert data["profiles"][0] == {"ref": "p1", "folder": str(folders[0].resolve())}
    if os.name == "posix":
        assert stat.S_IMODE(registry(tmp_path).stat().st_mode) == 0o600


def test_refs_survive_removal_of_a_middle_entry(tmp_path):
    for name in "abc":
        register(tmp_path / name)
    data = json.loads(registry(tmp_path).read_text())
    del data["profiles"][1]
    registry(tmp_path).write_text(json.dumps(data))
    assert [entry.ref for entry in registered()] == ["p1", "p3"]
    assert register(tmp_path / "b") == "p4"
    assert register(tmp_path / "c") == "p3"


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"{",
        b"[]",
        b"\xff",
        b"[" * 500_000,
        b'{"next": 1}',
        b'{"next": "x", "profiles": []}',
        b'{"next": 2, "profiles": [{"ref": "my-app", "folder": "/a"}]}',
        b'{"next": 2, "profiles": [{"ref": "p2", "folder": "/a"}]}',
        b'{"next": 3, "profiles": [{"ref": "p1", "folder": "/a"}, {"ref": "p1", "folder": "/b"}]}',
        b'{"next": 2, "profiles": [{"ref": "p1", "folder": "relative"}]}',
        b" " * 2_000_000,
    ],
)
def test_a_damaged_registry_is_left_alone(tmp_path, data):
    registry(tmp_path).parent.mkdir(parents=True)
    registry(tmp_path).write_bytes(data)
    for call in (registered, lambda: register(tmp_path)):
        with pytest.raises(ProfileError, match=r"profiles\.json") as info:
            call()
        assert "Fix the file" in str(info.value)
        assert "delete it and" not in str(info.value)
    assert registry(tmp_path).read_bytes() == data


def test_a_registry_that_cannot_be_written(tmp_path):
    (tmp_path / ".config").write_text("x")
    with pytest.raises(ProfileError, match=r"profiles\.json"):
        register(tmp_path)


@pytest.mark.parametrize(
    ("key", "slug"),
    [
        ("Reranking", "reranking"),
        ("RERANKING", "reranking"),
        ("Vector database", "vector-databases"),
        ("vector databases", "vector-databases"),
        ("Retrieval-augmented generation", "rag"),
    ],
)
@pytest.mark.parametrize("weight", [0, 0.9])
def test_a_technique_written_as_its_name_becomes_the_slug(root, key, slug, weight):
    write(root, f"name: x\ntechniques: {{{key}: {weight}}}\n")
    loaded = load_profile(root)
    assert loaded.techniques == {slug: weight}


def test_an_alias_stays_your_own_term():
    profile = Profile(name="x", techniques={"re-ranker": 0.5})
    assert profile.techniques == {"re-ranker": 0.5}


def test_one_technique_named_two_ways_appears_twice(root):
    text = "name: x\ntechniques: {reranking: 0, Reranking: 0.8}\n"
    assert "techniques: a name appears twice" in error_for(root, text)


def test_a_new_ref_is_above_every_ref_already_taken(tmp_path: Path) -> None:
    for name in ("a", "b", "c"):
        (tmp_path / name).mkdir()

    assert register(tmp_path / "a", taken={"p7", "p2", "my-project", "p"}) == "p8"
    assert register(tmp_path / "b") == "p9"
    assert register(tmp_path / "c", taken={"p3"}) == "p10"
    assert register(tmp_path / "a", taken={"p20"}) == "p8"  # the same folder keeps its ref
