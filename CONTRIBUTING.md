# Contributing to delta-radar

Thanks for helping. The project is early; the best contributions right now are:
1. **Your use case:** open an issue describing how you find papers today and what you'd want from a radar.
2. **A paper it found (or missed):** use the "Paper report" issue template.
3. **A new source** (bioRxiv, journals, conference sites): implement the `Source` protocol in `docs/ARCHITECTURE.md` §8 as a separate package or a PR.

## Development
```
uv sync --all-extras
uv run pytest -q
uv run ruff check . && uv run ruff format . && uv run pyright
```
- Tests first; property tests for parsers and normalisers.
- No network in unit tests (mock with `httpx2.MockTransport`); mark live tests `@pytest.mark.network`.
- Keep the privacy rule: code and file paths never leave the user's machine (`tests/test_no_leak.py`).
- Be kind to arXiv: one request every 3 seconds.

## Pull requests
Small and focused, with tests and a short description of why. CI (tests + security checks) must be green. By contributing you agree your work is licensed under the MIT licence.
