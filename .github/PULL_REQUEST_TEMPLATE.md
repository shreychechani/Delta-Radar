## What and why

## How it was tested
- [ ] `uv run pytest -q` passes
- [ ] `uv run ruff check . && uv run pyright` clean
- [ ] Privacy: no new outgoing fields (or ARCHITECTURE §3 updated and `tests/test_no_leak.py` passes)
- [ ] Docs updated if behaviour or an interface changed
