"""How rare each technique is in the local papers: rare ones say more about a paper."""

import math
from collections import Counter
from collections.abc import Iterable
from typing import NamedTuple

from delta_radar.taxonomy.loader import Taxonomy

MIN_PAPERS = 500


class PaperCounts(NamedTuple):
    total: int
    by_slug: Counter[str]
    """Papers that mention it, not mentions."""


def count_papers(taxonomy: Taxonomy, texts: Iterable[str]) -> PaperCounts:
    total = 0
    by_slug: Counter[str] = Counter()
    for text in texts:
        total += 1
        by_slug.update(taxonomy.mentions(text).keys())
    return PaperCounts(total, by_slug)


def idf(taxonomy: Taxonomy, counts: PaperCounts) -> dict[str, float]:
    """1 for a technique in no paper, 0 for one in every paper.

    With fewer than MIN_PAPERS papers the counts mean little, and every value is 1.
    """
    n = counts.total
    if n < MIN_PAPERS:
        return dict.fromkeys(taxonomy.techniques, 1.0)
    return {
        slug: math.log((n + 1) / (counts.by_slug[slug] + 1)) / math.log(n + 1)
        for slug in taxonomy.techniques
    }
