"""An arXiv HTML page to sections."""

import time
import unicodedata
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from delta_radar.sources.arxiv_html import parse_html, plain_math
from delta_radar.sources.base import FullText, Section

FIXTURE = Path(__file__).parent / "fixtures" / "arxiv" / "paper.html"
FILL = "word " * 700  # 3,500 characters


@pytest.fixture(scope="module")
def sections() -> tuple[Section, ...]:
    return parse_html(FIXTURE.read_bytes())


def everything(sections: tuple[Section, ...]) -> str:
    return "\n".join(text for s in sections for text in (s.title, *s.paragraphs))


def section(title: str, body: str, anchor: str = "S1", kind: str = "section") -> str:
    return (
        f'<section id="{anchor}" class="ltx_{kind}">'
        f'<h2 class="ltx_title ltx_title_{kind}">{title}</h2>{body}</section>'
    )


def p(text: str) -> str:
    return f'<p class="ltx_p">{text}</p>'


def page(body: str) -> tuple[Section, ...]:
    """The body as the first of two sections, long enough to be used."""
    html = section("One", body) + section("Two", p(FILL), "S2")
    return parse_html(f"<html><body><article>{html}</article></body></html>".encode())


def test_fixture_titles_levels_and_anchors(sections):
    assert [(s.title, s.level, s.anchor) for s in sections] == [
        ("1 Introduction", 1, "S1"),
        ("2 Background and Related Work", 1, "S2"),
        ("3 EchoCUA", 1, "S3"),
        ("3.1 EchoTree", 2, "S3.SS1"),
        ("3.2 EchoWait", 2, "S3.SS2"),
        ("5 Experimental Results", 1, "S5"),
        ("5.1 End-to-End Task Execution", 2, "S5.SS1"),
        ("5.2 Decoding Throughput", 2, "S5.SS2"),
        ("5.3 Lossless Speedup", 2, "S5.SS3"),
        ("7 Conclusion", 1, "S7"),
        ("Limitations", 1, "Sx1"),
        ("Appendix A Response Repetition Analysis", 1, "A1"),
        ("A.1 Token Repetition", 2, "A1.SS1"),
        ("A.2 Comparison Between SSSD and SD", 2, "A1.SS2"),
    ]


def test_fixture_whole_paragraphs(sections):
    by_anchor = {s.anchor: s.paragraphs for s in sections}
    assert by_anchor["S3.SS1"] == (
        "At each decoding step, EchoTree drafts candidate tokens from both the current "
        "trajectory and prior tasks, merges them into one speculation tree, and verifies "
        "them in a single forward pass.",
    )
    assert by_anchor["Sx1"] == (
        "EchoCUA works inside the serving stack: EchoTree changes how the engine decodes, "
        "and EchoWait starts and cancels requests on it. It therefore targets self-hosted "
        "open-weight CUAs, the setting of all our experiments.",
    )
    # The formula inside the sentence keeps its number.
    assert by_anchor["S7"] == (
        "EchoCUA shortens the MLLM calls and leverages the post-action waits of a CUA. "
        "EchoTree verifies drafts from earlier responses and from a small GRU in one "
        "speculation tree. EchoWait releases settled screenshots, uses the wait for prefill "
        "and early inference, and passes the tokens of canceled trials to EchoTree as "
        "drafts. On OSWorld and MobileWorld, EchoCUA decodes 1.55–3.09× as fast as "  # noqa: RUF001
        "autoregressive decoding and cuts average task time by 39.7–53.8% with comparable "  # noqa: RUF001
        "task success.",
    )


def test_fixture_keeps_captions_and_drops_the_rest(sections):
    text = everything(sections)
    assert "Table 1: End-to-end execution on OSWorld-100." in text
    for gone in (
        "Computer-use agents (CUAs) alternate between",  # abstract
        "University of Waterloo",  # authors
        "footnotemark",  # note
        "Same task",  # table cell
        "ReVision: Scaling",  # reference
        "Appendix Contents",  # nav
        "Instructions for reporting errors",  # footer
        "Report GitHub Issue",
    ):
        assert gone not in text


@pytest.mark.parametrize(
    "hidden",
    [
        '<span class="ltx_note"><span class="ltx_note_content">HIDDEN</span></span>',
        '<table class="ltx_tabular"><tr><td><p class="ltx_p">HIDDEN</p></td></tr></table>',
        '<table class="ltx_equation"><tr><td>HIDDEN</td></tr></table>',
        '<table class="ltx_equationgroup"><tr><td>HIDDEN</td></tr></table>',
        '<table class="ltx_eqn_table"><tr><td>HIDDEN</td></tr></table>',
        '<span class="ltx_ERROR undefined">HIDDEN</span>',
        "<script>HIDDEN</script>",
        "<style>HIDDEN</style>",
        "<nav>HIDDEN</nav>",
        "<header>HIDDEN</header>",
        "<footer>HIDDEN</footer>",
    ],
)
def test_skipped_inside_a_paragraph(hidden):
    assert page(p(f"Before {hidden} after."))[0].paragraphs == ("Before after.",)


def test_nested_paragraphs_give_one():
    body = f'<figcaption class="ltx_caption">Table 1:<br>{p("Inner.")}</figcaption>'
    assert page(body)[0].paragraphs == ("Table 1: Inner.",)


def test_void_and_stray_end_tags_do_not_end_a_paragraph():
    body = p('One<br></br><img src="x"></div> two <math alttext="2" /> three.')
    assert page(body)[0].paragraphs == ("One two 2 three.",)


def test_an_unfinished_paragraph_is_dropped_not_cut():
    html = section("One", p(FILL)) + section("Two", p("Kept.")) + '<p class="ltx_p">We do'
    assert parse_html(html.encode())[-1].paragraphs == ("Kept.",)


@pytest.mark.parametrize(
    "broken",
    [
        '<div class="ltx_para"><p class="ltx_p">We do not</div> beat the baseline.</p>',
        '<section><p class="ltx_p">It is not</section>',
        # A skipped part that never ends would take the rest of the sentence with it.
        '<p class="ltx_p">We do <span class="ltx_note">1 not beat it.</p>',
    ],
)
def test_a_paragraph_closed_from_outside_is_dropped(broken):
    assert page(p("Kept.") + broken + p("Also kept."))[0].paragraphs == ("Kept.", "Also kept.")


def test_a_heading_closed_from_outside_still_counts():
    html = '<section id="S1"><h2 class="ltx_title_section">One</section>' + section("Two", p(FILL))
    assert [s.title for s in parse_html(html.encode())] == ["One", "Two"]


def test_deeper_headings_are_dropped_and_their_text_stays():
    deeper = '<h4 class="ltx_title ltx_title_subsubsection">Deep</h4>'
    first = page(f"{p('A.')}<section id='S1.SS1.SSS1'>{deeper}{p('B.')}</section>")[0]
    assert first.paragraphs == ("A.", "B.")
    assert "Deep" not in everything((first,))


@pytest.mark.parametrize("anchor", ["1S", "S 1", "S1#x", 'a"b', "S" * 62, ""])
def test_a_strange_id_gives_no_anchor(anchor):
    escaped = anchor.replace('"', "&quot;")
    html = section("One", p(FILL), escaped) + section("Two", p("B."))
    assert parse_html(html.encode())[0].anchor is None


def test_title_is_cut():
    html = section("T" * 500, p(FILL)) + section("Two", p("B."))
    assert parse_html(html.encode())[0].title == "T" * 200


def test_too_little_is_nothing():
    assert parse_html(section("One", p(FILL)).encode()) == ()  # one section
    short = section("One", p("A.")) + section("Two", p("B."), "S2")
    assert parse_html(short.encode()) == ()


def test_too_deep_is_nothing():
    assert page(p("A.")) != ()
    assert page("<div>" * 501 + p("A.")) == ()


def test_limits_stop_the_page():
    many = "".join(section(f"T{i}", p(FILL if i == 0 else "x.")) for i in range(250))
    assert len(parse_html(many.encode())) == 200
    big = "a" * 400_000
    html = section("One", p(big) + p(big)) + section("Two", p(big) + p("after"))
    got = parse_html(html.encode())
    assert [len(s.paragraphs) for s in got] == [2, 0]  # whole paragraphs only


@pytest.mark.parametrize(
    ("alttext", "plain"),
    [
        (r"\times", "×"),  # noqa: RUF001
        (r"53.8\%", "53.8%"),
        (r"$\pm 0.2$", "± 0.2"),
        (r"\sim\approx\leq\geq\rightarrow\cdot", "∼≈≤≥→·"),  # noqa: RUF001
        (r"\alpha+\Lambda", "α+Λ"),  # noqa: RUF001
        (r"10{,}000\text{ms}", "10,000ms"),
        (r"\mathrm{F}_{1}=\mathbf{0.9}", "F_1=0.9"),
        (r"\frac{1}{2}", "[formula]"),
        (r"\leqslant 3", "[formula]"),
        ("1" * 81, "[formula]"),
        (r"x^{2}3", "[formula]"),
        (r"x_{1}0", "[formula]"),
        (r"10^{\mathrm{6}}5", "[formula]"),
        (r"x^{a_{1}}2", "[formula]"),
        (r"x^{2}+3", "x^2+3"),
    ],
)
def test_plain_math(alttext, plain):
    assert plain_math(alttext) == plain


def test_models_clean_their_text_and_are_frozen():
    got = Section(title="A\nB", level=1, anchor="bad anchor", paragraphs=("x\x00\ny", " "))
    assert (got.title, got.anchor, got.paragraphs) == ("A B", None, ("x y",))
    text = FullText(paper_id="2612.47105", version=1, kind="html", sections=(got,))
    with pytest.raises(ValidationError):
        text.version = 2


def check(content: bytes) -> None:
    for found in parse_html(content):
        for text in (found.title, *found.paragraphs):
            assert not {unicodedata.category(c) for c in text} & {"Cc", "Cf", "Cs"}
            assert len(text.splitlines()) <= 1


@given(st.binary(max_size=2_000))
def test_any_bytes_return(content):
    check(content)


TAGS = ["section", "div", "h2", "p", "span", "math", "br", "script", "table", "figcaption"]
CLASSES = [
    "ltx_title_section",
    "ltx_title_subsection",
    "ltx_title_appendix",
    "ltx_p",
    "ltx_caption",
    "ltx_note",
    "ltx_tabular",
    "",
]
PIECES = st.one_of(
    st.builds(
        lambda t, c, a: f'<{t} class="{c}" id="{a}" alttext="{a}">',
        st.sampled_from(TAGS),
        st.sampled_from(CLASSES),
        st.text(max_size=8),
    ),
    st.sampled_from(TAGS).map(lambda t: f"</{t}>"),
    st.text(max_size=20),
    st.sampled_from(["<!--", "<![CDATA[", "<![x", "&#0;", "&#13;", "&#10;", "</", "<", "<?"]),
)


@settings(max_examples=200)
@given(st.lists(PIECES, max_size=40).map("".join))
def test_any_nesting_returns_clean_text(body):
    html = section("One", p(FILL)) + section("Two", p(FILL), "S2") + body
    check(html.encode("utf-8", "replace"))


@pytest.mark.parametrize("piece", ["<div>", "<p class='ltx_p'></div>", "<a ", "&#", "<!--"])
def test_a_hostile_megabyte_is_quick(piece):
    content = (piece * (1_000_000 // len(piece))).encode()
    start = time.monotonic()
    parse_html(content)
    assert time.monotonic() - start < 2


def test_stray_end_tags_under_a_deep_stack_are_quick():
    content = ("<div>" * 499 + "</x>" * 250_000).encode()
    start = time.monotonic()
    parse_html(content)
    assert time.monotonic() - start < 2
