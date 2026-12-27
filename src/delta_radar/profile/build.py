"""What a profile says about a project, and the part of it that may leave the machine.

The weights come from the saved repo scan (technique list terms and counts only), the
notes and the seed papers. Notes and seeds are matched each time the profile is loaded,
so an edit counts at once.

ProfileView is for this machine. facts() is the only way from it to a model or an MCP
result.
"""

import hashlib
import json
import math
import re
import unicodedata
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from delta_radar.profile.model import load_profile, load_scan, private_names, save_scan
from delta_radar.profile.notes import read_notes
from delta_radar.profile.repo_scan import Hit, RepoScan, scan_repo
from delta_radar.profile.seeds import read_seeds
from delta_radar.redact import holds_private
from delta_radar.store import Store
from delta_radar.taxonomy.loader import Taxonomy

# Kind of evidence -> (strength, whether it grows with the number of files or papers).
# Strongest first, which is the order of "why".
_EVIDENCE = {
    "notes": (0.7, False),
    "symbol": (0.6, True),
    "seeds": (0.6, True),
    "import": (0.5, True),
    "model": (0.5, True),
    "readme": (0.35, False),
    "declared": (0.35, False),
}
_LABELS = {"notes": "notes", "seeds": "seed papers"}
_MIN_WEIGHT = 0.30
_MAX_TECHNIQUES = 25
_MAX_WHY = 4
_MAX_SEED_TITLES = 20
_YOUR_WEIGHT = "your weight"
# The one-letter endings need a longer name before them, or "p.m." would count.
_FILE_ENDING = re.compile(
    r"\.(?:py|ipynb|js|jsx|ts|tsx|md|txt|rst|org|pdf|bib|tex|json|yaml|yml|toml|ini|cfg|env"
    r"|csv|tsv|xml|html|doc|docx|ppt|pptx|xls|xlsx|zip|tar|gz|log|sh|cpp|hpp|java|rs|go|rb|mat"
    r"|pt|pth|ckpt|onnx|safetensors|pkl|npy|npz|parquet|db|sqlite|png|jpg|jpeg|svg)$"
    r"|[^.]{2}\.[chmr]$",
    re.IGNORECASE,
)

_MODEL = ConfigDict(extra="forbid", frozen=True)


class ProfileTechnique(BaseModel):
    model_config = _MODEL

    slug: str
    name: str
    weight: float
    yours: bool
    """The weight is the one you set."""
    why: tuple[str, ...]


class Seed(BaseModel):
    model_config = _MODEL

    id: str | None
    title: str | None


class ProfileView(BaseModel):
    """For this machine only."""

    model_config = _MODEL

    name: str
    scanned_files: int | None
    scanned_at: datetime | None
    techniques: tuple[ProfileTechnique, ...]
    notes: str
    """Cleaned, as a model would get them."""
    seeds: tuple[Seed, ...]
    trusted_authors: tuple[str, ...]
    trusted_venues: tuple[str, ...]
    warnings: tuple[str, ...]


class TechniqueTerm(BaseModel):
    model_config = _MODEL

    name: str
    weight: float


class ProfileFacts(BaseModel):
    """Everything about a profile that may leave the machine (ARCHITECTURE §3).

    MCP results also leave out the trusted names.
    """

    model_config = _MODEL

    techniques: tuple[TechniqueTerm, ...]
    notes: str
    seed_titles: tuple[str, ...]
    trusted_authors: tuple[str, ...]
    trusted_venues: tuple[str, ...]


def rescan(root: Path, taxonomy: Taxonomy, *, now: datetime) -> RepoScan:
    """Read the project again and save what it shows."""
    scan = scan_repo(root, taxonomy)
    save_scan(root, scan, at=now)
    return scan


def fingerprint(root: Path) -> str:
    """Changes when what the profile says about the project changes."""
    profile = load_profile(root)
    seeds = read_seeds(root, profile)
    saved = load_scan(root)
    said = [
        profile.model_dump(mode="json"),
        read_notes(root, profile).raw,
        seeds.ids,
        seeds.titles,
        None if saved is None else saved[0].model_dump(mode="json"),  # without its time
    ]
    return hashlib.sha256(json.dumps(said, sort_keys=True).encode()).hexdigest()


def _weigh_all(
    hits: Iterable[Hit], noted: Collection[str], seeded: Mapping[str, int]
) -> dict[str, tuple[float, tuple[str, ...]]]:
    """slug -> (weight, why), from the repo hits, the notes and the seed papers."""
    # slug -> kind -> (files or papers, term). Of several terms, the most files wins.
    found: dict[str, dict[str, tuple[int, str]]] = {}
    for hit in sorted(hits, key=lambda h: (-h.files, h.term)):
        found.setdefault(hit.slug, {}).setdefault(hit.kind, (hit.files, hit.term))
    for slug in noted:
        found.setdefault(slug, {})["notes"] = (1, _LABELS["notes"])
    for slug, papers in seeded.items():
        found.setdefault(slug, {})["seeds"] = (papers, _LABELS["seeds"])

    weights = {}
    for slug, kinds in found.items():
        values, why = [], []
        for kind, (strength, grows) in _EVIDENCE.items():
            if kind in kinds:
                count, label = kinds[kind]
                reach = 0.5 + 0.1 * min(count, 5) if grows else 1.0
                values.append(1 - strength * reach)
                why.append(label)
        weight = round(1 - math.prod(values), 2)
        weights[slug] = weight, tuple(dict.fromkeys(why))[:_MAX_WHY]
    return weights


def _looks_like_a_path(title: str) -> bool:
    for token in unicodedata.normalize("NFKC", title).split():
        word = token.lstrip("([{<\"'").rstrip(")]}>\"'.,;:!?")
        if (
            (len(word) > 1 and word[0] in "/~")
            or "\\" in word
            or "://" in word
            or word.count("/") >= 2
            or _FILE_ENDING.search(word)
        ):
            return True
    return False


def load_view(root: Path, taxonomy: Taxonomy, store: Store) -> tuple[ProfileView, Taxonomy]:
    """The profile with its weights, and the taxonomy with your own terms added."""
    profile = load_profile(root)
    taxonomy = taxonomy.with_phrases(profile.techniques)
    notes = read_notes(root, profile)
    seed_list = read_seeds(root, profile)
    saved = load_scan(root)
    scan, scanned_at = (None, None) if saved is None else saved

    stored = store.papers_by_id(seed_list.ids)
    seeds: list[Seed] = []
    seeded: Counter[str] = Counter()  # papers that mention it
    for paper_id in seed_list.ids:
        paper = stored.get(paper_id)
        seeds.append(Seed(id=paper_id, title=None if paper is None else paper.title))
        if paper is not None:
            seeded.update(taxonomy.mentions(f"{paper.title}\n{paper.abstract}").keys())
    private = private_names(root, profile.name)
    hidden = 0
    for title in seed_list.titles:
        seeded.update(taxonomy.mentions(title).keys())
        # A .bib file is the only source of these, so they are checked before they can leave.
        if holds_private(title, private) or _looks_like_a_path(title):
            hidden += 1
        else:
            seeds.append(Seed(id=None, title=title))
    warnings = notes.warnings + seed_list.warnings
    if hidden:
        titles = ".bib title looks" if hidden == 1 else ".bib titles look"
        warnings += (
            f"{hidden} {titles} private (a file path, or this project's name). "
            "Seed titles like that are only matched on this machine.",
        )

    hits = () if scan is None else scan.hits
    computed = _weigh_all(hits, taxonomy.mentions(notes.raw), seeded)

    def technique(slug: str, weight: float, why: tuple[str, ...], yours: bool) -> ProfileTechnique:
        name = taxonomy.techniques[slug].name
        return ProfileTechnique(slug=slug, name=name, weight=weight, yours=yours, why=why)

    # Yours don't count toward the limit, so they are set aside before it applies.
    strongest = sorted(
        (
            technique(slug, weight, why, False)
            for slug, (weight, why) in computed.items()
            if weight >= _MIN_WEIGHT and slug not in profile.techniques
        ),
        key=lambda t: (-t.weight, t.slug),
    )[:_MAX_TECHNIQUES]
    yours = [
        technique(slug, weight, (_YOUR_WEIGHT,), True)
        for slug, weight in profile.techniques.items()
        if weight > 0  # 0 hides it
    ]

    view = ProfileView(
        name=profile.name,
        scanned_files=None if scan is None else scan.files,
        scanned_at=scanned_at,
        techniques=tuple(sorted(strongest + yours, key=lambda t: (-t.weight, t.slug))),
        notes=notes.clean,
        seeds=tuple(seeds),
        trusted_authors=profile.trusted_authors,
        trusted_venues=profile.trusted_venues,
        warnings=warnings,
    )
    return view, taxonomy


def facts(view: ProfileView) -> ProfileFacts:
    """The part of a profile that may leave the machine. Each field is picked by name."""
    titles = [seed.title for seed in view.seeds if seed.title is not None]
    return ProfileFacts(
        techniques=tuple(TechniqueTerm(name=t.name, weight=t.weight) for t in view.techniques),
        notes=view.notes,
        seed_titles=tuple(titles[:_MAX_SEED_TITLES]),
        trusted_authors=view.trusted_authors,
        trusted_venues=view.trusted_venues,
    )
