"""profile/build.py: the weight of each technique, and what may leave the machine."""

import json
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from delta_radar.profile.build import (
    ProfileFacts,
    ProfileView,
    Seed,
    _weigh_all,
    facts,
    fingerprint,
    load_view,
    rescan,
)
from delta_radar.profile.model import (
    Profile,
    create_profile,
    load_scan,
    save_scan,
    scan_path,
)
from delta_radar.profile.repo_scan import Hit, Kind, RepoScan
from delta_radar.sources.base import Paper
from delta_radar.store import Store
from delta_radar.taxonomy.loader import load_taxonomy

CANARY = "DRADARCANARY"
NOW = datetime(2030, 1, 2, 3, 4, tzinfo=UTC)
TAXONOMY = load_taxonomy()


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "work" / f"{CANARY}-folder"
    folder.mkdir(parents=True)
    return folder


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    with Store(tmp_path / "delta.db") as opened:
        yield opened


def make_profile(root: Path, **fields: object) -> None:
    create_profile(root, Profile.model_validate({"name": f"{CANARY}-name", **fields}))


def paper(paper_id: str, title: str, abstract: str = "An abstract.") -> Paper:
    return Paper(id=paper_id, source="arxiv", title=title, abstract=abstract, published=NOW)


def hit(slug: str, kind: Kind, term: str, files: int = 1) -> Hit:
    return Hit(slug=slug, kind=kind, term=term, files=files)


def scanned(root: Path, *hits: Hit, files: int = 3) -> None:
    save_scan(root, RepoScan(files=files, complete=True, hits=hits), at=NOW)


def weights(view: ProfileView) -> dict[str, float]:
    return {technique.slug: technique.weight for technique in view.techniques}


def view_of(root: Path, store: Store) -> ProfileView:
    return load_view(root, TAXONOMY, store)[0]


# --- weights ---


def test_one_import_in_one_file(root: Path, store: Store):
    make_profile(root)
    scanned(root, hit("vector-databases", "import", "chromadb"))
    [found] = view_of(root, store).techniques
    assert (found.slug, found.name, found.weight, found.yours, found.why) == (
        "vector-databases",
        "Vector database",
        0.3,
        False,
        ("chromadb",),
    )


def test_a_symbol_a_readme_and_a_model_name_combine(root: Path, store: Store):
    make_profile(root)
    scanned(
        root,
        hit("reranking", "model", "bge-reranker"),
        hit("reranking", "readme", "README"),
        hit("reranking", "symbol", "CrossEncoder", files=2),
    )
    [found] = view_of(root, store).techniques
    # CrossEncoder: 0.6 x (0.5 + 0.1 x 2) = 0.42
    # README:       0.35 x 1             = 0.35
    # model name:   0.5 x (0.5 + 0.1 x 1) = 0.30
    # 1 - 0.58 x 0.65 x 0.70 = 0.7361
    assert found.weight == 0.74
    assert found.why == ("CrossEncoder", "bge-reranker", "README")


def test_of_several_terms_of_one_kind_the_one_with_most_files_counts(root: Path, store: Store):
    make_profile(root)
    scanned(
        root,
        hit("reranking", "symbol", "CohereRerank", files=1),
        hit("reranking", "symbol", "CrossEncoder", files=9),  # reach stops at 5 files
    )
    [found] = view_of(root, store).techniques
    assert (found.weight, found.why) == (0.6, ("CrossEncoder",))


def test_why_holds_four_terms_at_most(root: Path, store: Store):
    make_profile(root, notes="reranking")
    scanned(
        root,
        hit("reranking", "declared", "rerankers"),
        hit("reranking", "import", "flashrank"),
        hit("reranking", "model", "bge-reranker"),
        hit("reranking", "readme", "README"),
        hit("reranking", "symbol", "CrossEncoder"),
    )
    [found] = view_of(root, store).techniques
    assert found.why == ("notes", "CrossEncoder", "flashrank", "bge-reranker")


def test_a_weight_under_0_30_is_left_out(root: Path, store: Store):
    make_profile(root)
    scanned(root, hit("reranking", "import", "flashrank", files=0))  # 0.5 x 0.5 = 0.25
    assert view_of(root, store).techniques == ()


def test_the_25_strongest_are_kept_and_ties_go_by_slug(root: Path, store: Store):
    make_profile(root)
    listed = sorted(s for s, t in TAXONOMY.techniques.items() if t.symbols)[:27]
    weaker, equal = listed[0], listed[1:]
    hits = [hit(s, "symbol", TAXONOMY.techniques[s].symbols[0]) for s in equal]  # 0.36 each
    scanned(root, hit(weaker, "readme", "README"), *hits)  # 0.35
    assert [t.slug for t in view_of(root, store).techniques] == equal[:25]


def test_your_weights_win_zero_hides_and_they_do_not_count_toward_25(root: Path, store: Store):
    listed = sorted(s for s, t in TAXONOMY.techniques.items() if t.symbols)[:27]
    raised, hidden = listed[26], listed[0]
    make_profile(root, techniques={raised: 0.1, hidden: 0, "state space tokenizer": 0.7})
    scanned(root, *[hit(s, "symbol", TAXONOMY.techniques[s].symbols[0]) for s in listed])
    view, taxonomy = load_view(root, TAXONOMY, store)
    found = {t.slug: t for t in view.techniques}
    assert hidden not in found
    assert (found[raised].weight, found[raised].yours, found[raised].why) == (
        0.1,
        True,
        ("your weight",),
    )
    own = found["state space tokenizer"]
    assert (own.name, own.weight, own.yours) == ("state space tokenizer", 0.7, True)
    assert "state space tokenizer" in taxonomy.techniques
    # The 25 computed ones are those you set nothing for.
    assert [t.slug for t in view.techniques if not t.yours] == listed[1:26]
    order = [(-t.weight, t.slug) for t in view.techniques]
    assert order == sorted(order)


def test_a_notes_only_profile(root: Path, store: Store):
    make_profile(root, notes="speeding up reranking")
    view = view_of(root, store)
    assert (view.scanned_files, view.scanned_at) == (None, None)
    assert view.notes == "speeding up reranking"
    [found] = view.techniques
    assert (found.slug, found.weight, found.why) == ("reranking", 0.7, ("notes",))


def test_notes_files_are_matched_as_written_and_shown_cleaned(root: Path, store: Store):
    (root / "notes.md").write_text(f"reranking with {CANARY}_helper()\n")
    make_profile(root, notes_files=["notes.md", "gone.md"])
    view = view_of(root, store)
    assert view.notes == "reranking with"
    assert weights(view) == {"reranking": 0.7}
    assert view.warnings == ("Skipped notes file 2: no such file.",)


def test_a_seeds_only_profile(root: Path, store: Store):
    store.save_papers(
        [
            paper("2401.00001", "A study", "We improve reranking."),
            paper("2401.00002", "Reranking again"),
        ],
        at=NOW,
    )
    (root / "refs.bib").write_text("@article{a,\n title = {Listwise ranking, revisited}\n}\n")
    make_profile(root, seeds=["2401.00001", "2401.00002", "2401.00003"], bibtex="refs.bib")
    view = view_of(root, store)
    assert view.seeds == (
        Seed(id="2401.00001", title="A study"),
        Seed(id="2401.00002", title="Reranking again"),
        Seed(id="2401.00003", title=None),
        Seed(id=None, title="Listwise ranking, revisited"),
    )
    [found] = view.techniques
    # Three of the papers mention it: 0.6 x (0.5 + 0.1 x 3).
    assert (found.slug, found.weight, found.why) == ("reranking", 0.48, ("seed papers",))


def test_a_scan_with_a_term_of_its_own_counts_as_none(root: Path, store: Store):
    make_profile(root)
    scanned(root, hit("reranking", "symbol", f"{CANARY}Encoder"))
    view = view_of(root, store)
    assert (view.techniques, view.scanned_files) == ((), None)


def test_rescan_reads_the_project_and_saves_it(root: Path, store: Store):
    make_profile(root)
    (root / "a.py").write_text("from sentence_transformers import CrossEncoder\n")
    scan = rescan(root, TAXONOMY, now=NOW)
    assert load_scan(root) == (scan, NOW)
    view = view_of(root, store)
    assert (view.scanned_files, view.scanned_at) == (1, NOW)
    assert "reranking" in weights(view)


# --- more evidence never lowers a weight ---

_KINDS: tuple[Kind, ...] = ("import", "symbol", "model", "declared", "readme")
_HITS = st.lists(
    st.builds(
        Hit,
        slug=st.sampled_from(["rag", "reranking"]),
        kind=st.sampled_from(_KINDS),
        term=st.sampled_from(["a", "b", "c"]),
        files=st.integers(min_value=0, max_value=20),
    ),
    max_size=8,
)
_NOTED = st.sets(st.sampled_from(["rag", "reranking"]))
_SEEDED = st.dictionaries(st.sampled_from(["rag", "reranking"]), st.integers(1, 20))


@given(_HITS, _NOTED, _SEEDED, _HITS, _NOTED, _SEEDED)
def test_more_evidence_never_lowers_a_weight(
    hits: list[Hit],
    noted: set[str],
    seeded: dict[str, int],
    more_hits: list[Hit],
    more_noted: set[str],
    more_seeded: dict[str, int],
):
    before = _weigh_all(hits, noted, Counter(seeded))
    after = _weigh_all(hits + more_hits, noted | more_noted, Counter(seeded) + Counter(more_seeded))
    for slug, (weight, why) in before.items():
        assert 0 <= weight <= after[slug][0] <= 1
        assert 1 <= len(why) <= 4


# --- what may leave the machine ---


def test_facts_hold_the_five_allowed_fields_and_nothing_else(root: Path, store: Store):
    (root / "notes.md").write_text(
        f"We tune reranking in {root}/{CANARY}_model.py\n"
        f"    {CANARY} = load()\n"
        f"The {CANARY}-folder project, also called {CANARY} name.\n"
    )
    (root / "refs.bib").write_text(
        f"@article{{{CANARY},\n title = {{A public title}},\n file = {{/Users/{CANARY}/p.pdf}},"
        f"\n abstract = {{{CANARY}}}\n}}\n"
    )
    (root / f"{CANARY}.py").write_text(
        f"from sentence_transformers import CrossEncoder\n{CANARY}_thing = 1\n"
    )
    make_profile(
        root,
        notes_files=["notes.md", f"{CANARY}-missing.md"],
        bibtex="refs.bib",
        trusted_authors=["Ada Lovelace"],
        trusted_venues=["NeurIPS"],
    )
    rescan(root, TAXONOMY, now=NOW)
    sent = facts(view_of(root, store))
    text = sent.model_dump_json()
    for private in (CANARY, str(root), root.name, "notes.md", "refs.bib", ".py", "/"):
        assert private.casefold() not in text.casefold()
    assert CANARY.casefold() not in scan_path(root).read_text().casefold()
    # A new field needs a deliberate change here: it is a new thing that leaves the machine.
    assert set(json.loads(text)) == {
        "techniques",
        "notes",
        "seed_titles",
        "trusted_authors",
        "trusted_venues",
    }
    assert set(ProfileFacts.model_fields) == set(json.loads(text))
    assert all(set(t) == {"name", "weight"} for t in json.loads(text)["techniques"])
    # Not passed on empty output.
    assert "Reranking" in [t.name for t in sent.techniques]
    assert "We tune reranking" in sent.notes
    assert sent.seed_titles == ("A public title",)
    assert (sent.trusted_authors, sent.trusted_venues) == (("Ada Lovelace",), ("NeurIPS",))


def test_at_most_20_seed_titles_leave_and_a_seed_without_a_title_does_not(root: Path, store: Store):
    ids = [f"2401.{n:05}" for n in range(1, 26)]
    store.save_papers([paper(i, f"Title {i}") for i in ids[1:]], at=NOW)
    make_profile(root, seeds=ids)
    sent = facts(view_of(root, store))
    assert sent.seed_titles == tuple(f"Title {i}" for i in ids[1:21])
    assert ids[0] not in sent.model_dump_json()


def test_your_weight_under_the_display_name_is_for_that_technique(root: Path, store: Store):
    make_profile(root, techniques={"Reranking": 0, "Vector database": 0.9})
    scanned(root, hit("reranking", "symbol", "CrossEncoder"))
    [found] = view_of(root, store).techniques
    assert (found.slug, found.weight, found.yours) == ("vector-databases", 0.9, True)


# --- titles of .bib entries without an arXiv ID come from a file, so they are checked ---


def bib(root: Path, *titles: str) -> None:
    entries = (f"@article{{k{n},\n title = {{{title}}}\n}}\n" for n, title in enumerate(titles))
    (root / "refs.bib").write_text("".join(entries))


@pytest.mark.parametrize(
    "title",
    [
        f"Notes on {CANARY}-name",
        f"The {CANARY} folder paper",
        "Reranking in /Users/me/work",
        "Reranking in ~/work",
        "Reranking in lab/data/run",
        "Reranking in file://work",
        r"Reranking in \2024\secret",
        "Reranking of train_model.py",
        "Reranking of (draft.PDF).",
    ],
)
def test_a_bib_title_that_looks_private_is_matched_here_and_never_leaves(
    root: Path, store: Store, title: str
):
    bib(root, title, "A public title")
    make_profile(root, bibtex="refs.bib")
    view = view_of(root, store)
    assert view.seeds == (Seed(id=None, title="A public title"),)
    assert facts(view).seed_titles == ("A public title",)
    assert view.warnings == (
        "1 .bib title looks private (a file path, or this project's name). "
        "Seed titles like that are only matched on this machine.",
    )
    if "Reranking" in title:
        assert "reranking" in weights(view)


def test_the_warning_counts_the_titles_left_out(root: Path, store: Store):
    bib(root, "a/b/c", "d/e/f")
    make_profile(root, bibtex="refs.bib")
    view = view_of(root, store)
    assert view.seeds == ()
    assert view.warnings == (
        "2 .bib titles look private (a file path, or this project's name). "
        "Seed titles like that are only matched on this machine.",
    )


@pytest.mark.parametrize(
    "title",
    [
        "ChemVD: Vulnerability Detection with Chemistry",
        "TCP/IP Illustrated",
        "An input / output study, e.g. of U.S. data in version 2.5",
    ],
)
def test_an_ordinary_bib_title_is_kept(root: Path, store: Store, title: str):
    bib(root, title)
    make_profile(root, bibtex="refs.bib")
    view = view_of(root, store)
    assert facts(view).seed_titles == (title,)
    assert view.warnings == ()


def test_the_title_of_a_seed_with_an_id_stays(root: Path, store: Store):
    title = f"{CANARY}-name: a/b/c.py"
    store.save_papers([paper("2401.00001", title)], at=NOW)
    make_profile(root, seeds=["2401.00001"])
    assert facts(view_of(root, store)).seed_titles == (title,)


# --- fingerprint ---


def test_the_fingerprint_changes_with_what_the_profile_says(root: Path):
    make_profile(root, notes="one", bibtex="refs.bib", notes_files=["notes.md"])
    (root / "notes.md").write_text("A note.", encoding="utf-8")
    bib = "@article{a, title={First title}}"
    (root / "refs.bib").write_text(bib, encoding="utf-8")
    scanned(root)
    first = fingerprint(root)

    save_scan(root, RepoScan(files=3, complete=True, hits=()), at=NOW + timedelta(days=9))
    assert fingerprint(root) == first  # only the time changed

    seen = {first}
    (root / "notes.md").write_text("Another note.", encoding="utf-8")
    seen.add(fingerprint(root))
    (root / "refs.bib").write_text("@article{a, title={Second title}}", encoding="utf-8")
    seen.add(fingerprint(root))
    scanned(root, hit("vector-databases", "import", "chromadb"))
    seen.add(fingerprint(root))
    path = root / ".delta/profile.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace('"one"', '"two"'), encoding="utf-8")
    seen.add(fingerprint(root))

    assert len(seen) == 5
