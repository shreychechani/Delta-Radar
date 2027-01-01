"""The local half of the claim check: quotes and numbers."""

import time

import pytest
from hypothesis import given
from hypothesis import strategies as st

from delta_radar.cards.sentences import Sentence
from delta_radar.cards.verify import DraftClaim, check_quotes, normalise, numbers, quote_matches
from delta_radar.llm import clean_line

_PLAIN = ["latency", "falls", "the", "model", "rerank", "fine-tuning", "of", "a", "test", "set"]
# Words that a changed case, dash or quote mark must not turn into a mismatch.
_ODD = ["GPT-4", "12%", "4\u00d7", "1,000", "3.5", '"dense"', "user's", "(Table", "2)."]

sentences_ = st.lists(st.sampled_from(_PLAIN + _ODD), min_size=4, max_size=30).map(" ".join)
_NUMBERS = st.one_of(
    st.integers(0, 99_999).map(str),
    st.decimals(0, 999, places=2).map(str),
)


@st.composite
def _runs(draw: st.DrawFn) -> tuple[str, str]:
    """A sentence and a run of 4 or more of its words, dressed up differently."""
    words = draw(sentences_).split()
    start = draw(st.integers(0, len(words) - 4))
    stop = draw(st.integers(start + 4, len(words)))
    quote = draw(st.sampled_from([" ", "  ", "\n", "\t "])).join(words[start:stop])
    quote = draw(st.sampled_from([str.upper, str.lower, str]))(quote)
    quote = quote.replace("-", draw(st.sampled_from("-\u2010\u2013\u2014\u2212")))
    quote = quote.replace('"', draw(st.sampled_from('"\u201c\u201d')))
    quote = quote.replace("'", draw(st.sampled_from("'\u2018\u2019")))
    around = draw(st.sampled_from([("", ""), ('"', '"'), ("\u201c", ".\u201d"), ("", "...")]))
    return " ".join(words), f"{around[0]}{quote}{around[1]}"


@given(_runs())
def test_any_run_of_four_words_matches(pair: tuple[str, str]) -> None:
    sentence, quote = pair
    assert quote_matches(quote, sentence)


@given(
    st.lists(_NUMBERS, min_size=1, max_size=4),
    st.data(),
)
def test_a_changed_digit_fails(values: list[str], data: st.DataObject) -> None:
    sentence = " ".join(
        f"on the held out test set the measured score reached {value} points" for value in values
    )
    places = [i for i, char in enumerate(sentence) if char.isdigit()]
    place = data.draw(st.sampled_from(places))
    digit = data.draw(st.sampled_from([d for d in "0123456789" if d != sentence[place]]))
    quote = sentence[:place] + digit + sentence[place + 1 :]
    assert not quote_matches(quote, sentence)


_DISTINCT = [
    "our",
    "new",
    "method",
    "raises",
    "recall",
    "on",
    "every",
    "public",
    "dataset",
    "that",
    "we",
    "could",
    "find",
    "today",
]


@given(st.permutations(_DISTINCT), st.data())
def test_a_dropped_or_added_not_fails(words: list[str], data: st.DataObject) -> None:
    place = data.draw(st.integers(1, len(words) - 1))
    plain = " ".join(words)
    negated = " ".join([*words[:place], "not", *words[place:]])
    assert not quote_matches(plain, negated)
    assert not quote_matches(negated, plain)


@given(sentences_, st.text("abcxyz0123456789", min_size=1, max_size=40), st.integers(0, 2))
def test_anything_added_around_a_sentence_fails(sentence: str, added: str, where: int) -> None:
    quote = [f"{added} {sentence}", f"{sentence} {added}", f"{added} {sentence} {added}"][where]
    assert not quote_matches(quote, sentence)


@given(sentences_, st.lists(st.sampled_from(["qqqq", "zzzzz", "wwww", "jjjj"]), min_size=4))
def test_invented_text_fails(sentence: str, words: list[str]) -> None:
    assert not quote_matches(" ".join(words), sentence)


@given(st.text())
def test_normalise_twice_is_once(text: str) -> None:
    once = normalise(text)
    assert normalise(once) == once


@given(st.text(), st.text())
def test_quote_matches_never_raises(quote: str, sentence: str) -> None:
    quote_matches(quote, sentence)


_LONG = (
    "Across all of the benchmarks that we ran on the held out data, the proposed reranker"
    " raises the mean recall at ten by 12% over the strongest dense baseline that we know."
)


_TWO = (
    "Across all of the benchmarks on the held out data, the recall of the proposed reranker"
    " rises from 72 to 84 points after only 12 steps of training on the small development set."
)


@pytest.mark.parametrize(
    ("quote", "sentence", "expected"),
    [
        (_LONG.replace("12%", "72%"), _LONG, False),
        (_LONG.replace("held out", "held-out"), _LONG, True),
        ("the method does not improve recall", "the method does improve recall", False),
        (_LONG.replace("reranker", "reranker never"), _LONG, False),
        (_LONG.replace("reranker raises", "reranker doesn't raise"), _LONG, False),
        ("fine-tuning helps on small sets", "\ufb01ne-tuning helps on small sets.", True),
        (
            "the proposed reranker \u2026 over the strongest dense baseline",
            _LONG,
            False,
        ),
        ("Recall rises", "Recall rises.", True),  # the whole sentence
        ("recall rises by", "Recall rises by a lot.", False),  # under 4 words
        ("recall - rises - by", "Recall - rises - by a lot.", False),
        ("", "", False),
        ("...", "Recall rises.", False),
        # A number cut short is not at a word edge.
        ("the latency is now 3", "the latency is now 3.5 ms", False),
        ("000 samples were drawn here", "1,000 samples were drawn here", False),
        # Another number of the same sentence, or two numbers swapped.
        (_TWO.replace("from 72", "from 12"), _TWO, False),
        (_TWO.replace("72", "@").replace("12", "72").replace("@", "12"), _TWO, False),
        (_TWO.replace("held out", "held-out"), _TWO, True),
        (_LONG, _LONG.replace("reranker raises", "reranker never raises"), False),
        # A superscript or subscript digit is not part of the number before it.
        ("we train on 102 samples", "we train on 10\u00b2 samples", False),
        ("we train on 10^2 samples", "we train on 10\u00b2 samples", True),
        ("we train on 10\u00b2 samples", "we train on 102 samples", False),
        ("the H2 score is the best", "the H\u2082 score is the best", True),
        # The first and last words must be the sentence's own.
        ("call recall rises by a lot", "Overcall recall rises by a lot.", False),
    ],
)
def test_quote_matches(quote: str, sentence: str, expected: bool) -> None:
    assert quote_matches(quote, sentence) is expected


def test_normalise() -> None:
    assert normalise("  \u201cThe \ufb01rst\u200b 4\u00d7 gain \u2212 really.\u201d ") == (
        "the first 4x gain - really"
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1,000 and 1000", {"1000"}),
        ("4.0 and 4 and 4.50", {"4", "4.5"}),
        ("100 of 1,000,000", {"100", "1000000"}),
        ("GPT-4 at 4\u00d7, version 1.2.0", {"4", "1.2.0"}),
        ("no digits here", set()),
    ],
)
def test_numbers(text: str, expected: set[str]) -> None:
    assert numbers(text) == expected


_SENTENCE = "Our reranker is 4\u00d7 faster than the baseline on the test set."
_GIVEN = {"s1.0.1": Sentence("s1.0.1", "1 Results", _SENTENCE, None, "1 Results")}


def _claim(text: str, sid: str = "s1.0.1", quote: str = _SENTENCE) -> DraftClaim:
    return DraftClaim(text=text, sid=sid, quote=quote)


@pytest.mark.parametrize(
    ("claim", "problem"),
    [
        (_claim("The reranker is 4x faster."), None),
        (_claim("The reranker is 5x faster."), "number_mismatch"),
        (_claim("It is faster.", sid="s9.9.9"), "unknown_sid"),
        (_claim("It is faster.", quote="it is ten times more accurate"), "quote_mismatch"),
        (_claim(""), "not_usable"),
        (_claim("See [this](http://x.example)."), "not_usable"),
        (_claim("<b>Faster</b>"), "not_usable"),
        (_claim("fast " * 61), "not_usable"),
    ],
)
def test_check_quotes(claim: DraftClaim, problem: str | None) -> None:
    [checked] = check_quotes([claim], _GIVEN)
    assert checked.problem == problem
    if problem is None:
        assert checked.sentence == _GIVEN["s1.0.1"]


def test_a_number_in_a_name_counts() -> None:
    sentence = "Our reranker is faster than the baseline on the test set."
    given = {"s1.0.1": _GIVEN["s1.0.1"]._replace(text=sentence)}
    [checked] = check_quotes([_claim("It beats GPT-4.", quote=sentence)], given)
    assert checked.problem == "number_mismatch"


@pytest.mark.parametrize(
    ("sentence", "claim", "problem"),
    [
        ("Our method never beats the baseline on small sets.", "It wins.", "quote_mismatch"),
        ("Our method doesn't beat the baseline on small sets.", "It wins.", "quote_mismatch"),
        ("Our method does not, in general, beat the baseline on small sets.", "It wins.",
         "quote_mismatch"),
        ("Our method never beats the baseline on small sets.", "It never wins.", None),
        ("No labels are used here, and after a long warm up our method can beat the baseline"
         " on small sets.", "It wins.", None),
        ("Our method can beat the baseline on small sets.", "It wins.", None),
    ],
)  # fmt: skip
def test_a_negation_cut_off_before_the_quote(
    sentence: str, claim: str, problem: str | None
) -> None:
    given = {"s1.0.1": _GIVEN["s1.0.1"]._replace(text=sentence)}
    quote = sentence[sentence.index("beat") :]
    [checked] = check_quotes([_claim(claim, quote=quote)], given)
    assert checked.problem == problem


def test_check_quotes_takes_six_and_drops_a_repeat() -> None:
    claims = [_claim("The reranker is faster."), _claim("**The reranker is faster.**")]
    claims += [_claim(f"Claim {word}.") for word in ("a", "b", "c", "d", "e", "f")]
    checked = check_quotes(claims, _GIVEN)
    assert [c.problem for c in checked] == [None, "not_usable", None, None, None, None]
    assert checked[1].claim.text == "The reranker is faster."


@given(st.text(), st.text(), st.text())
def test_nothing_unsafe_comes_back(text: str, sid: str, quote: str) -> None:
    [checked] = check_quotes([DraftClaim.model_construct(text=text, sid=sid, quote=quote)], _GIVEN)
    for value in (checked.claim.text, checked.claim.sid, checked.claim.quote):
        value.encode()  # a lone surrogate would raise here


def test_a_lone_surrogate_never_comes_back() -> None:
    claim = DraftClaim.model_construct(text="fast\ud800er", sid="s1\udfff", quote="a \ud800 b")
    [checked] = check_quotes([claim], _GIVEN)
    assert checked.claim == DraftClaim(text="faster", sid="s1", quote="a b")


def test_long_model_output_is_quick() -> None:
    claim = _claim("word " * 200_000, quote="word 1 not " * 100_000)
    start = time.perf_counter()
    check_quotes([claim] * 6, _GIVEN)
    assert time.perf_counter() - start < 30


def test_clean_line() -> None:
    assert clean_line("  **A &amp; B**\n") == "A & B"
    assert clean_line("&lt;script&gt;") is None
    assert clean_line(" `` ") is None


# Each group is one value, written differently.
_VALUES = [
    ["5", "5.0"], [".5", "0.5"], ["21"], ["2\u00bd"], ["10"], ["10\u2076", "10^6", "10^{6}"],
    ["10\u00b2", "10^2"], ["10\u207b\u2075", "10^-5", "10^{-5}"], ["10\u2075", "10^5"],
    ["3.2"], ["\u22123.2", "-3.2"], ["3"], ["3\u20135", "3-5"], ["7B"], ["7M"],
    ["3%", "3 percent"], ["3x", "3\u00d7"], ["1,000", "1000"],
    ["1e-5", "1E-5"], ["1e5", "1e+5"], ["5e-1"],
]  # fmt: skip


def _measured(value: str) -> str:
    return (
        "across every benchmark in the held out collection the measured change for our"
        f" proposed method was {value} points when it is compared with the strongest baseline"
    )


@given(st.sampled_from(_VALUES), st.sampled_from(_VALUES), st.data())
def test_only_the_same_value_matches(
    wanted: list[str], written: list[str], data: st.DataObject
) -> None:
    # One word more than the quote: "5.0" for "5" must not make the quote the longer one.
    sentence = _measured(data.draw(st.sampled_from(wanted))) + " in our evaluation"
    quote = _measured(data.draw(st.sampled_from(written)))
    assert quote_matches(quote, sentence) is (wanted == written)


@pytest.mark.parametrize(
    ("quote", "sentence"),
    [
        (
            "5 points were gained on the test set",
            "The change was .5 points were gained on the test set",
        ),
        ("the gain over the baseline was 10", "the gain over the baseline was 10\u2076"),
        ("the gain over the baseline was 10", "the gain over the baseline was 10\u00b2"),
        ("the gain over the baseline was 3", "the gain over the baseline was 3\u20135"),
        ("6 samples were used for the run", "10\u2076 samples were used for the run"),
        ("3.2 points on the public test set", "\u22123.2 points on the public test set"),
        ("5 samples were used for the run", "3-5 samples were used for the run"),
    ],
)
def test_a_quote_cannot_cut_a_number_short(quote: str, sentence: str) -> None:
    assert not quote_matches(quote, sentence)


@pytest.mark.parametrize(
    ("claimed", "written", "problem"),
    [
        ("10x", ".5x", "number_mismatch"),
        ("5", ".5", "number_mismatch"),
        (".5", "0.5", None),
        ("21", "2\u00bd", "number_mismatch"),
        ("21", "2\u2460", "number_mismatch"),
        ("10", "10\u2076", "number_mismatch"),
        ("10^6", "10", "number_mismatch"),
        ("10", "10\u00b2", "number_mismatch"),
        ("10^5", "10\u207b\u2075", "number_mismatch"),
        ("1e5", "1e-5", "number_mismatch"),
        ("5e-1", "1e-5", "number_mismatch"),
        ("1e+5", "1e5", None),
        ("10^{-5}", "10\u207b\u2075", None),
        ("3", "3\u20135", None),
        ("4", "3\u20135", "number_mismatch"),
        ("3.2", "\u22123.2", None),  # the claim's words carry the sign
        ("7B", "7M", "number_mismatch"),
        ("3%", "3x", "number_mismatch"),
        ("3x", "3%", "number_mismatch"),
        ("3%", "3 percent", None),
        ("3", "3%", None),
    ],
)
def test_check_quotes_numbers(claimed: str, written: str, problem: str | None) -> None:
    sentence = f"The measured change on the test set was {written} in the end."
    given = {"s1.0.1": _GIVEN["s1.0.1"]._replace(text=sentence)}
    claim = _claim(f"The change was {claimed} overall.", quote=sentence)
    [checked] = check_quotes([claim], given)
    assert checked.problem == problem


@pytest.mark.parametrize(
    ("quote", "sentence", "expected"),
    [
        ("we do not use labels when we train the model on this data",
         "we do not need labels when we train the model on this data", False),
        ("the model\u02bcs recall rises", "the model's recall rises", True),
        ("the model\u2032s recall rises", "the model's recall rises", True),
    ],
)  # fmt: skip
def test_negated_word_and_apostrophes(quote: str, sentence: str, expected: bool) -> None:
    assert quote_matches(quote, sentence) is expected
