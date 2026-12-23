"""Techniques and how they are recognised in text, package lists, code and model names."""

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from functools import cache
from importlib import resources

from pydantic import BaseModel, ConfigDict

from delta_radar.yamlfile import load_yaml

_SLUG = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_TOKEN = re.compile(r"[^\W_]+")


class Technique(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    slug: str
    name: str
    """Shown to people and sent to models; also a phrase."""
    group: str
    aliases: tuple[str, ...] = ()
    """Phrases in papers, READMEs and notes."""
    packages: tuple[str, ...] = ()
    """PyPI or import names, normalised."""
    npm: tuple[str, ...] = ()
    symbols: tuple[str, ...] = ()
    """Exact names in code and config keys."""
    models: tuple[str, ...] = ()
    """Lower-case beginnings of model names."""


def normalize_package(name: str) -> str:
    """https://packaging.python.org/en/latest/specifications/name-normalization/"""
    return re.sub(r"[-_.]+", "-", name).lower()


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall(unicodedata.normalize("NFKC", text))


def _normal(token: str) -> str:
    folded = token.casefold()
    if len(folded) > 3 and folded.endswith("s") and not folded.endswith("ss"):
        return folded[:-1]
    return folded


def _lookup(pairs: Iterable[tuple[str, str]]) -> dict[str, tuple[str, ...]]:
    """(term, slug) pairs as term -> slugs, in the order given, without repeats."""
    found: dict[str, dict[str, None]] = {}
    for term, slug in pairs:
        found.setdefault(term, {})[slug] = None
    return {term: tuple(slugs) for term, slugs in found.items()}


class Taxonomy:
    techniques: dict[str, Technique]
    public_terms: frozenset[str]
    """Names that redaction keeps although they look like code."""

    def __init__(self, techniques: Iterable[Technique]) -> None:
        self.techniques = {technique.slug: technique for technique in techniques}
        every = self.techniques.values()

        public: set[str] = set()
        acronyms: list[tuple[str, str]] = []
        phrases: set[tuple[tuple[str, ...], str]] = set()
        for technique in every:
            public.update(technique.symbols, technique.packages, technique.npm)
            for phrase in (technique.name, *technique.aliases):
                for word in phrase.split():
                    public.update((word, *word.split("-")))
                tokens = _tokens(phrase)
                if len(tokens) == 1 and sum(char.isupper() for char in tokens[0]) >= 2:
                    acronyms.append((tokens[0], technique.slug))  # exact case only
                elif tokens:
                    phrases.add((tuple(map(_normal, tokens)), technique.slug))
        self.public_terms = frozenset(public - {""})
        self._acronyms = _lookup(acronyms)
        # By first token, so each token of a text costs one lookup.
        self._phrases: dict[str, list[tuple[list[str], str]]] = {}
        for tokens, slug in sorted(phrases):
            self._phrases.setdefault(tokens[0], []).append((list(tokens), slug))

        # Slugs and display names, not aliases. A slug wins over a name.
        self._names: dict[tuple[str, ...], str] = {}
        for text, slug in [(s, s) for s in self.techniques] + [(t.name, t.slug) for t in every]:
            self._names.setdefault(tuple(map(_normal, _tokens(text))), slug)

        self._packages = _lookup(
            (normalize_package(name), t.slug) for t in every for name in t.packages
        )
        self._npm = _lookup((name, t.slug) for t in every for name in t.npm)
        self._symbols = _lookup((name, t.slug) for t in every for name in t.symbols)
        self._models = _lookup((start, t.slug) for t in every for start in t.models)
        self._model_starts = sorted(self._models, key=len, reverse=True)

    def with_phrases(self, phrases: Iterable[str]) -> "Taxonomy":
        """This list plus the user's own terms. A phrase that is already a slug is skipped."""
        own = [
            Technique(slug=phrase, name=phrase, group="yours")
            for phrase in phrases
            if phrase not in self.techniques
        ]
        return Taxonomy([*self.techniques.values(), *own])

    def slug_for(self, text: str) -> str | None:
        """The technique this is the slug or display name of, whatever the case or hyphens."""
        if text in self.techniques:
            return text
        return self._names.get(tuple(map(_normal, _tokens(text))))

    def mentions(self, text: str) -> Counter[str]:
        """slug -> number of mentions. Overlapping phrases all count."""
        tokens = _tokens(text)
        normals = [_normal(token) for token in tokens]
        found: Counter[str] = Counter()
        for i, token in enumerate(tokens):
            slugs = set(self._acronyms.get(token, ()))
            if token.endswith("s"):
                slugs.update(self._acronyms.get(token[:-1], ()))
            found.update(sorted(slugs))  # a set's order changes from run to run
            for phrase, slug in self._phrases.get(normals[i], ()):
                if normals[i : i + len(phrase)] == phrase:
                    found[slug] += 1
        return found

    def for_package(self, name: str) -> tuple[str, ...]:
        return self._packages.get(normalize_package(name), ())

    def for_npm(self, name: str) -> tuple[str, ...]:
        return self._npm.get(name, ())

    def for_symbol(self, name: str) -> tuple[str, ...]:
        return self._symbols.get(name, ())

    def for_model(self, text: str) -> tuple[str, tuple[str, ...]] | None:
        """(matched beginning, slugs) for a model name; the longest beginning wins."""
        name = text.lower().replace("_", "-").rsplit("/", 1)[-1]
        for start in self._model_starts:
            if not name.startswith(start):
                continue
            following = name[len(start) : len(start) + 1]
            # "o1" is not "o10", "bert" is not "bertopic".
            if following.isalpha() or (start[-1:].isdigit() and following.isdigit()):
                continue
            return start, self._models[start]
        return None


def parse_taxonomy(text: str) -> Taxonomy:
    """Read {group: {slug: {fields}}}. YamlError or ValueError if the file is wrong."""
    groups = load_yaml(text)
    if not isinstance(groups, dict):
        raise ValueError("the technique list must hold groups")
    found: dict[str, Technique] = {}
    for group, entries in groups.items():
        if not isinstance(entries, dict):
            raise ValueError(f"group {group} must hold techniques")
        for slug, fields in entries.items():
            if not _SLUG.fullmatch(slug) or slug in found:
                raise ValueError(f"bad or repeated slug: {slug}")
            if not isinstance(fields, dict) or {"slug", "group"} & fields.keys():
                raise ValueError(f"bad fields for {slug}")
            found[slug] = Technique.model_validate({**fields, "slug": slug, "group": group})
    return Taxonomy(found.values())


@cache
def load_taxonomy() -> Taxonomy:
    """The list that ships with delta-radar, read once."""
    shipped = resources.files("delta_radar.taxonomy") / "techniques.yaml"
    return parse_taxonomy(shipped.read_text(encoding="utf-8"))
