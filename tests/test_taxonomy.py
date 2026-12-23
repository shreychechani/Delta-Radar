import math
from collections import Counter

import pytest
from hypothesis import given
from hypothesis import strategies as st

from delta_radar.taxonomy.idf import MIN_PAPERS, PaperCounts, count_papers, idf
from delta_radar.taxonomy.loader import (
    Taxonomy,
    Technique,
    normalize_package,
    parse_taxonomy,
)
from delta_radar.yamlfile import YamlError

TEXT = """
retrieval:
  rag: {name: Retrieval-augmented generation, aliases: [RAG, retrieval augmentation],
        packages: [llama-index], npm: [llamaindex], symbols: [RetrievalQA]}
  text-embeddings: {name: Text embedding, packages: [sentence-transformers],
        symbols: [SentenceTransformer], models: [bge, e5-small]}
  reranking: {name: Reranking, aliases: [re-ranking, reranker, cross-encoder],
        packages: [sentence-transformers], models: [bge-reranker]}
models:
  lora: {name: LoRA, aliases: [low-rank adaptation]}
  moe: {name: Mixture of experts, aliases: [MoE]}
  encoder-models: {name: Encoder language model, models: [bert]}
  reasoning-models: {name: Reasoning model, models: [o1]}
  fine-grained: {name: Fine grained analysis, aliases: [loss]}
"""


@pytest.fixture(scope="module")
def taxonomy() -> Taxonomy:
    return parse_taxonomy(TEXT)


def test_parsing(taxonomy: Taxonomy):
    lora = taxonomy.techniques["lora"]
    assert lora == Technique(
        slug="lora", name="LoRA", group="models", aliases=("low-rank adaptation",)
    )


@pytest.mark.parametrize(
    "text",
    [
        "a: {Bad_Slug: {name: x}}",
        "a: {x: {name: x, colour: red}}",
        "a: {x: {}}",
        "a: {x: {name: x}}\nb: {x: {name: y}}",
        "a: {x: {name: x, group: other}}",
        "a: {x: {name: x, slug: other}}",
        "a: {x: text}",
        "a: text",
        "- a",
        "",
    ],
)
def test_a_wrong_file_is_refused(text: str):
    with pytest.raises(ValueError):  # noqa: PT011 (pydantic's errors are ValueErrors)
        parse_taxonomy(text)


def test_a_broken_file_is_refused():
    with pytest.raises(YamlError):
        parse_taxonomy("a: [")


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("low-rank adaptation", 1),
        ("Low Rank ADAPTATIONS", 1),
        ("low_rank adaptation", 1),
        ("low-rank\nadaptation", 1),
        ("\uff4c\uff4f\uff57 rank adaptation", 1),  # NFKC
        ("low rank", 0),
        ("LoRA and LoRAs", 2),
        ("lora LORA Lora", 0),
        ("LoRAX", 0),
    ],
)
def test_mentions(taxonomy: Taxonomy, text: str, count: int):
    assert taxonomy.mentions(text)["lora"] == count


def test_acronyms_need_their_own_case(taxonomy: Taxonomy):
    assert taxonomy.mentions("a rag, a Rag, moe") == Counter()
    assert taxonomy.mentions("RAG RAGs MoE") == Counter({"rag": 2, "moe": 1})


def test_a_final_s_is_dropped_only_from_longer_words(taxonomy: Taxonomy):
    assert taxonomy.mentions("rerankers")["reranking"] == 1
    assert taxonomy.mentions("loss")["fine-grained"] == 1
    assert taxonomy.mentions("los")["fine-grained"] == 0


def test_overlaps_all_count(taxonomy: Taxonomy):
    assert taxonomy.mentions("cross-encoder reranking")["reranking"] == 2


def test_the_same_phrase_twice_counts_once(taxonomy: Taxonomy):
    twice = Taxonomy([Technique(slug="a", name="Re-ranker", group="g", aliases=("re rankers",))])
    assert twice.mentions("a re-ranker") == Counter({"a": 1})


_PHRASES = [
    "retrieval augmented generation",
    "low rank adaptation",
    "mixture of experts",
    "text embedding",
    "cross encoder",
]


@given(
    st.sampled_from(_PHRASES),
    st.lists(st.sampled_from([" ", "-", "  ", "\n", " - "]), min_size=3, max_size=3),
    st.lists(st.booleans(), min_size=40, max_size=40),
)
def test_hyphens_spaces_and_case_make_no_difference(
    phrase: str, joins: list[str], upper: list[bool]
):
    taxonomy = parse_taxonomy(TEXT)
    words = phrase.split()
    variant = words[0] + "".join(j + w for j, w in zip(joins, words[1:], strict=False))
    variant = "".join(
        c.upper() if up else c for c, up in zip(variant, upper, strict=False)
    )  # phrases are shorter than 40
    assert taxonomy.mentions(variant) == taxonomy.mentions(phrase)
    assert taxonomy.mentions(phrase)


@given(st.text())
def test_mentions_never_raises(text: str):
    parse_taxonomy(TEXT).mentions(text)


@pytest.mark.parametrize(
    ("name", "normal"),
    [
        ("Sentence_Transformers", "sentence-transformers"),
        ("a.-_b", "a-b"),
        ("llama-index", "llama-index"),
    ],
)
def test_normalize_package(name: str, normal: str):
    assert normalize_package(name) == normal


def test_lookups(taxonomy: Taxonomy):
    assert taxonomy.for_package("Sentence_Transformers") == ("text-embeddings", "reranking")
    assert taxonomy.for_npm("llamaindex") == ("rag",)
    assert taxonomy.for_npm("llama-index") == ()
    assert taxonomy.for_symbol("RetrievalQA") == ("rag",)
    assert taxonomy.for_symbol("retrievalqa") == ()
    assert taxonomy.for_package("unknown") == ()


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("BAAI/bge-reranker-v2-m3", ("bge-reranker", ("reranking",))),
        ("BAAI/BGE_small-en", ("bge", ("text-embeddings",))),
        ("bge", ("bge", ("text-embeddings",))),
        ("bge3", ("bge", ("text-embeddings",))),
        ("intfloat/e5-small-v2", ("e5-small", ("text-embeddings",))),
        ("bert-base-uncased", ("bert", ("encoder-models",))),
        ("bertopic", None),
        ("o1-mini", ("o1", ("reasoning-models",))),
        ("o10", None),
        ("o1x", None),
        ("bge/other", None),
        ("", None),
    ],
)
def test_for_model(taxonomy: Taxonomy, text: str, found: tuple[str, tuple[str, ...]] | None):
    assert taxonomy.for_model(text) == found


def test_techniques_sharing_an_acronym_come_in_a_fixed_order():
    slugs = [f"t{n}" for n in range(8)]
    shared = Taxonomy([Technique(slug=s, name="QED", group="yours") for s in reversed(slugs)])
    assert list(shared.mentions("QED")) == slugs


def test_the_users_own_phrases(taxonomy: Taxonomy):
    wider = taxonomy.with_phrases(["state space tokenizer", "lora", "QED", "QED"])
    assert wider.techniques["lora"] == taxonomy.techniques["lora"]
    assert wider.techniques["QED"] == Technique(slug="QED", name="QED", group="yours")
    assert wider.mentions("State-space tokenizers and QED") == Counter(
        {"state space tokenizer": 1, "QED": 1}
    )
    assert "state space tokenizer" not in taxonomy.techniques


def test_public_terms(taxonomy: Taxonomy):
    expected = {
        "RetrievalQA",
        "llama-index",
        "llamaindex",
        "Retrieval-augmented",
        "Retrieval",
        "augmented",
        "generation",
        "RAG",
        "LoRA",
        "low-rank",
        "rank",
    }
    assert expected <= taxonomy.public_terms
    assert "bge" not in taxonomy.public_terms


def test_count_papers_counts_papers_not_mentions(taxonomy: Taxonomy):
    counts = count_papers(taxonomy, ["LoRA LoRA RAG", "LoRA", "nothing"])
    assert counts == PaperCounts(3, Counter({"lora": 2, "rag": 1}))


def test_too_few_papers_give_one(taxonomy: Taxonomy):
    values = idf(taxonomy, PaperCounts(MIN_PAPERS - 1, Counter({"lora": 400})))
    assert values == dict.fromkeys(taxonomy.techniques, 1.0)
    assert idf(taxonomy, PaperCounts(MIN_PAPERS, Counter({"lora": 400})))["lora"] < 1.0


def test_idf_worked_example(taxonomy: Taxonomy):
    values = idf(taxonomy, PaperCounts(999, Counter({"lora": 99})))
    assert values["lora"] == pytest.approx(math.log(10) / math.log(1000))
    assert values["rag"] == 1.0


@given(st.integers(MIN_PAPERS, 10**7), st.data())
def test_idf_is_between_0_and_1_and_falls(n: int, data: st.DataObject):
    low, high = sorted(data.draw(st.lists(st.integers(0, n), min_size=2, max_size=2)))
    taxonomy = parse_taxonomy("g: {a: {name: a}, b: {name: b}}")
    values = idf(taxonomy, PaperCounts(n, Counter({"a": low, "b": high})))
    assert 0 <= values["b"] <= values["a"] <= 1
    assert (values["a"] > values["b"]) == (low < high)
    assert idf(taxonomy, PaperCounts(n, Counter({"a": n})))["a"] == 0
