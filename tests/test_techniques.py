"""The shipped technique list: techniques.yaml."""

import re

import pytest

from delta_radar.taxonomy.loader import (
    Taxonomy,
    _normal,  # the matcher's own normal form, so this can't drift from it
    _tokens,
    load_taxonomy,
    normalize_package,
)


@pytest.fixture(scope="module")
def taxonomy() -> Taxonomy:
    return load_taxonomy()


def test_it_is_loaded_once():
    assert load_taxonomy() is load_taxonomy()


def test_how_many_techniques(taxonomy: Taxonomy):
    assert 240 <= len(taxonomy.techniques) <= 280


def test_slugs_are_valid(taxonomy: Taxonomy):
    bad = [s for s in taxonomy.techniques if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", s)]
    assert bad == []


def test_no_entry_is_empty(taxonomy: Taxonomy):
    empty = []
    for slug, t in taxonomy.techniques.items():
        # A phrase needs a word in it, or it can never match.
        empty += [(slug, p) for p in (t.name, *t.aliases) if not _tokens(p)]
        # An empty model beginning would match every model name.
        entries = (*t.packages, *t.npm, *t.symbols, *t.models)
        empty += [(slug, e) for e in entries if not e.strip()]
    assert empty == []


def test_package_names_are_already_normalised(taxonomy: Taxonomy):
    names = [name for t in taxonomy.techniques.values() for name in t.packages]
    assert [name for name in names if name != normalize_package(name)] == []


def test_model_beginnings_are_lower_case(taxonomy: Taxonomy):
    starts = [start for t in taxonomy.techniques.values() for start in t.models]
    assert [start for start in starts if start != start.lower()] == []


def test_no_phrase_belongs_to_two_techniques(taxonomy: Taxonomy):
    owners: dict[tuple[str, ...], set[str]] = {}
    for slug, t in taxonomy.techniques.items():
        for phrase in (t.name, *t.aliases):
            owners.setdefault(tuple(map(_normal, _tokens(phrase))), set()).add(slug)
    assert {key: slugs for key, slugs in owners.items() if len(slugs) > 1} == {}


# Task 2.6: what public repositories showed to be missing or wrong.
def test_ai_sdk_and_training_code_are_recognised():
    taxonomy = load_taxonomy()
    assert "tool-use" in taxonomy.for_symbol("isStepCount")
    assert not taxonomy.for_npm("ai")  # text generation alone is not tool use
    assert "dialogue-systems" in taxonomy.for_npm("@ai-sdk/react")
    assert "pretraining" in taxonomy.for_symbol("CausalSelfAttention")
    assert "diffusion-models" in taxonomy.for_symbol("GaussianDiffusion")
    assert taxonomy.mentions("how quantizing the KV cache changes it")["quantization"] == 1


def test_using_a_tool_or_model_is_not_working_on_the_technique():
    taxonomy = load_taxonomy()
    assert "molecule-generation" not in taxonomy.for_symbol("MolFromSmiles")
    assert "molecule-generation" not in taxonomy.for_package("rdkit")
    assert taxonomy.for_model("mistralai/mixtral-8x7b") is None
    assert taxonomy.for_model("deepseek-v3") is None
