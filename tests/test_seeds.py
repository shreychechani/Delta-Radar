"""profile/seeds.py: the papers a project already values, from the profile and a .bib file.

A .bib file is untrusted: it may be huge, nested, badly encoded or point elsewhere.
"""

import logging
import unicodedata
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from delta_radar.profile.model import Profile
from delta_radar.profile.seeds import BibPapers, SeedList, read_bibtex, read_seeds
from delta_radar.sources.arxiv import seed_id

CANARY = "DRADARCANARY"
UNREADABLE = "The .bib file could not be read."
LORA = "LoRA: Low-Rank Adaptation of Large Language Models"


def entry(body: str, key: str = "k") -> str:
    return f"@article{{{key},\n{body}\n}}\n"


# --- read_bibtex ---


@pytest.mark.parametrize(
    "body",
    [
        "eprint = {2106.09685}",
        "EPRINT = {arXiv:2106.09685v2},\n archivePrefix = {arXiv}",
        'Eprint = "2106.09685"',
        "url = {https://arxiv.org/abs/2106.09685v2}",
        "URL = {http://arxiv.org/pdf/2106.09685v2.pdf}",
        "doi = {10.48550/arXiv.2106.09685}",
        "journal = {arXiv preprint arXiv:2106.09685v2}",
        "Note = {ARXIV: 2106.09685}",
        "howpublished = {\\url{https://arxiv.org/abs/2106.09685}}",
        "volume = {abs/2106.09685},\n journal = {CoRR},\n url = {arxiv.org/abs/2106.09685}",
        "eprint = {not-an-id},\n note = {arXiv:2106.09685}",
    ],
)
def test_an_arxiv_id_is_found(body: str):
    assert read_bibtex(entry(f"{body},\n title = {{T}}")) == BibPapers(("2106.09685",), (), 0)


def test_old_ids_are_found():
    text = entry("eprint = {hep-th/9901001}", "a") + entry("note = {arXiv:cs/0512001v1}", "b")
    assert read_bibtex(text).ids == ("hep-th/9901001", "cs/0512001")


def test_an_old_id_with_and_without_its_subject_class_is_one_paper():
    text = entry("eprint = {math.GT/0309136}", "a") + entry("note = {arXiv:math/0309136v1}", "b")
    assert read_bibtex(text) == BibPapers(("math/0309136",), (), 0)


@pytest.mark.parametrize(
    "body",
    [
        "eprint = {2113.09685}",  # no month 13
        "note = {arXiv:2106.096859999}",  # too long to be an ID
        "url = {https://example.org/abs/2106.09685}",
        "doi = {10.1145/2106.09685}",
    ],
)
def test_what_is_not_an_arxiv_id_leaves_the_title(body: str):
    assert read_bibtex(entry(f"{body},\n title = {{T}}")) == BibPapers((), ("T",), 0)


@pytest.mark.parametrize(
    ("written", "title"),
    [
        ("{The {BERT} {{Model}}}", "The BERT Model"),
        ('"Quoted title"', "Quoted title"),
        ('{Schr\\"{o}dinger and G\\"odel}', "Schrodinger and Godel"),
        ("{\\emph{Deep} $k$-nearest\n     neighbours}", "Deep k-nearest neighbours"),
        ("{" + "{" * 5_000 + "Deep" + "}" * 5_000 + "}", "Deep"),
    ],
)
def test_titles_are_made_plain(written: str, title: str):
    assert read_bibtex(entry(f"Title = {written}")).titles == (title,)


@pytest.mark.parametrize("written", ["{}", "{  }", "{" + "x" * 301 + "}"])
def test_an_empty_or_long_title_is_dropped(written: str):
    assert read_bibtex(entry(f"title = {written}")) == BibPapers((), (), 0)


def test_string_definitions_are_filled_in():
    text = '@string{pre = "arXiv preprint arXiv:2106.09685"}\n' + entry("journal = pre")
    assert read_bibtex(text).ids == ("2106.09685",)


def test_a_broken_entry_between_two_good_ones_is_counted():
    text = entry("title = {One}", "a") + "@article{b,\n title = {Lost\n" + entry("title={Two}", "c")
    assert read_bibtex(text) == BibPapers((), ("One", "Two"), 1)


@pytest.mark.parametrize(
    "text",
    [
        entry("title = {One}", "a") + entry("title = {Two}", "a"),  # the same key
        entry("title = {One}", "a") + entry("title = {Two},\n title = {Three}", "b"),
    ],
)
def test_a_duplicate_key_is_counted(text: str):
    assert read_bibtex(text) == BibPapers((), ("One",), 1)


def test_a_paper_listed_twice_is_given_once():
    text = entry("eprint={2106.09685}", "a") + entry("eprint={2106.09685v2}", "b")
    text += entry("title={T}", "c") + entry("title={T}", "d")
    assert read_bibtex(text) == BibPapers(("2106.09685",), ("T",), 0)


def test_a_broken_file_logs_nothing(caplog: pytest.LogCaptureFixture):
    with caplog.at_level(logging.DEBUG):
        read_bibtex(f"@article{{{CANARY},\n title = {{{CANARY}\n@article{{x, {CANARY}}}\n")
    assert not caplog.records


def test_a_string_repeated_into_gigabytes_is_refused():
    text = "@string{a = {" + "x" * 1_000_000 + "}}\n"
    text += "".join(entry("title = a", f"k{n}") for n in range(20))
    assert read_bibtex(text) == BibPapers((), (), None)


def test_binary_text_is_refused():
    assert read_bibtex("\ufffd\ufffd@\x00a\x00{\x00") == BibPapers((), (), None)


def test_a_parser_failure_is_not_passed_on(monkeypatch: pytest.MonkeyPatch):
    def explode(*args: object, **kwargs: object) -> None:
        raise MemoryError(CANARY)

    monkeypatch.setattr("delta_radar.profile.seeds.parse_string", explode)
    assert read_bibtex("@a{k}") == BibPapers((), (), None)


_PIECES = st.sampled_from(
    [
        "@article{",
        "@string{",
        "@comment{",
        "@preamble{",
        "@a(",
        "k,",
        "title",
        "eprint",
        "url",
        "=",
        "{",
        "}",
        "(",
        ")",
        '"',
        ",",
        "#",
        "\\",
        "\n",
        " ",
        "arXiv:",
        "2106.09685",
        "arxiv.org/abs/",
        "\x1b",
        "\u202e",
    ]
)


@settings(max_examples=300, deadline=None)
@given(st.lists(_PIECES | st.text(max_size=8), max_size=60).map("".join))
def test_read_bibtex_never_raises_and_gives_only_clean_values(text: str):
    found = read_bibtex(text)
    assert all(seed_id(paper) == paper for paper in found.ids)
    for title in found.titles:
        assert 1 <= len(title) <= 300
        assert not any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} for c in title)
    assert found.failed is None or found.failed >= 0


ids = st.from_regex(
    r"(07(0[4-9]|1[0-2])|(0[89]|1[0-4])(0[1-9]|1[0-2]))\.[0-9]{4}"  # 0704 to 1412
    r"|(1[5-9]|2[0-6])(0[1-9]|1[0-2])\.[0-9]{5}",
    fullmatch=True,
)
words = st.lists(st.from_regex(r"[A-Za-z]{1,10}", fullmatch=True), min_size=1, max_size=6)


@given(ids, words, st.integers(min_value=0, max_value=4), st.sampled_from(["eprint", "EPrint"]))
def test_what_is_written_is_read_back(paper: str, title: list[str], depth: int, field: str):
    braced = "{" * depth + " ".join(title) + "}" * depth
    text = entry(f"{field} = {{{paper}}}", "a") + entry(f"title = {{{braced}}}", "b")
    assert read_bibtex(text) == BibPapers((paper,), (" ".join(title),), 0)


# --- read_seeds ---


def profile(**fields: object) -> Profile:
    return Profile.model_validate({"name": "demo", **fields})


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    return root


def test_profile_seeds_come_first_then_the_bib_file(project: Path):
    text = entry("eprint={1706.03762}", "a") + entry("eprint={2106.09685}", "b")
    (project / "refs.bib").write_text(text + entry("title={No ID}", "c"))
    found = read_seeds(project, profile(seeds=["2106.09685"], bibtex="refs.bib"))
    assert found == SeedList(("2106.09685", "1706.03762"), ("No ID",), ())


def test_no_bib_file(project: Path):
    assert read_seeds(project, profile(seeds=["2106.09685"])) == SeedList(("2106.09685",), (), ())


def test_more_than_200_gives_a_warning(project: Path):
    text = "".join(entry(f"eprint={{2106.{n:05d}}}", f"k{n}") for n in range(150))
    text += "".join(entry(f"title={{Paper {n}}}", f"t{n}") for n in range(60))
    (project / "refs.bib").write_text(text)
    found = read_seeds(project, profile(seeds=["1706.03762"], bibtex="refs.bib"))
    assert (len(found.ids), len(found.titles)) == (151, 49)
    assert found.ids[0] == "1706.03762"
    assert found.warnings == ("Only the first 200 seed papers are used.",)


@pytest.mark.parametrize(
    ("content", "warning"),
    [
        (b"@article{a,\n title={x\n", "1 entry in the .bib file could not be read."),
        (b"@a{a,t={\n@a{b,t={\n", "2 entries in the .bib file could not be read."),
        ("@a{k, title={x}}".encode("utf-16"), UNREADABLE),
    ],
)
def test_a_damaged_bib_file_is_a_warning(project: Path, content: bytes, warning: str):
    (project / "refs.bib").write_bytes(content)
    found = read_seeds(project, profile(seeds=["2106.09685"], bibtex="refs.bib"))
    assert found == SeedList(("2106.09685",), (), (warning,))


def test_a_latin_1_file_still_gives_its_ids(project: Path):
    text = "@a{k, author={Ren\u00e9}, eprint={2106.09685}}"
    (project / "refs.bib").write_bytes(text.encode("latin-1"))
    assert read_seeds(project, profile(bibtex="refs.bib")).ids == ("2106.09685",)


def test_a_byte_order_mark_is_ignored(project: Path):
    (project / "refs.bib").write_text(entry("eprint={2106.09685}"), encoding="utf-8-sig")
    assert read_seeds(project, profile(bibtex="refs.bib")).ids == ("2106.09685",)


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("missing.bib", "no such file"),
        ("../outside.bib", "hidden files and folders are not read"),
        ("link.bib", "the file is not inside the project folder"),
        (".hidden.bib", "hidden files and folders are not read"),
        ("folder.bib", "it is not a normal file"),
        ("huge.bib", "the file is too large"),
    ],
)
def test_a_refused_bib_file_is_a_warning(project: Path, name: str, reason: str):
    secret = entry("eprint={1706.03762}")
    (project.parent / "outside.bib").write_text(secret)
    (project / "link.bib").symlink_to(project.parent / "outside.bib")
    (project / ".hidden.bib").write_text(secret)
    (project / "folder.bib").mkdir()
    (project / "huge.bib").write_bytes(b" " * 2_000_001)

    found = read_seeds(project, profile(seeds=["2106.09685"], bibtex=name))

    assert found == SeedList(("2106.09685",), (), (f"Skipped the .bib file: {reason}.",))


def test_an_absolute_path_is_refused(project: Path):
    outside = project.parent / "outside.bib"
    outside.write_text(entry("eprint={1706.03762}"))
    found = read_seeds(project, profile(bibtex=str(outside)))
    assert found.ids == ()
    assert found.warnings == (
        "Skipped the .bib file: the file name must be relative to the project folder.",
    )
