import re
import time
from typing import Literal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from delta_radar.cards.sentences import SPLITTER, Sentence, number, select, split
from delta_radar.sources.base import Section, clean_text

_PIECES = [
    "The model wins",
    "x",
    "A",
    "3.5x",
    "e.g.",
    "et al.",
    "Fig.",
    "2",
    ".",
    "!",
    "?",
    " ",
    "  ",
    "\n",
    "(",
    ")",
    "[12]",
    '"',
    "”",
    "\u200b",
    "é",
]
TEXT = st.one_of(st.text(max_size=200), st.lists(st.sampled_from(_PIECES)).map("".join))
TITLES = st.sampled_from(
    ["1 Introduction", "2 Related Work", "3 Method", "4 Results", "4.1 Latency", "Appendix A"]
)
LEVELS: st.SearchStrategy[Literal[1, 2]] = st.sampled_from([1, 2])
SECTIONS = st.lists(
    st.builds(
        Section,
        title=TITLES,
        level=LEVELS,
        anchor=st.none(),
        paragraphs=st.lists(TEXT, max_size=4).map(tuple),
    ),
    max_size=6,
)


def section(title: str, *paragraphs: str, level: Literal[1, 2] = 1) -> Section:
    return Section(title=title, level=level, paragraphs=paragraphs)


def line(sentence: Sentence) -> int:
    return len(f"[{sentence.sid}] {sentence.text}\n")


# split


def test_splits_at_sentence_ends() -> None:
    text = 'The loss goes down fast. It is "very good." (This holds for all.) 40 runs all agree!'
    assert split(text) == [
        "The loss goes down fast.",
        'It is "very good."',
        "(This holds for all.)",
        "40 runs all agree!",
    ]


@pytest.mark.parametrize(
    "abbreviation",
    [
        *[
            "e.g.",
            "i.e.",
            "Fig.",
            "Eq.",
            "Sec.",
            "Tab.",
            "Ref.",
            "vs.",
            "cf.",
            "resp.",
            "approx.",
            "w.r.t.",
            "No.",
            "Dr.",
        ],
        "et al.",
    ],
)
def test_no_end_after_an_abbreviation(abbreviation: str) -> None:
    text = f"We compare the models {abbreviation} The larger one wins."
    assert split(text) == [text]


@pytest.mark.parametrize(
    "text",
    [
        "The method is 3.5x faster than before.",
        "The work was done by J. Smith and others.",
        "The gain is large (see Fig. 2. for details) on every task.",
        "The gain is large (it holds. Every time) on every task.",
        "the first result is here. and the second follows it.",
    ],
)
def test_stays_whole(text: str) -> None:
    assert split(text) == [text]


def test_end_after_a_reference() -> None:
    assert split("This was shown before [12]. We extend that result.") == [
        "This was shown before [12].",
        "We extend that result.",
    ]


def test_a_bracket_that_never_closes_or_closes_late_does_not_hold() -> None:
    assert len(split("A list (of things that wins. Another sentence follows here.")) == 2
    late = f"A list (of things that wins. Another sentence {'x' * 300}) ends."
    assert len(split(late)) == 2


def test_a_short_piece_joins_the_one_before() -> None:
    assert split("The first sentence is long. Yes. No! The last sentence is long.") == [
        "The first sentence is long. Yes. No!",
        "The last sentence is long.",
    ]


def test_empty_text() -> None:
    assert split("  \n ") == []


@pytest.mark.parametrize("unit", [".", ". ", "A. ", "No! ", "(. A", ") "])
def test_one_megabyte_is_fast(unit: str) -> None:
    text = unit * (1_000_000 // len(unit))
    start = time.perf_counter()
    split(text)
    assert time.perf_counter() - start < 2


@given(TEXT)
def test_split_loses_and_changes_nothing(text: str) -> None:
    assert " ".join(split(text)) == clean_text(text)


@pytest.mark.parametrize(
    "abbreviation",
    [
        "Figs.",
        "Eqs.",
        "Eqn.",
        "Eqns.",
        "Secs.",
        "Sect.",
        "Sects.",
        "Tabs.",
        "Refs.",
        "Alg.",
        "Algs.",
        "Thm.",
        "Prop.",
        "Lem.",
        "Cor.",
        "Def.",
        "App.",
        "Ch.",
        "Vol.",
        "pp.",
        "al.",
        "etc.",
        "ca.",
        "avg.",
        "max.",
        "min.",
        "std.",
        "incl.",
        "viz.",
        "St.",
        "Prof.",
        "Mr.",
        "Mrs.",
        "Ms.",
        "fig.",
        "FIG.",
        "E.g.",
        "Approx.",
    ],
)
def test_no_end_after_more_abbreviations_in_any_case(abbreviation: str) -> None:
    text = f"We compare the models {abbreviation} The larger one wins."
    assert split(text) == [text]


@pytest.mark.parametrize(
    "text",
    [
        "The bound holds by Thm. 3 only when the data is convex.",
        "Accuracy rises in Figs. 2 and 3 only for small models.",
        "The gain of Smith et. al. Disappears on long inputs.",
        "The error stays below the max. 5 percent with tuning.",
    ],
)
def test_a_condition_is_not_cut_off(text: str) -> None:
    assert split(text) == [text]


# number


def test_numbers_sentences_by_section_and_subsection() -> None:
    sections = [
        Section(
            title="1 Introduction",
            level=1,
            anchor="S1",
            paragraphs=("First long sentence. Second long sentence.", "Third long sentence."),
        ),
        section("2 Method", "The method text is here."),
        section("2.1 Parts", "A part of the method.", level=2),
        section("2.2 Empty", level=2),
        section("2.3 More", "Another part of it.", level=2),
        section("3 Results", "The results are here."),
    ]
    found = number("We study things. They work well.", sections)
    assert [s.sid for s in found] == [
        "s0.0.1",
        "s0.0.2",
        "s1.0.1",
        "s1.0.2",
        "s1.0.3",
        "s2.0.1",
        "s2.1.1",
        "s2.3.1",
        "s3.0.1",
    ]
    assert found[0] == Sentence("s0.0.1", "Abstract", "We study things.", None, "Abstract")
    assert found[2] == Sentence(
        "s1.0.1", "1 Introduction", "First long sentence.", "S1", "1 Introduction"
    )
    assert found[6].section == "2.1 Parts"
    assert found[6].top == "2 Method"


def test_a_subsection_before_any_section_is_not_part_of_the_abstract() -> None:
    found = number("", [section("1.1 Early", "Some early text here.", level=2)])
    assert [s.sid for s in found] == ["s1.0.1"]


def test_ids_never_grow_past_their_form() -> None:
    many = number("", [section("1 Long", *["a"] * 100_001)])
    assert many[-1].sid == "s1.0.99999"
    assert number("", [section("T", "text")] * 1_001)[-1].sid == "s999.0.1"


def test_splitter_version() -> None:
    assert SPLITTER == 1


@given(TEXT, SECTIONS)
def test_ids_are_well_formed_unique_and_repeatable(abstract: str, sections: list[Section]) -> None:
    found = number(abstract, sections)
    assert found == number(abstract, sections)
    sids = [s.sid for s in found]
    assert len(sids) == len(set(sids))
    assert all(re.fullmatch(r"s\d{1,3}\.\d{1,3}\.\d{1,5}", sid) for sid in sids)


@given(TEXT, SECTIONS.filter(bool), st.data(), st.lists(TEXT, max_size=4).map(tuple))
def test_editing_one_section_leaves_the_others_alone(
    abstract: str, sections: list[Section], data: st.DataObject, paragraphs: tuple[str, ...]
) -> None:
    index = data.draw(st.integers(0, len(sections) - 1))

    def others(changed: tuple[str, ...]) -> list[Sentence]:
        # A title no other section has, to tell the edited section's sentences apart.
        marked = Section(title="edited", level=sections[index].level, paragraphs=changed)
        edited = [*sections[:index], marked, *sections[index + 1 :]]
        return [s for s in number(abstract, edited) if s.section != "edited"]

    assert others(sections[index].paragraphs) == others(paragraphs)


# select


def paper(*sections: Section) -> list[Sentence]:
    return number("The abstract has enough words here.", sections)


def body(word: str, count: int) -> str:
    return " ".join(f"The {word} sentence number {i} is here." for i in range(count))


def test_a_long_method_section_leaves_room_for_results() -> None:
    sentences = paper(
        section("3 Method", body("method", 500)), section("4 Results", body("result", 500))
    )
    chosen = select(sentences, 4_000)
    sizes = {
        title: sum(line(s) for s in chosen if s.section == title)
        for title in ("3 Method", "4 Results")
    }
    assert sizes["4 Results"] >= 0.45 * 4_000 - 60
    assert sizes["3 Method"] >= 0.35 * 4_000 - 60
    assert sum(map(line, chosen)) <= 4_000
    assert chosen[0].sid == "s0.0.1"


def test_fills_in_rank_order_and_returns_document_order() -> None:
    sentences = paper(
        section("1 Related Work", "This related sentence is here."),
        section("2 Setup", "This other sentence is here."),
        section("3 Conclusion", "This closing sentence is here."),
    )
    room = sum(line(s) for s in sentences if s.sid in {"s0.0.1", "s2.0.1", "s3.0.1"})
    assert [s.sid for s in select(sentences, room)] == ["s0.0.1", "s2.0.1", "s3.0.1"]
    assert [s.sid for s in select(sentences, room - 1)] == ["s0.0.1", "s3.0.1"]


def test_a_subsection_is_ranked_by_its_level_1_title() -> None:
    sentences = paper(
        section("1 Discussion", "This talking sentence is here."),
        section("2 Experiments", "This opening sentence is here."),
        section("2.1 Speed", "This speedy sentence is here.", level=2),
    )
    wanted = [s for s in sentences if s.section != "1 Discussion"]
    assert select(sentences, sum(map(line, wanted))) == wanted


def test_a_subsection_of_an_empty_section_takes_its_rank() -> None:
    sentences = paper(
        section("1 Discussion", "This talking sentence is here."),
        section("2 Experiments"),
        section("2.1 Datasets", "This dataset sentence is here.", level=2),
    )
    wanted = [s for s in sentences if s.section != "1 Discussion"]
    assert select(sentences, sum(map(line, wanted))) == wanted


@pytest.mark.parametrize(
    "sections",
    [
        [
            section("2 Related Work"),
            section("2.1 Evaluation of LLMs", "Others did this before.", level=2),
        ],
        [section("Appendix A Training Details", "Others did this before.")],
    ],
)
def test_related_work_and_appendix_come_last(sections: list[Section]) -> None:
    sentences = paper(*sections, section("3 Setup", "Our own setup is here."))
    wanted = [s for s in sentences if s.text != "Others did this before."]
    assert select(sentences, sum(map(line, wanted))) == wanted


def test_leaves_out_pieces_that_are_not_whole_sentences() -> None:
    sentences = number(
        "An abstract without a final stop",
        [
            section(
                "Results",
                "The loss is given by the",
                'It is "very good indeed."',
                "Is it (really) so good?",
            )
        ],
    )
    assert len(sentences) == 4
    assert [s.sid for s in select(sentences, 10_000)] == ["s0.0.1", "s1.0.2", "s1.0.3"]


def test_leaves_out_very_short_and_very_long_sentences() -> None:
    sentences = [
        Sentence("s1.0.1", "Results", "Too short here.", None, "Results"),
        Sentence("s1.0.2", "Results", "This one has four.", None, "Results"),
        Sentence("s1.0.3", "Results", "word " * 121 + ".", None, "Results"),
    ]
    assert [s.sid for s in select(sentences, 10_000)] == ["s1.0.2"]


@given(TEXT, SECTIONS, st.integers(-5, 2_000))
def test_select_keeps_the_limit_and_the_order_and_invents_nothing(
    abstract: str, sections: list[Section], limit: int
) -> None:
    sentences = number(abstract, sections)
    chosen = select(sentences, limit)
    assert sum(map(line, chosen)) <= max(limit, 0)
    rest = iter(sentences)
    assert all(sentence in rest for sentence in chosen)  # a subsequence
    assert chosen == select(sentences, limit)
