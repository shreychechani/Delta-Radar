---
paths:
  - "src/delta_radar/sources/**"
---
# Sources
- Implement the `Source` protocol in docs/ARCHITECTURE.md §8; register via the `delta_radar.sources` entry point group.
- arXiv: at most one request every 3 seconds and one connection at a time (shared limiter); retries with backoff; descriptive User-Agent with the project URL.
- Full text is cached locally for the user's own use only; never upload or redistribute it. Metadata is fine to store.
- De-duplicate by base ID (drop version suffix), keep the latest version.
- Full text for cards comes from `Source.full_text` (arXiv HTML, PDF fallback); Semantic Scholar search and the eval baseline go through `sources/semantic_scholar.py`.
- Tests use recorded fixtures (`respx`); live calls only in tests marked `@pytest.mark.network`, skipped unless `DELTA_LIVE_TESTS=1`.
