"""The privacy boundary: redact() keeps words and drops code, paths, code names and secrets.

Fake secrets and private names hold DRADARCANARY and are put together at run time.
"""

import time

import pytest
from hypothesis import assume, example, given, settings
from hypothesis import strategies as st

from delta_radar.redact import (
    PUBLIC_NAMES,
    _one_pass,
    _private_pattern,
    holds_private,
    redact,
)
from delta_radar.taxonomy.loader import load_taxonomy

CANARY = "DRADAR" + "CANARY"
PUBLIC = load_taxonomy().public_terms | PUBLIC_NAMES


def in_sentence(thing: str) -> str:
    return redact(f"we use {thing} here")


GONE = "we use here"

lower = st.from_regex(r"[a-z]{2,8}", fullmatch=True)
hump = st.from_regex(r"[A-Z][a-z]{2,7}", fullmatch=True)
shout = st.from_regex(r"[A-Z]{2,8}", fullmatch=True)

snake = st.lists(lower, min_size=2, max_size=4).map("_".join)
camel = st.tuples(lower, st.lists(hump, min_size=1, max_size=3)).map(lambda t: t[0] + "".join(t[1]))
pascal = st.lists(hump, min_size=2, max_size=4).map("".join)
constant = st.lists(shout, min_size=2, max_size=4).map("_".join)
dotted = st.tuples(st.from_regex(r"[a-z]{3,8}", fullmatch=True), lower).flatmap(
    lambda pair: st.permutations(pair).map(".".join)
)
code_names = st.one_of(snake, camel, pascal, constant, dotted)


@given(code_names)
def test_code_names_never_survive(name: str):
    assume(name not in PUBLIC)
    assert in_sentence(name) == GONE


segment = st.from_regex(r"[a-z][a-z0-9]{2,8}", fullmatch=True)
segments = st.lists(segment, min_size=2, max_size=4)
paths = st.one_of(
    segments.map(lambda s: "/" + "/".join(s)),
    segments.map(lambda s: "~/" + "/".join(s)),
    segments.map(lambda s: "./" + "/".join(s)),
    segments.map(lambda s: "../" + "/".join(s)),
    segments.map("/".join),
    segments.map(lambda s: "C:\\" + "\\".join(s)),
    segments.map("\\".join),
)
emails = st.tuples(segment, segment).map(lambda t: f"{t[0]}@{t[1]}.example")
urls = st.tuples(st.sampled_from(["http://", "https://", "ssh://", "www."]), segment, segment).map(
    lambda t: f"{t[0]}{t[1]}.example/{t[2]}"
)


@given(st.one_of(paths, emails, urls))
def test_paths_emails_and_urls_never_survive(thing: str):
    assume(thing not in PUBLIC)
    assume(thing.casefold() not in {"input/output", "read/write", "train/test"})
    assert in_sentence(thing) == GONE


KEY_PREFIXES = (
    ["sk" + "-", "gsk" + "_", "AI" + "za", "ghp" + "_", "gho" + "_", "github" + "_pat_"]
    + ["hf" + "_", "glpat" + "-", "AK" + "IA", "ey" + "J"]
    + [f"xox{letter}-" for letter in "abprs"]
)
key_bodies = st.from_regex(r"[A-Za-z0-9]{0,30}", fullmatch=True).map(lambda s: CANARY + s)


@given(
    st.sampled_from(KEY_PREFIXES),
    key_bodies,
    st.sampled_from(["{}", '"{}"', "({}).", "{},", "key:{}", "\u201c{}\u201d", "**{}**", "KEY={}"]),
)
def test_fake_keys_never_survive(prefix: str, body: str, around: str):
    assert CANARY not in in_sentence(around.format(prefix + body))


def test_every_taxonomy_phrase_comes_back_unchanged():
    techniques = load_taxonomy().techniques.values()
    phrases = [p for t in techniques for p in (t.name, *t.aliases)]
    changed = {p: redact(p) for p in phrases if redact(p) != p}
    assert changed == {}
    sentences = [f"We study {p}, mostly." for p in phrases]
    assert [redact(s) for s in sentences] == sentences


@given(st.lists(st.from_regex(r"[a-z]{1,12}", fullmatch=True), min_size=1, max_size=12))
def test_plain_lower_case_words_come_back_unchanged(words: list[str]):
    assume(words[0] not in ("import", "from"))  # these look like code
    text = " ".join(words)
    assert redact(text) == text


MARKS = [" ", "\n", "\t", "`", "```", "~~~", "=", "(", ")", "{", "}", ";", ":", ".", "-", "--"]
PIECES = ['"', "'", "-----BEGIN X-----", "-----END X-----", "def ", "import ", "    ", "- "]
ODD = ["2106.09685", "hep-th/9901001", "\u200b", "\u0301", "\x00", "\ud800", "\u2028"]
WORDS = ["\u201c", "$ ", ">>> ", "acme", "My", "Project", "reranking", "PyTorch"]

fragments = st.one_of(
    code_names,
    paths,
    emails,
    urls,
    lower,
    st.sampled_from([*MARKS, *PIECES, *ODD, *WORDS]),
    st.text(max_size=8),
)
anything = st.lists(fragments, max_size=20).map("".join)


@settings(max_examples=500)
@given(anything)
@example("<``a`>``")
@example("my my project project")
def test_redacting_twice_equals_once(text: str):
    private = ("acme", "My Project")
    once = redact(text, private=private)
    assert redact(once, private=private) == once


@given(anything)
def test_private_names_never_survive_as_words(text: str):
    name = CANARY + "-project"
    for between in (f"{text} {name} {text}", f"{name.upper()}\n{text}", f"{text}({name})"):
        assert name.casefold() not in redact(between, private=(name,)).casefold()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # one row or more per rule of the plan's table
        ("create_retrieval_chain and RetrievalQA", "create_retrieval_chain and RetrievalQA"),
        ("ChatGPT on arXiv, (PyTorch).", "ChatGPT on arXiv, (PyTorch)."),
        ("see 2106.09685v3.", "see arXiv:2106.09685."),
        ("see (https://arxiv.org/abs/2106.09685v2)!", "see (arXiv:2106.09685)!"),
        ("see hep-th/9901001 too", "see arXiv:hep-th/9901001 too"),
        ("see math.GT/0309136", "see arXiv:math/0309136"),
        ("see src/1234567 too", "see too"),
        ("see hep-th/9913001 too", "see too"),
        ("run it with --verbose now", "run it with now"),
        ("ask bob@example.org now", "ask now"),
        ("and/or w/o I/O n/a CPU/GPU", "and/or w/o I/O n/a CPU/GPU"),
        ("call load() and a::b and x->y with $HOME done", "call and and with done"),
        ("key " + "A1b2C3d4E5" * 2 + " done", "key done"),
        ("commit 3f2a9c1d4b7e done", "commit done"),
        ("commit:3f2a9c1d4b7e done", "done"),
        ("id 550E8400-E29B-41D4-A716-446655440000 done", "id done"),
        ("host 192.168.10.1:8080 done", "host done"),
        ("open train.py and np.linalg now", "open and now"),
        ("edit .gitignore now", "edit now"),
        ("e.g. the U.S. and v1.5, i.e. this.", "e.g. the U.S. and v1.5, i.e. this."),
        ("GraphStore HTTPServer myLoader non-GraphStore end", "end"),
        ("mRNA and kNN, LLMs on GPUs", "mRNA and kNN, LLMs on GPUs"),
        ("scRNA-seq with GPT-4o and Llama-3.1-8B", "scRNA-seq with GPT-4o and Llama-3.1-8B"),
        ("try bge-small-en-v1.5 today", "try bge-small-en-v1.5 today"),
        # inline code
        ("use `Reranking` and `zebra` now", "use Reranking and now"),
        ("use ``zebra ` stripes`` now", "use now"),
        ("the ` key and `zebra` now", "the now"),
        ("a stray `zebra stays out", "a stray stays out"),
        ("secret_`x`zebra", ""),
        # fenced and key blocks
        ("before\n```python\nzebra\n```\nafter", "before\n\nafter"),
        ("before\n~~~\nzebra\n~~~\nafter", "before\n\nafter"),
        ("before\n````\n```\nzebra\n```\n````\nafter", "before\n\nafter"),
        ('before\n```\nx("```")\nzebra\n```\nafter', "before\n\nafter"),
        ("before\n```\nzebra\nand more", "before"),
        ("before ```zebra``` after", "before\nafter"),
        ("a\n-----BEGIN KEY-----\nzebra\n-----END KEY-----\nb", "a\n\nb"),
        ("a\n-----BEGIN KEY-----\nzebra", "a"),
        # code lines
        ("a\n    zebra stripes\nb", "a\n\nb"),
        ("a\n\tzebra stripes\nb", "a\n\nb"),
        ("    - zebra stripes", "- zebra stripes"),
        ("    1. zebra stripes", "1. zebra stripes"),
        ("    \u2022 zebra stripes", "\u2022 zebra stripes"),
        ("def zebra(a):", ""),
        ("async def zebra (a):", ""),
        ("class Zebra:", ""),
        ("from zebra.stripes import mane", ""),
        ("import zebra as z", ""),
        ("const zebra = 1", ""),
        (">>> zebra", ""),
        ("$ zebra run", ""),
        ("#include <zebra>", ""),
        ("zebra stripes {", ""),
        ("zebra stripes;  ", ""),
        ("zebra.mane[0] = 1", ""),
        ('File "zebra", line 3', ""),
        ("Traceback (most recent call last):", ""),
        # layout
        ("a    b\r\n\r\n\r\n\r\nc\u2028d", "a b\n\nc\nd"),
        ("ze\u200bbra\x00 \ufb01sh", "zebra fish"),
        ("", ""),
    ],
)
def test_examples(text: str, expected: str):
    assert redact(text) == expected


def test_a_pasted_traceback():
    text = (
        "It fails like this:\n"
        "Traceback (most recent call last):\n"
        f'  File "/Users/{CANARY}/proj/train.py", line 3, in <module>\n'
        f"    {CANARY}_loader.run()\n"
        f"ZeroDivisionError: division by zero in {CANARY}_loader\n"
    )
    assert redact(text) == "It fails like this:\n\ndivision by zero in"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Zebrafish rocks", "rocks"),
        ("the ZEBRAFISH's mane", "the 's mane"),
        ("(zebrafish), then", "(), then"),
        ("zebrafishes are not the name", "zebrafishes are not the name"),
        ("zebrafish-tools", "-tools"),
        # taking the name out must not rescue the rest of a code name
        ("see stripes.zebrafish now", "see now"),
        ("see zebrafish.py now", "see now"),
        ("see lab/zebrafish now", "see now"),
    ],
)
def test_a_private_name_in_any_case(text: str, expected: str):
    assert redact(text, private=("Zebrafish",)) == expected


def test_a_private_name_of_several_words():
    private = ("Blue Zebra",)
    assert redact("the blue\nZEBRA app", private=private) == "the\napp"
    assert redact("the Blue ZebraStripes app", private=("Blue ZebraStripes",)) == "the app"


def test_a_line_is_judged_before_the_private_name_is_taken_out():
    assert redact("def zebrafish(stripes):", private=("zebrafish",)) == ""


@pytest.mark.parametrize("name", ["abc", "reranking", "Reranking", ""])
def test_short_names_and_technique_words_stay(name: str):
    text = "abc and reranking"
    assert redact(text, private=(name,)) == text


@pytest.mark.parametrize(
    "piece",
    [
        "a",
        "a ",
        " ",
        "a\n",
        "\n",
        "`",
        "`a` ",
        "a` ``b ",
        "```\n",
        "```a``` ",
        "-----BEGIN ",
        "-----BEGIN X-----\n-----END ",
        "a.",
        "a-",
        "a/",
        "-",
        "1.",
        "(",
        ";",
        "a;  ",
        "[",
        "=",
        "my ",
        "A",
        "aA",
        "0a",
        "2106.",
        "http://",
        "def ",
        "import a ",
        "import a, ",
        "for a in ",
        "for a in b: ",
        "password ",
        "password: ",
        "bearer ",
        "pass'",
        "> ",
        "- ",
        "\n ",
        "x ``` ",
        "#+begin_src\n",
        "a-b.",
    ],
)
def test_long_input_is_quick(piece: str):
    for text in (piece * (100_000 // len(piece)), " " * 50_000 + piece * 100 + "!"):
        started = time.perf_counter()
        once = redact(text, private=("my my", "zebrafish"))
        assert redact(once, private=("my my", "zebrafish")) == once
        assert time.perf_counter() - started < 2


def test_text_that_will_not_settle_is_dropped():
    """A name of two words nested in itself would take one pass per layer."""
    assert redact("blue " * 50 + "zebra " * 50, private=("blue zebra",)) == ""


# A name taken out, or a span deleted, must never glue or uncover anything.

KEY_BLOCK = "-----BEGIN X----- q -----END X-----"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("it`s `zebrafish tools` ok", "ok"),
        ("a" + KEY_BLOCK + "zebrafish b", "b"),
        ("see`x`" + "sk" + "-abcdef b", "b"),
        ("see``` q ```zebrafish b", "b"),
        ("x`Reranking`zebrafish b", "b"),
        ("zebrafish`Reranking`x b", "b"),
        ("zebrafish" + KEY_BLOCK + " b", "b"),
        ("`x` def zebra(a):", ""),
    ],
)
def test_deleting_a_span_does_not_glue_its_neighbours(text: str, expected: str):
    assert redact(text, private=("zebrafish",)) == expected


BESIDE = ["`", "``", "```", "~~~", "`x`", "`Reranking`", "```q```", KEY_BLOCK]
AROUND = [*BESIDE, "it", "s", "see", " ", "\n", "\n\n", "-----BEGIN X-----", "-----END X-----"]
around = st.lists(st.sampled_from(AROUND), max_size=8).map("".join)


@settings(max_examples=500)
@given(around, st.sampled_from(BESIDE), st.sampled_from(BESIDE), around)
def test_a_private_name_beside_backticks_and_key_blocks_never_survives(
    before: str, left: str, right: str, after: str
):
    name = CANARY.lower()  # lower case, so a glued word does not look like code
    text = before + left + name + right + after
    assert name not in redact(text, private=(name,)).casefold()


@pytest.mark.parametrize(
    ("name", "written"),
    [
        ("Delta-Radar", "delta radar"),
        ("Delta-Radar", "deltaradar"),
        ("Delta-Radar", "DELTA_RADAR"),
        ("Delta-Radar", "delta.radar"),
        ("Delta-Radar", "delta \u2013 radar"),
        ("DeltaRadar", "delta-radar"),
        ("delta_radar", "Delta Radar"),
        ("my-rag-app", "My RAG App"),
        ("My RAG App", "my-rag-app"),
        ("MyRAGApp", "my rag app"),
    ],
)
def test_a_private_name_across_separators(name: str, written: str):
    assert redact(f"the {written} now", private=(name,)) == "the now"


@pytest.mark.parametrize("name", ["re-ranking", "Re Ranking", "llama index"])
def test_a_technique_written_another_way_still_stays(name: str):
    assert redact(f"the {name} now", private=(name,)) == f"the {name} now"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # a fence mentioned in a sentence must not swap what is inside and outside
        ("type ``` to fence\n```\nzebra\n```\nafter", "type"),
        ("type ~~~ to fence\n~~~\nzebra\n~~~\nafter", "type"),
        ("```q``` or ```\n```\nzebra\n```\nafter", "or"),
        # backticks pair only within a paragraph
        ("a ` stray\n\nkeep this `x` here", "a stray\n\nkeep this here"),
        ("`zebra` and ` then", "then"),
        ("one `zebra\n\nstripes` two", "one\n\ntwo"),
        # the rest of a line after a word for a secret
        ("password: hunter2 and more", "password:"),
        ("passwd : hunter2", "passwd :"),
        ("my PWD=hunter2 tail", "my"),
        ("pass: hunter2", "pass:"),
        ("the secret: hunter2\nnext", "the secret:\nnext"),
        ('"token": "hunter2"', '"token":'),
        ("api key: hunter2", "api key:"),
        ("API-KEY:hunter2", "API-KEY:"),
        ("apikey: hunter2", "apikey:"),
        ("secret key: hunter2", "secret key:"),
        ("private key: hunter2", "private key:"),
        ("access key = hunter2", "access key"),  # the lone "=" goes too
        ("passphrase: hunter2", "passphrase:"),
        ("passcode: hunter2", "passcode:"),
        ("api\u2011key: hunter2", "api\u2010key:"),  # NFKC changes the dash
        ("DB_PASSWORD: hunter2", ""),
        ("`password:` hunter2", ""),
        ("**Password:** hunter2", "**Password:"),
        ("Authorization: Bearer abcdef tail", "Authorization: Bearer"),
        ("bearer: hunter2", "bearer:"),
        ("call(token: str) {", ""),
        ("bypass: stays here", "bypass: stays here"),
        # more lines that are code
        ("import zebra, stripes", ""),
        ("import zebra as z, stripes as s", ""),
        ("import zebra  # the mane", ""),
        ("> import zebra", ""),
        ("- import zebra", ""),
        ("1. import zebra", ""),
        ("> def zebra(a):", ""),
        ("for zebra in stripes:", ""),
        ("for a, zebra in mane.items():  # each", ""),
        ("a\n#+begin_src python\nzebra\n#+end_src\nb", "a\n\nb"),
        ("a\n#+BEGIN_SRC\nzebra\nmane", "a"),
    ],
)
def test_review_cases(text: str, expected: str):
    assert redact(text) == expected


@pytest.mark.parametrize(
    ("text", "private", "expected"),
    [
        # each of these fails if one guard is taken away
        ("key z1y2x3w4v5z1y2x3w4v5 done", (), "key done"),  # long runs that are not hex
        ("ask bob@host now", (), "ask now"),  # "@" with no dotted part
        ("ze\ud800bra", (), "zebra"),  # lone surrogates
        ("the blue zebra app", ("blue", "blue zebra"), "the app"),  # longest name first
        ("the Acme app", ("Acme",), "the app"),  # four characters are enough
    ],
)
def test_each_guard_matters(text: str, private: tuple[str, ...], expected: str):
    assert redact(text, private=private) == expected


def test_what_is_left_of_a_token_is_judged_in_the_same_pass():
    """A later pass would hide this, so it is checked on one pass."""
    pattern = _private_pattern(("zebrafish",))
    assert _one_pass("see zebrafish--verbose now", pattern) == "see now"


def test_the_plural_of_a_private_name_goes_too():
    assert "delta" not in redact("our delta radars work", private=("Delta-Radar",)).lower()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("About the zebra-fish project", True),
        ("About ZebraFish.", True),
        ("About \uff3a\uff45\uff42\uff52\uff41Fish", True),  # full-width letters
        ("About zebras and fishing", False),
    ],
)
def test_holds_private(text: str, expected: bool):
    assert holds_private(text, ("ZebraFish",)) is expected


def test_holds_private_without_names():
    assert not holds_private("anything", ())
