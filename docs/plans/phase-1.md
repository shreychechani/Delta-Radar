# Phase 1 plan: Papers in

Status: **approved** (D1 to D5 as recommended).

## 1. Goal
`dradar fetch` brings the last N days of arXiv papers into the local database, politely and only once, and prepares them for matching, so that Phase 3 can rank them without waiting for the network.

**Accept (from BUILD_PLAN):** 30-day backfill works · re-run is a no-op · tests use recorded fixtures, no live network.

## 2. Tasks

| Task | What | Skill(s) | Needs |
|---|---|---|---|
| 1.1 | `sources/base.py` (paper model, plugin protocol, registry), new config fields | `test-driven-development`, `property-based-testing` | plan approved |
| 1.2a | `sources/limiter.py`: one request at a time, 3 s apart, on the whole machine | `test-driven-development` | none |
| 1.2b | `sources/arxiv.py`: `fetch_new`, `search`, parsing, retries | `test-driven-development`, `property-based-testing`, `supply-chain-risk-auditor` | 1.1, 1.2a, fixtures |
| 1.3 | `sources/hf_daily.py`, code-link detection | `test-driven-development`, `property-based-testing` | 1.2b |
| 1.4a | `store.py`: migration 2, saving papers, fetched days, vectors | `test-driven-development`, `property-based-testing` | 1.1 |
| 1.4b | `embed.py`: pinned model, checked download, no telemetry | `test-driven-development`, `supply-chain-risk-auditor` | 1.1 |
| 1.4c | `ingest.py`, `dradar fetch`, first part of `tests/test_no_leak.py` | `test-driven-development`, `delta-radar-design`, `verification-before-completion` | all above |

1.1 and 1.2a are independent. After 1.1, 1.4a and 1.4b can be built in any order. Every builder starts from `main` after the previous PR is merged.

All HTTP is `httpx2`; all network tests use `httpx2.MockTransport` (https://pydantic.dev/docs/httpx2/advanced/transports/), never `respx`. `.claude/rules/sources.md` and `.claude/agents/builder.md` still say `respx`; Phase 0 D1 replaced it, and this plan wins.

**Once, before 1.2b: record the fixtures.** This is real network, so it needs Shrey's OK (the sandbox asks). Six requests, no key, no cost. arXiv metadata is CC0 (https://info.arxiv.org/help/api/tou.html), so it can live in the public repo. The Hugging Face answer holds user names and avatars, so only five fields are kept.
```sh
mkdir -p tests/fixtures/arxiv tests/fixtures/hf
UA='delta-radar/dev (+https://github.com/shreychechani/Delta-Radar)'
A='https://export.arxiv.org/api/query'
curl -sS -A "$UA" "$A?search_query=cat:cs.IR+AND+submittedDate:%5B202612080000+TO+202612090000%5D&start=0&max_results=5&sortBy=submittedDate&sortOrder=ascending" -o tests/fixtures/arxiv/day.xml; sleep 3
curl -sS -A "$UA" "$A?id_list=2106.09685,hep-th/9901001,1706.03762&max_results=3" -o tests/fixtures/arxiv/ids.xml; sleep 3
curl -sS -A "$UA" "$A?search_query=cat:cs.IR+AND+submittedDate:%5B199001010000+TO+199001020000%5D&max_results=5" -o tests/fixtures/arxiv/empty.xml; sleep 3
curl -sS -A "$UA" -w '%{http_code}\n' "$A?id_list=not-an-id" -o tests/fixtures/arxiv/error.xml; sleep 3
curl -sS -A "$UA" 'https://huggingface.co/api/daily_papers?date=2026-12-15&limit=5' | jq '[.[] | {paper: (.paper | {id, title, publishedAt, upvotes, githubRepo})}]' > tests/fixtures/hf/daily.json
curl -sS -A "$UA" 'https://huggingface.co/api/daily_papers?date=2026-12-19&limit=5' > tests/fixtures/hf/empty.json
```
Write the HTTP status printed for `error.xml` in the PR text. `ids.xml` matters most: LoRA has a GitHub link in its abstract, `hep-th/9901001` has an old-style ID, and all three are later versions.

### 1.1 Paper model, plugin protocol, registry
Create `src/delta_radar/sources/__init__.py` (docstring only), `src/delta_radar/sources/base.py`, `tests/test_sources_base.py`. Change `config.py`, `tests/test_config.py`, ARCHITECTURE §4 and §8.

```python
# sources/base.py. Imports nothing from store.py, ingest.py or a concrete source.
PROJECT_URL = "https://github.com/shreychechani/Delta-Radar"
USER_AGENT = f"delta-radar/{__version__} (+{PROJECT_URL})"
ENTRY_POINT_GROUP = "delta_radar.sources"

class SourceError(Exception): ...            # message is safe to print: no URL, no path, no text from the server

def clean_text(text: str) -> str: ...
PaperId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9:._/-]{0,99}$")]
CodeUrl = Annotated[str, StringConstraints(
    pattern=r"^https://(github\.com|gitlab\.com|codeberg\.org|bitbucket\.org)/[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$")]

class Paper(BaseModel):                      # extra="forbid", frozen=True
    id: PaperId                              # base ID, no version
    version: int = Field(default=1, ge=1)
    source: str
    title: str                               # cleaned, 1 to 1,000 characters
    abstract: str                            # cleaned, 1 to 20,000 characters
    authors: tuple[str, ...] = ()            # cleaned, empty names dropped
    categories: tuple[str, ...] = ()         # the primary one first
    published: AwareDatetime                 # when version 1 was submitted
    code_url: CodeUrl | None = None

class PaperSignal(BaseModel):                # extra="forbid", frozen=True
    paper_id: PaperId
    upvotes: int = Field(ge=0)
    code_url: CodeUrl | None = None

@runtime_checkable
class Source(Protocol):
    name: str
    rate_limit_seconds: float
    def fetch_new(self, since: datetime, until: datetime, categories: Sequence[str]) -> Iterator[Paper]: ...
    def search(self, query: str, window: tuple[date, date], limit: int) -> Iterator[Paper]: ...

def make_client(*, follow_redirects: bool = False) -> httpx2.Client: ...
def load_source(name: str) -> Source: ...
```
- `clean_text`: every whitespace run (line breaks too) becomes one space, then characters in Unicode categories `Cc`, `Cf` and `Cs` are dropped, then strip. This keeps terminal escape codes and hidden direction marks out of every later view. Run it as a `BeforeValidator`, so the length limits apply to the cleaned text.
- `fetch_new`: papers first submitted between `since` and `until`, both with a time zone. A source ignores categories it doesn't know. It may return a paper twice; the store removes duplicates.
- `make_client`: `headers={"User-Agent": USER_AGENT}`, `limits=httpx2.Limits(max_connections=1)` (https://pydantic.dev/docs/httpx2/advanced/resource-limits/), `timeout=httpx2.Timeout(60, connect=10)`. Always call it as `base.make_client(...)`, so that one patch covers every request in tests.
- `load_source`: looks in `_BUILT_IN: dict[str, str]` first (empty in this task; 1.2b adds `"arxiv": "delta_radar.sources.arxiv:ArxivSource"`), then in `importlib.metadata.entry_points(group=ENTRY_POINT_GROUP, name=name)` (https://docs.python.org/3/library/importlib.metadata.html). Both load through `EntryPoint(...).load()`, then call the result with no arguments. A built-in name always wins, so a plugin can't replace arXiv.

| Problem | `SourceError` message |
|---|---|
| no such name | `There is no source called "<name>". Check sources in config.toml.` |
| two packages offer it | `Two installed packages provide a source called "<name>".` |
| load or call fails | `The source "<name>" could not be loaded (<ErrorClass>).` |
| not a `Source` (`isinstance`) | `The source "<name>" does not follow the delta-radar source interface.` |

A loaded source whose `.name` differs from the requested name gets the same "does not follow the delta-radar source interface" message.

**`config.py`**, three fields on `Config`:
```python
categories: tuple[Category, ...] = ("cs.LG", "cs.CL", "cs.AI", "cs.CV", "cs.IR", "stat.ML")   # 1 to 30, duplicates removed
sources: tuple[SourceName, ...] = ("arxiv",)       # at least 1, duplicates removed; ^[a-z][a-z0-9_-]{0,31}$
hf_daily: bool = True
def is_category(text: str) -> bool: ...
```
`is_category`: `^[a-z]+(-[a-z]+)?\.[A-Za-z]{2,}(-[a-z]+)?$`, or one of the nine names without a dot: `gr-qc hep-ex hep-lat hep-ph hep-th math-ph nucl-ex nucl-th quant-ph` (https://arxiv.org/category_taxonomy). A whole archive such as `cs` is refused: `use arXiv category names such as cs.LG, not a whole archive`.

**Tests:** `clean_text` properties (running it twice changes nothing; no control character or double space left); each limit; naive `published` refused; each registry message with a patched `entry_points`; a plugin called `arxiv` doesn't win over a built-in; a good fake plugin loads; `make_client` sends exactly the User-Agent above; categories accepted (`cs.LG`, `hep-th`, `cond-mat.mes-hall`, `physics.acc-ph`) and refused (`cs`, `CS.LG`, `cs.LG OR all:x`, empty list); the bad value never appears in the `ConfigError`.

### 1.2a Rate limiter
Create `src/delta_radar/sources/limiter.py`, `tests/test_limiter.py`. Add `limiter.py` to ARCHITECTURE §1.

arXiv's limit covers "all of the machines under your control", one connection at a time (https://info.arxiv.org/help/api/tou.html). A scheduled fetch and an AI app may run together, so the limit must hold between processes. A tiny SQLite file is the lock: standard library, works on every system, and freed by the system if a process dies.

```python
class RateLimiter:
    def __init__(self, path: Path, seconds: float, *, patience: float = 300.0,
                 clock: Callable[[], float] | None = None,          # None → time.time, looked up at call time
                 sleep: Callable[[float], None] | None = None) -> None: ...   # None → time.sleep, same
    @contextmanager
    def slot(self) -> Iterator[None]: ...
    def back_off(self, seconds: float) -> None: ...   # only inside a slot: a longer pause after this one
```
`slot()`:
1. Make the folder (0o700) and the file (0o600) as `Store` does. Open a new connection each time: `timeout=min(0.5, patience)`, `isolation_level=None`.
2. `BEGIN EXCLUSIVE`, retried on `SQLITE_BUSY` until a `time.monotonic()` deadline of `patience`, so that Ctrl-C works while queued; `CREATE TABLE IF NOT EXISTS slot (id INTEGER PRIMARY KEY CHECK (id = 1), next_at REAL NOT NULL)`; read `next_at`.
3. Sleep once for `min(max(next_at - now, 0), 120)` seconds. The cap stops a changed clock from blocking for hours.
4. Yield. In `finally`: store `next_at = now + max(seconds, back_off seconds)`, `COMMIT`, close. The 3 seconds count from the **end** of the request. The time is written after the request, so a process killed mid-request leaves no pause.

Still locked after `patience` → `SourceError("Another delta-radar is using arXiv right now. Try again in a few minutes.")`. Any other `sqlite3.Error` or `OSError` → `SourceError("The arXiv rate limit file could not be used (<ErrorClass>).")`. Never go ahead without the lock.

**Tests** (fake clock and sleep): first slot doesn't wait; the second waits the rest of the 3 s; `back_off(30)` waits 30; an error or `KeyboardInterrupt` inside the slot still records the time; a clock set back a day waits at most 120 s; a property test over random gaps shows each start is ≥ 3 s after the previous end; two threads never overlap; a second connection holding the lock gives the "Another delta-radar" error with `patience=0.1`.

### 1.2b arXiv source
Create `src/delta_radar/sources/arxiv.py`, `tests/test_arxiv.py`. Change `base.py` (one `_BUILT_IN` entry). `uv add feedparser` (6.0.x, BSD-2; decision D1). API: https://info.arxiv.org/help/api/user-manual.html.

```python
API_URL = "https://export.arxiv.org/api/query"
PAGE_SIZE = 1000                              # arXiv allows 2,000; smaller pages answer faster
MAX_RESULTS = 30_000                          # arXiv's cap per query

def split_id(text: str) -> tuple[str, int | None] | None: ...
class FeedPage(NamedTuple): total: int; count: int; papers: list[Paper]   # count includes skipped entries
def parse_feed(content: bytes) -> FeedPage: ...

class ArxivSource:
    name: str = "arxiv"
    rate_limit_seconds: float = 3.0
    def __init__(self, *, http_client: httpx2.Client | None = None, limiter: RateLimiter | None = None) -> None: ...
    # fetch_new and search as in the protocol
```
The default limiter file is `default_db_path().parent / "arxiv-limit.db"`. With no `http_client`, each query opens one client and closes it at the end.

**`split_id`** accepts `2512.01234`, `2512.01234v2`, `hep-th/9901001v3`, `math.GT/0309136`, an `arXiv:` prefix, and `http(s)://(www.|export.)arxiv.org/(abs|pdf)/…`. Forms: `\d{4}\.\d{4,5}` or `[a-z-]+(\.[A-Z]{2})?/\d{7}`, then an optional `v[1-9]\d{0,3}` (versions 1 to 9999). ASCII digits only. Anything else → `None`. Phase 2.3 reuses it for seed papers.

**`parse_feed`**: `feedparser.parse(io.BytesIO(content))`. Always a stream: given a string or bytes, `feedparser` may treat it as a URL or file name and open it.
- `total` from `feed.opensearch_totalresults`. If it is missing or not a number, or `bozo` is set → a private `_Unreadable` error (the caller retries).
- An entry whose `id` contains `/api/errors` → `SourceError("arXiv did not accept the request.")`, no retry.
- Fields: `id` → `split_id` · `published` → `datetime.fromisoformat` · `title`, `summary`, `authors[].name` · categories: `arxiv_primary_category["term"]` first, then the other `tags[].term`, keeping only `is_category(...)`, because arXiv also lists ACM and MSC codes such as `I.2.7` there.
- An entry that can't be read is skipped and counted; one warning per page: `Skipped 2 papers from arXiv that could not be read.` One bad entry never loses the page.

**`fetch_new`**: `(cat:cs.LG OR cat:cs.CL …) AND submittedDate:[YYYYMMDDHHMM TO YYYYMMDDHHMM]` in UTC, `since` rounded down and `until` rounded up to the minute, `sortBy=submittedDate`, `sortOrder=ascending`. A naive time, `since >= until`, or a string that fails `is_category` → `ValueError`. (Checked live while planning: the filter uses the version 1 date, and one weekday in the six default categories had 629 papers.)

**`search`**: words are `re.findall(r"[^\W_]+(?:-[^\W_]+)*", query)`, at most 12, joined as `all:"word" AND all:"word"`; the quotes keep words such as `OR` harmless. Add `submittedDate` from the first day 0000 to the day after the last day 0000. `sortBy=relevance`, `sortOrder=descending`, `limit` 1 to 200. No words → `ValueError`.

**Paging:** `start` grows by `count`. Stop at `total` or `limit`. In `fetch_new`, `total > MAX_RESULTS` → `SourceError("That is too many papers for one arXiv request. Use fewer days or categories.")`. `search` just stops at its `limit`, however large `total` is, and never yields more than `limit`, even if the server sends more.

**One request**, up to 4 tries, each in its own `limiter.slot()`, redirects off. Waits before tries 2, 3, 4: 10, 30, 60 s, set with `back_off`, so other processes wait too. `Retry-After` in whole seconds can lengthen a wait, up to 120 s.

| Answer | Action | Message after the last try |
|---|---|---|
| 200, readable | parse | |
| 200, unreadable, or no entries although `start < total` (a known arXiv hiccup) | retry | `arXiv sent an answer delta-radar could not read. Try again later.` |
| 429, 503 | retry | `arXiv is rate-limiting. Wait a few minutes and run the command again.` |
| other 5xx | retry | `arXiv returned HTTP <status>. Try again later.` |
| `httpx2.TransportError` (includes timeouts) | retry | `Could not reach arXiv. Check your connection and run the command again.` |
| 400 whose body is arXiv's error entry | stop | `arXiv did not accept the request.` |
| anything else | stop | `arXiv returned HTTP <status>.` |

Before each retry, log a warning: `arXiv is rate-limiting; retrying in 10 s` or `arXiv did not answer; retrying in 10 s`. Use `logging.getLogger(__name__)`; Python prints warnings to stderr with no setup. Raise `SourceError` after the `except` block, as `llm.py` does, so no library error stays attached to it.

**Tests:** the four recorded files (LoRA is version 2 and `2106.09685`; `hep-th/9901001` is kept whole; the empty feed gives no papers and no retry; the error file gives the message and exactly one request); hand-written entries for ACM codes, a title with a line break, an abstract with `a < b` and a literal `<b>` left as they are, an escape code removed, one broken entry between two good ones; `split_id` round trip as a property; exact query strings; two pages; an empty page and then a good one; every row of the table; `Retry-After: 45` and `Retry-After: 9999`; the limiter is used once per try; `isinstance(ArxivSource(), Source)`.

### 1.3 Hugging Face Daily Papers and code links
Create `src/delta_radar/sources/hf_daily.py`, `tests/test_hf_daily.py`. Change `base.py` (`find_code_url`), `arxiv.py` (use it), their tests, and ARCHITECTURE §1 (one line).

```python
# base.py
def find_code_url(*texts: str | None) -> str | None: ...   # the first link found, texts in order
# hf_daily.py
class HFDaily:                                # a signal, not a Source: it finds no papers of its own
    name: str = "hf_daily"
    def __init__(self, *, http_client: httpx2.Client | None = None) -> None: ...
    def signals(self, day: date) -> list[PaperSignal]: ...
```
- `find_code_url`: finds `github.com`, `gitlab.com`, `codeberg.org` or `bitbucket.org` followed by `/owner/repo`, with or without `https://` and `www.`. The host must not follow a letter, digit, `.`, `-` or `@`, so `evilgithub.com` and `gist.github.com` don't match. Drops anything after the repo, a trailing `.` and a trailing `.git`. Skips the owners `orgs`, `topics`, `features`, `sponsors`, `about`, `marketplace`. Returns `https://host/owner/repo`, which must match `CodeUrl`, or `None`. delta-radar stores the link and never opens it.
- arXiv parser: `code_url = find_code_url(arxiv_comment, summary)`.
- `signals`: `GET https://huggingface.co/api/daily_papers?date=YYYY-MM-DD&limit=100`. The endpoint is in Hugging Face's published API (https://huggingface.co/.well-known/openapi.md); the limit without an account is 500 requests per 5 minutes (https://huggingface.co/docs/hub/rate-limits), and we need one per day fetched. No token is read or sent.
- Validate with pydantic, ignoring unknown fields; read only `paper.id`, `paper.upvotes` (missing → 0) and `paper.githubRepo` (passed through `find_code_url`). Skip an ID that `split_id` refuses. `[]` is normal at weekends.
- It is optional, so no retries: a transport error, a status other than 200, or an unreadable body → `SourceError("Hugging Face Daily Papers did not answer.")`.

**Tests:** both recorded files; a property test that any text gives `None` or a valid `CodeUrl`; `https://github.com/microsoft/LoRA.` in a sentence; `github.com/a/b.git`, `/tree/main`, `github.io` pages and `evilgithub.com/a/b` (must be `None`); the comment wins over the abstract; the three failures; a bad item is skipped and the rest kept; no `Authorization` header even with `HF_TOKEN` set.

### 1.4a Store: papers, fetched days, vectors
Change `store.py`, `tests/test_store.py` and ARCHITECTURE §5. Create `tests/test_store_papers.py`.

Migration 2 (full-text search in task 3.4 becomes migration 3):
```sql
CREATE TABLE fetched_days (source TEXT NOT NULL, category TEXT NOT NULL, day TEXT NOT NULL,
  papers INTEGER NOT NULL, fetched_at TEXT NOT NULL, PRIMARY KEY (source, category, day));
ALTER TABLE papers ADD COLUMN hf_upvotes INTEGER;      -- NULL: never seen on Hugging Face Daily Papers
CREATE INDEX papers_by_published ON papers (published);
```
```python
class SaveCounts(NamedTuple): new: int = 0; updated: int = 0
class FetchedDay(NamedTuple): papers: int; fetched_at: datetime
class PaperText(NamedTuple): paper_id: str; version: int; title: str; abstract: str

# methods on Store
def save_papers(self, papers: Iterable[Paper], *, at: datetime) -> SaveCounts: ...
def save_day(self, papers: Sequence[Paper], *, source: str, day: date,
             categories: Sequence[str], at: datetime) -> SaveCounts: ...
def save_signals(self, signals: Sequence[PaperSignal], *, source: str, day: date, at: datetime) -> None: ...
def fetched_days(self, source: str, since: date) -> dict[tuple[str, date], FetchedDay]: ...   # key: (category, day)
def count_papers(self, since: datetime) -> int: ...          # by published
def count_to_embed(self, model: str) -> int: ...
def papers_to_embed(self, model: str, limit: int) -> list[PaperText]: ...   # newest published first
def save_embeddings(self, model: str, rows: Sequence[tuple[PaperText, bytes]]) -> None: ...
```
Every saving method runs in one `BEGIN IMMEDIATE` transaction (a private `_transaction()` context manager), so a day is stored with its `fetched_days` rows or not at all. `sqlite3.Error` → `StoreError`, as in the existing methods. `store.py` may import `sources.base`, nothing else from `sources`.

**Saving a paper**

| Stored | Incoming | Result |
|---|---|---|
| nothing | any | insert, `new + 1` |
| version 3 | version 2 | ignore |
| version 2 | version 2, same fields | nothing is written, not even `fetched_at` |
| version 2 | version 2, changed fields (a category added) | update, `updated + 1` |
| version 2 | version 3 | update, `updated + 1` |

An incoming `code_url` of `None` never removes a stored link and is not a change. When the title or abstract changes, delete that paper's `embeddings` rows, so the vector is made again. Leave `sentences` alone (note for Phase 4 below). `published` uses `_timestamp`; lists use `json.dumps(..., ensure_ascii=False)`.

`save_day` writes one row per category, each with the count of the whole request. `save_signals` sets `hf_upvotes`, and `code_url` only where it is empty, for papers already stored; it ignores the rest and writes one `fetched_days` row with category `*`. `save_embeddings` inserts only if the paper still has the version, title and abstract that were embedded (`INSERT OR REPLACE … SELECT … FROM papers WHERE id = ? AND version = ? AND title = ? AND abstract = ?`), because another process may have updated it.

**Tests:** every table row; a property test that versions of one paper saved in any order end the same, with the highest version; saving a day twice changes nothing (compare a full dump); a failure in the middle rolls back papers and day together; signals for unknown papers are ignored; a changed abstract removes the vector, a changed category keeps it; a stale vector isn't saved; newest first. A version 1 database with a paper, a card and usage rows upgrades to version 2 with all rows kept. `test_fresh_database_reaches_version_1` now expects version 2 and the new table; that change is expected here.

### 1.4b Embeddings
Create `src/delta_radar/embed.py`, `tests/test_embed.py`. Change ARCHITECTURE §1 and §7 and `.github/dependabot.yml`. `uv add fastembed numpy "onnxruntime>=1.23,<1.29"` (D1, D2), with a comment above the `onnxruntime` line that says why it is capped. In `dependabot.yml`, `uv` entry: `ignore: [{dependency-name: "onnxruntime", versions: [">=1.29"]}]`.

```python
MODEL_ID = "bge-small-en-v1.5-onnx-Q@aa8f8b06"        # stored in embeddings.model
DIMENSIONS = 384
class EmbedError(Exception): ...              # printed in the terminal; may hold a path, never return it from an MCP tool

def model_dir() -> Path: ...                  # default_db_path().parent / "models" / MODEL_ID with "@" as "-"
def model_ready(folder: Path | None = None) -> bool: ...     # all files there, with the right sizes
def download_model(*, http_client: httpx2.Client | None = None) -> Path: ...
def paper_text(title: str, abstract: str) -> str: ...        # f"{title}\n{abstract}"
def to_blob(vector: np.ndarray) -> bytes: ...                # little-endian float32, 1,536 bytes
def from_blob(blob: bytes) -> np.ndarray: ...

class Embedder:
    def __init__(self, folder: Path | None = None) -> None: ...
    def embed(self, texts: Sequence[str]) -> np.ndarray: ...  # shape (n, 384), float32, length-1 rows
```
**Download.** `fastembed` can't pin a model version, so we fetch the files ourselves and hand it the folder. Address: `https://huggingface.co/qdrant/bge-small-en-v1.5-onnx-Q/resolve/aa8f8b060edb00e03bfdd08813a2949946c8ba55/<file>`.

| File | Bytes | Check |
|---|---|---|
| `model_optimized.onnx` | 66,465,124 | SHA-256 `51f1bd0addd6e859e42c2c8021a5e5461385bb676a649f4b269aa445449f2431` |
| `tokenizer.json` | 711,396 | git blob `688882a79f44442ddc1f60d70334a7ff5df0fb47` |
| `tokenizer_config.json` | 1,242 | git blob `75305659f7795d4549f0e23688b52fa20a32f925` |
| `special_tokens_map.json` | 695 | git blob `9bbecc17cabbcbd3112c14d6982b51403b264bfa` |
| `config.json` | 706 | git blob `0d7726d0cdccb62ee17c03bd1595cff07199b8f8` |

Re-check these with `https://huggingface.co/api/models/qdrant/bge-small-en-v1.5-onnx-Q/revision/<commit>?blobs=true`; if one differs, stop and report. Hugging Face gives no SHA-256 for the small files: download each once, check it with `git hash-object`, and put its SHA-256 in the code, so all five are pinned the same way.

Use `base.make_client(follow_redirects=True)` (Hugging Face redirects to its file servers; the checksum is what we trust). Stream each file into a temporary folder next to the final one, stop if it grows past its size, check size and SHA-256, then rename the folder into place. If another process finished first, keep its copy. On any failure, delete the temporary folder.

**No telemetry (D2).** One private function imports the libraries, and nothing else in `src/` may. In this order:
1. Set `ORT_DISABLE_TELEMETRY`, `HF_HUB_DISABLE_TELEMETRY` and `HF_HUB_OFFLINE` to `"1"` in `os.environ`. All three count only if set before the import (https://huggingface.co/docs/huggingface_hub/package_reference/environment_variables). `huggingface_hub` comes with `fastembed`; offline mode stops it from making any request.
2. `import onnxruntime`, then `onnxruntime.disable_telemetry_events()` (for Windows).
3. `from fastembed import TextEmbedding`.

Importing `delta_radar.embed` must not import any of them, so `dradar --version` stays fast.

**Embedder:** `TextEmbedding("BAAI/bge-small-en-v1.5", cache_dir=str(folder.parent), providers=["CPUExecutionProvider"], specific_model_path=str(folder))`, then `.embed(texts, batch_size=64)`. The model needs no prefix for papers (https://huggingface.co/BAAI/bge-small-en-v1.5). A wrong shape or a value that isn't finite → `EmbedError`.

| Problem | `EmbedError` message |
|---|---|
| download failed | `The matching model could not be downloaded (<HTTP status or ErrorClass>). Check your connection and run the command again.` |
| wrong size or checksum | `The downloaded matching model did not match its checksum, so it was deleted. Run the command again.` |
| load failed | `The matching model could not be loaded (<ErrorClass>). Delete <folder> and run the command again.` |

**Tests:** patch the file table with tiny fake files: good download; wrong hash; too long; cut off; HTTP 404; an existing good folder sends no request; no partial folder is left behind. Blob round trip as a property. Fake `onnxruntime` and `fastembed` packages on `sys.path` that record `os.environ` when imported: all three variables are already set, and `disable_telemetry_events` was called. No other file under `src/` imports `onnxruntime`, `fastembed` or `huggingface_hub`. The installed `onnxruntime` is older than 1.29. One `network` + `slow` test with the real model (67 MB): two texts about rerankers are closer to each other than to one about protein folding. Run that once with Shrey's OK and paste the output.

### 1.4c `dradar fetch`
Create `src/delta_radar/ingest.py`, `tests/test_ingest.py`, `tests/test_fetch.py`, `tests/test_no_leak.py`. Change `cli.py`; ARCHITECTURE §1 (`ingest.py`), §2 and §3 (allowlist, D6); PRD §5.2 and BUILD_PLAN 1.2 ("API/RSS" → "API").

```python
SETTLE = timedelta(days=7)
RECHECK = timedelta(hours=12)
Progress = Callable[[str, int, int], None]     # label, done, total

class FetchReport(BaseModel):
    days: int; new: int; updated: int; embedded: int; ready: int; warnings: tuple[str, ...]

def needs_fetch(day: date, last: FetchedDay | None, now: datetime, *, trust_empty: bool = False) -> bool: ...
def refresh(store: Store, config: Config, *, days: int, now: datetime,
            progress: Progress | None = None) -> FetchReport: ...
```
**Which days to ask for.** arXiv announces a paper up to several days after it is submitted, and the API filters on the submission date. Asking only for papers "since the last run" would lose the late ones for good. So each UTC day is asked for again until it has settled. `needs_fetch`:
1. Never fetched → yes.
2. Fetched less than 12 hours ago → no. (arXiv: asking the same thing more than once a day is unnecessary.) A `fetched_at` in the future counts as old.
3. Fetched at least 7 days after the day ended, with at least one paper (or `trust_empty`) → no, for good.
4. Otherwise → yes. An empty old day is checked again on later runs, because arXiv sometimes answers "0 papers" by mistake.

**`refresh`:**
1. Load the sources in `config.sources`.
2. For each source, go through the days from today back to `today - days`, newest first. For each day, call `fetch_new(midnight, next midnight, <only the categories that need it>)`, then `save_day`. Newest first, so a stopped run still has the most useful papers.
3. If `config.hf_daily`: the same days with `trust_empty=True`, then `save_signals`. On the first `SourceError`, stop asking, add the warning `Hugging Face Daily Papers did not answer, so its votes and code links are missing for now.`, and go on.
4. If `count_to_embed` is more than 0: download the model if needed, then embed 256 papers at a time and save each batch. Otherwise don't load the model at all.
5. `ready` = `count_papers(midnight of the first day)`. By now every stored paper has a vector.

A `SourceError` from a paper source ends the run. Days already saved stay saved, so the next run carries on from there. Phase 3 calls `refresh` from `dradar radar`.

**`dradar fetch [--days N] [--json]`**, default 7, from 1 to 90. Progress bars go to stderr, only when it is a terminal, and disappear at the end: `Fetching papers`, `Reading Hugging Face`, `Preparing papers`. Before a download: `Downloading the matching model once (67 MB).` on stderr. The header line below always comes first, except with `--json`. Copy:
```
dradar · fetch · last 30 days · 6 categories
4,812 new papers, 37 updated. 18,204 papers ready.
```
- Nothing new: `Nothing new. 18,204 papers from the last 30 days are ready.` Nothing at all: `No papers found for these categories in the last 7 days.`
- `1 new paper`, `1 day`, `1 category` in the singular. Warnings go to stderr after the result.
- `--json`: the `FetchReport` fields, nothing else on stdout.
- `ConfigError`, `StoreError`, `SourceError`, `EmbedError` → message on stderr, exit 1. After an `EmbedError`, add `The papers are saved.`
- Ctrl-C → `Stopped. Run the same command to carry on.`, exit 130.

**`tests/test_no_leak.py`, first part.** Run `dradar fetch --days 2` and a `search` with a recording transport behind `base.make_client`, in a folder named `DRADARCANARY-project` holding a fake `.git/config`, `.netrc` and `.env` with canaries, and with canary values in `HF_TOKEN`, `HUGGING_FACE_HUB_TOKEN` and the four model key variables. Every request: `GET`, empty body, `https`, host `export.arxiv.org` or `huggingface.co`; only the parameters `search_query`, `start`, `max_results`, `sortBy`, `sortOrder`, `date`, `limit`; only the headers `Host`, `User-Agent`, `Accept`, `Accept-Encoding`, `Connection`; the exact User-Agent; no canary and no home path anywhere. Task 2.5 extends this file.

**Tests:** the acceptance pair, with a fixed `now` and a fake embedder: a 30-day backfill, then the same call again sends **zero** requests and leaves a full database dump unchanged; 13 hours later only today and the unsettled days are asked for. Every branch of `needs_fetch`, plus a property test that a settled day is never asked for again. A new category fetches only that category. arXiv fails on the third day: two days are saved, and the next run asks only for the rest. Hugging Face fails: exit 0 with a warning. `hf_daily = false` sends nothing to Hugging Face. The CLI texts, `--json`, exit codes and Ctrl-C.

**Proof for acceptance (real network, with Shrey's OK):** run `time uv run dradar fetch --days 30` twice and paste both outputs, the number of requests, the time per stage and the papers embedded per second. If preparing 7 days of papers takes more than 3 minutes on Shrey's Mac, stop and report: the PRD promises a first result in under 5 minutes.

## 3. Decisions
**Shrey decides D1 to D5. The rest are technical picks, listed so they can be challenged.**

- **D1. New packages: `feedparser`, `fastembed`, `numpy`, and `onnxruntime` as a named version range.** The first three are on the approved list in ARCHITECTURE §7. `onnxruntime` comes with `fastembed` anyway; naming it lets us cap its version (D2). Licences: BSD-2, Apache-2.0, BSD, MIT. `fastembed` also brings `huggingface-hub`, `requests`, `pillow`, `loguru`, `mmh3`, `tokenizers` and others. Each gets a `supply-chain-risk-auditor` pass first. Alternative: call `onnxruntime` and `tokenizers` directly, with fewer packages but more code of our own; the fallback if the audit finds a problem. `tenacity` (also on the list) is still not needed.
- **D2. Keep `onnxruntime` below 1.29, and switch its telemetry off.** From 1.29, official builds on macOS and Linux send usage events to Microsoft by default (https://github.com/microsoft/onnxruntime/blob/v1.32.0/docs/Privacy.md); 1.28 does this only on Windows (https://github.com/microsoft/onnxruntime/blob/v1.28.0/docs/Privacy.md). That would break rule 2, "No telemetry". Pick: use 1.28, which has no sender on macOS and Linux, **and** set the documented off switches. Cost: an older version. If a security fix ever needs a newer one, the switch is already in place, and we decide then. There are no 1.28 packages for Intel Macs; the range allows older versions for them, untested.
- **D3. alphaXiv: not in Phase 1, and never by scraping.**
  - *What it is:* a reading and discussion site on top of arXiv papers: trending feeds, search, comments, AI answers, researcher profiles, and some papers published there directly.
  - *What it allows:* its terms (https://www.alphaxiv.org/terms, last revised April 17, 2026) forbid "data mining, robots, scraping, or similar data gathering or extraction methods" and limit use to personal use. `robots.txt` lets crawlers in, but the terms are stricter, so the terms decide.
  - *Official way in:* an MCP server (https://www.alphaxiv.org/docs/mcp) that needs an alphaXiv account or key. I found no public REST API documentation, and the terms don't say whether another tool may use the server.
  - *What it adds for us:* little for finding new papers, since we already get them from arXiv. Its trending feed is similar to Hugging Face Daily Papers, which has a published API and needs no account.
  - *Pick:* **later, only with permission.** Shrey can ask alphaXiv (https://github.com/alphaxiv/feedback/issues) whether an open-source tool may read the trending feed with the user's own key. If yes, it becomes an optional plugin after v0.1.0. Until then, people using Claude Code or Codex can connect alphaXiv's own MCP server next to delta-radar; that needs nothing from us.
- **D4. Hugging Face Daily Papers is on by default**, off with `hf_daily = false`. It adds votes and code links. It receives only dates and, like any website, the user's IP address. If it fails, the fetch still works. Alternative: off by default, which means fewer contacts and a signal few people would find.
- **D5. Real network runs.** Shrey's OK is needed three times: recording fixtures (6 requests), the real model test (67 MB download), and the 30-day acceptance run (about 35 requests to arXiv, about 31 to Hugging Face). None uses an API key or costs money.
- **D6. Changes to PRD and ARCHITECTURE.** (a) "`fetch_new` since last run" would lose papers announced late, so days are asked for again until 7 days old. (b) `fetch_new` gets an `until`, so we can ask day by day. `full_text` joins the protocol in 4.1, with its code. (c) arXiv's RSS is dropped: it holds only the latest announcement, stops at 2,000 papers and is empty at weekends (https://info.arxiv.org/help/rss.html), so a weekly run can't use it. (d) The allowlist in §3 gains "dates and page numbers" for paper sources, and the fixed model file address for Hugging Face. (e) Vectors are removed when a paper's text changes, instead of being keyed by a content hash: same effect, no extra column.
- **D7. The arXiv API, not OAI-PMH.** arXiv recommends OAI-PMH for full copies, but it lists papers by last change, not by submission, and needs a second parser. It is the fallback if the API turns out unreliable.
- **D8. Plugins load only if named in `sources`.** Installing a package is not enough to run its code inside delta-radar.
- **D9. At most 90 days per fetch.** Enough for the 30-day eval window, and polite to arXiv. Search mode covers older papers.
- **D10. Migration 2 is used here,** so full-text search (Phase 0, D9) becomes migration 3.

No new skill, plugin or MCP server is needed.

## 4. Risks
| Risk | Caught by |
|---|---|
| Two processes together break arXiv's limit | One lock file for the whole machine (1.2a), with a two-thread test |
| arXiv answers with an empty or broken page | Retries in 1.2b; an empty old day is never marked as finished (1.4c) |
| A library phones home without us seeing it (native code doesn't use Python's sockets, so our test block can't stop it) | Version cap, off switches, a test on both, one import point (1.4b) |
| Preparing papers is too slow on a normal laptop | Measured in the 1.4c proof with a stop rule; newest papers first |
| Hostile text in a title or abstract | `clean_text` on every paper; strict patterns for IDs and links; nothing is opened or run |
| The Hugging Face answer changes shape | Optional: a warning, never a failed fetch |
| The model files change or are tampered with | Fixed commit, size and SHA-256 for every file |
| A checksum was copied wrong into this plan | Re-check against the API before use (1.4b) |

## 5. Out of scope
Ranking, profiles, technique matching, `dradar radar`, full text and PDFs, Semantic Scholar, bioRxiv, alphaXiv, RSS, OAI-PMH, looking up papers by ID (2.3 adds it for seed papers), deleting old papers, schedules, and any model call.

**Notes for later phases**
- 3.1: the store has `hf_upvotes` and `code_url` for the boosts. First fix the gap: Hugging Face signals for papers not yet stored are dropped, and settled days are never asked again (for example after adding a category), so a missing vote would wrongly rank a paper lower.
- 4.1: a new version of a paper leaves its old `sentences` rows in place, because claims point to them. Decide there how sentences and cards follow a new version.
- 4.1: do not build a file path directly from `paper_id`; it may hold `/` and `..`.
- 6.1: a daily run makes about 8 arXiv requests, too slow for the 45-second limit of an agent tool. That tool should ask the user to run `dradar fetch` first (BUILD_PLAN 6.1, open item b).
- 6.5: the README must not suggest that arXiv endorses delta-radar.

Approve this plan before building? (yes / changes)
