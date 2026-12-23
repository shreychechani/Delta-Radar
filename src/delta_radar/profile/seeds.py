"""The papers a project already values: the profile's seeds and its .bib file.

A .bib file is untrusted, so it is only read for arXiv IDs and titles, and anything
that goes wrong ends in a warning with a fixed text.

https://bibtexparser.readthedocs.io/en/main/customize.html
"""

import logging
import re
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple

from bibtexparser.entrypoint import parse_string
from bibtexparser.library import Library
from bibtexparser.middlewares import (
    LibraryMiddleware,
    RemoveEnclosingMiddleware,
    ResolveStringReferencesMiddleware,
)

from delta_radar.profile.model import Profile, ProfileError, project_file, read_file
from delta_radar.sources.arxiv import seed_id
from delta_radar.sources.base import clean_text

_MAX_BIB = 2_000_000
_MAX_EXPANDED = 10_000_000  # characters in all fields, after @string definitions are filled in
_MAX_SEEDS = 200
_MAX_TITLE = 300
_UNREADABLE = "The .bib file could not be read."

# Where an arXiv ID hides when there is no eprint field.
_ID_FIELDS = ("url", "doi", "journal", "note", "howpublished", "volume")
_ARXIV_ID = re.compile(
    r"arxiv(?:\.org/(?:abs|pdf)/|[.:]\s*)"
    r"(\d{4}\.\d{4,5}(?!\d)|[a-z-]+(?:\.[A-Z]{2})?/\d{7}(?!\d))",
    re.IGNORECASE | re.ASCII,
)
_ACCENT = re.compile(r"""\\["'^~=.`]""")
_COMMAND = re.compile(r"\\[A-Za-z]+\s*")
_BRACES_AND_MATHS = str.maketrans("", "", "{}$")

# It logs what it can't parse, with text from the file.
logging.getLogger("bibtexparser").setLevel(logging.CRITICAL + 1)


class SeedList(NamedTuple):
    ids: tuple[str, ...]
    titles: tuple[str, ...]
    """Of the papers without an arXiv ID."""
    warnings: tuple[str, ...]


class BibPapers(NamedTuple):
    ids: tuple[str, ...]
    titles: tuple[str, ...]
    failed: int | None
    """Entries that could not be read; None if nothing could."""


class _SizeCheck(LibraryMiddleware):
    """Stops a file in which a long @string is used many times.

    The next step copies the value into every field that uses it, so a small file
    could ask for gigabytes.
    """

    def transform(self, library: Library) -> Library:
        expanded = 0
        for entry in library.entries:
            expanded += sum(len(field.value) for field in entry.fields)
            if expanded > _MAX_EXPANDED:
                raise ValueError("too large once @string is filled in")
        return library


def _arxiv_id(fields: Mapping[str, str]) -> str | None:
    found = seed_id(fields.get("eprint", "").strip())
    if found is not None:
        return found
    for name in _ID_FIELDS:
        for match in _ARXIV_ID.finditer(fields.get(name, "")):
            found = seed_id(match[1])
            if found is not None:
                return found
    return None


def _title(written: str) -> str | None:
    """The title without its LaTeX markup. No LaTeX decoding."""
    text = _COMMAND.sub("", _ACCENT.sub("", written)).translate(_BRACES_AND_MATHS)
    text = clean_text(text)
    return text if 0 < len(text) <= _MAX_TITLE else None


def read_bibtex(text: str) -> BibPapers:
    """The arXiv IDs in a BibTeX file, and the titles of the entries without one."""
    unreadable = BibPapers((), (), None)
    if "\0" in text:  # UTF-16, or not text at all
        return unreadable
    try:
        library = parse_string(
            text,
            # Fixed here, because the default may change.
            parse_stack=[
                ResolveStringReferencesMiddleware(),
                _SizeCheck(),
                RemoveEnclosingMiddleware(),
            ],
        )
        ids: dict[str, None] = {}
        titles: dict[str, None] = {}
        for entry in library.entries:
            fields = {field.key.lower(): field.value for field in entry.fields}
            found = _arxiv_id(fields)
            if found is not None:
                ids[found] = None
            elif (title := _title(fields.get("title", ""))) is not None:
                titles[title] = None
        return BibPapers(tuple(ids), tuple(titles), len(library.failed_blocks))
    except Exception:  # the parser raises many types on bad text
        return unreadable


def read_seeds(root: Path, profile: Profile) -> SeedList:
    """The profile's seeds, then the .bib file's papers; at most 200."""
    bib = BibPapers((), (), 0)
    warnings = []
    if profile.bibtex is not None:
        try:
            path = project_file(root, profile.bibtex, (".bib",), _MAX_BIB)
            data = read_file(path, _MAX_BIB)
        except ProfileError as error:
            warnings.append(f"Skipped the .bib file: {error}.")
        else:
            bib = read_bibtex(data.decode("utf-8-sig", "replace"))
            if bib.failed is None:
                warnings.append(_UNREADABLE)
            elif bib.failed:
                noun = "entry" if bib.failed == 1 else "entries"
                warnings.append(f"{bib.failed} {noun} in the .bib file could not be read.")
    ids = tuple(dict.fromkeys((*profile.seeds, *bib.ids)))
    titles = bib.titles
    if len(ids) + len(titles) > _MAX_SEEDS:
        warnings.append(f"Only the first {_MAX_SEEDS} seed papers are used.")
        ids = ids[:_MAX_SEEDS]
        titles = titles[: _MAX_SEEDS - len(ids)]
    return SeedList(ids, titles, tuple(warnings))
