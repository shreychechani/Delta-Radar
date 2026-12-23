# Phase 2 plan: Profiles

Status: **approved.**

## 0. What Shrey needs to approve
Nothing in this phase calls a model, uses an API key or costs money.

1. **Two packages.** `pyyaml` (you approved it in Phase 0; it is already installed through `fastembed`) and `bibtexparser` 2.1 (on the approved list; it brings one package that is not, `pylatexenc`). Both MIT. (D1)
2. **No `keyring` yet.** API keys keep coming from environment variables only. (D2)
3. **Real network, twice, both free:** one arXiv request to record a test file, and the final check on five repos, which asks arXiv only for the seed papers you give it. (D3)
4. **Five real repos for the final check.** You pick them. Please don't use eval profiles 6 to 10: they must stay unseen until Gate A. (D3)
5. **Two files per project.** `.delta/profile.yaml` is yours, and delta-radar never rewrites it. `.delta/scan.json` is delta-radar's. You edit the profile by hand; there is no edit command. (D4)
6. **Notes are cleaned before a model sees them:** code, file paths, code names and secrets are removed. Notes files and `.bib` files must be inside the project folder. (D5)
7. **The suggested answer to "How do you want to run it?" is never a paid one.** You have to choose a paid key yourself. (D6)
8. **Choosing agent mode says plainly that it isn't ready yet.** The setup lines come with the MCP server in Phase 6. (D7)
9. **The technique list in the appendix** (248 terms). Skim it for anything missing from your own field.

## 1. Goal
`dradar init` turns a repo, notes or seed papers into a short, editable list of techniques, without any code, path or project name being able to leave the machine.

**Accept (from BUILD_PLAN):** on 5 real repos the technique lists look right to Shrey · no-leak test passes.

## 2. Tasks

| Task | What | Skill(s) | Needs |
|---|---|---|---|
| 2.0 | Three leftovers from Phase 1 | `test-driven-development` | plan approved |
| 2.1a | YAML reader, taxonomy matcher, IDF | `test-driven-development`, `property-based-testing`, `supply-chain-risk-auditor` | none |
| 2.1b | `techniques.yaml` (appendix) | `test-driven-development` | 2.1a |
| 2.5a | `redact.py` | `test-driven-development`, `property-based-testing` | 2.1b |
| 2.2a | `repo_scan.py`: safe file walk, Python, notebooks | `test-driven-development`, `property-based-testing` | 2.1b |
| 2.2b | `repo_scan.py`: dependency files, configs, JS/TS, README | `test-driven-development` | 2.2a |
| 2.3a | `profile/model.py`, `profile/notes.py` | `test-driven-development`, `property-based-testing` | 2.2a, 2.5a |
| 2.3b | `profile/seeds.py`, looking up papers by ID | `test-driven-development`, `property-based-testing`, `supply-chain-risk-auditor` | 2.0, 2.3a, fixture |
| 2.3c | `profile/build.py`: weights, and what may leave the machine | `test-driven-development`, `property-based-testing` | 2.2b, 2.3b |
| 2.4a | `agent/modes.py`, writing `config.toml` | `test-driven-development` | none |
| 2.4b | `dradar init` | `test-driven-development`, `delta-radar-design` | 2.3c, 2.4a |
| 2.4c | `dradar profile`; seeds in `dradar fetch` | `test-driven-development`, `delta-radar-design` | 2.4b |
| 2.5b | No-leak test on a sample repo; audit-hook test | `test-driven-development`, `verification-before-completion` | 2.4c |
| 2.6 | Five real repos, with Shrey (no code) | `verification-before-completion` | 2.5b |

`redact.py` is 2.5 in BUILD_PLAN but comes early, because notes go through it. The builder runs at **high** effort for 2.5a, 2.2a and 2.3c. Every builder starts from `main` after the previous PR is merged.

Rules for all tasks:
- Error messages follow the existing pattern: raised outside the `except` block, so no library error stays attached.
- `ProfileError` and `ScanError` messages may hold a path. They are for the terminal and must never be returned from an MCP tool.
- Tests mock HTTP with `httpx2.MockTransport`, never `respx`. (`.claude/rules/sources.md` and `.claude/agents/builder.md` still say `respx`; the main session should fix those two lines.)
- Fake secrets and private names in tests contain `DRADARCANARY`.
- Two tasks may pass 400 lines. If so, split them here and nowhere else: 2.3a (the registry and `notes.py` become a second PR) and 2.4b (the "already has a profile" table becomes a second PR, and until then an existing profile stops `init` with exit 1).

**Once, before 2.3b: record one fixture** (real network, Shrey's OK, no key):
```sh
curl -sS -A 'delta-radar/dev (+https://github.com/shreychechani/Delta-Radar)' -w '%{http_code}\n' \
  'https://export.arxiv.org/api/query?id_list=2106.09685,2106.99999&start=0&max_results=2' \
  -o tests/fixtures/arxiv/missing.xml
```
It shows what arXiv answers for a well-formed ID that doesn't exist; the manual doesn't say. Write the HTTP status in the PR text.

### 2.0 Leftovers from Phase 1
Change `sources/base.py`, `sources/arxiv.py`, `sources/hf_daily.py`, `ingest.py`, their tests, and one sentence in ARCHITECTURE §2.

**1. No size limit on answers.**
```python
# base.py
class Answer(NamedTuple): status: int; headers: httpx2.Headers; body: bytes
class TooLarge(Exception): ...
def get_capped(client: httpx2.Client, url: str, params: Mapping[str, str], max_bytes: int) -> Answer: ...
```
Uses `client.stream("GET", …, follow_redirects=False)` and `iter_bytes(65_536)`, counts decoded bytes, and raises `TooLarge` before keeping more than `max_bytes`. arXiv: 50,000,000; `TooLarge` → `SourceError(_UNREADABLE)`, no retry. Hugging Face: 20,000,000; its existing `except Exception` turns it into the usual warning.

**2. The last `Retry-After` is dropped.** In `ArxivSource._request`, when no try is left and `result.retry_after` is above 0, call `self._limiter.back_off(result.retry_after)` before leaving the loop, so the next command waits too.

**3. A clock set ahead can settle a day early.** The first rule of `needs_fetch` becomes `if last is None or last.fetched_at > now: return True`. A fetch time in the future is not trusted; the new fetch stores a correct time, so it happens once.

This changes two existing expectations in `tests/test_ingest.py`: the row `FetchedDay(5, NOW + timedelta(hours=1))` now expects `True` (the 0-paper row already does), and the "settled day" property holds only for `now >= fetched_at`.

**Tests:** an answer of exactly the limit passes and one byte more fails; a small gzip body that unpacks past the limit fails; a last 429 with `Retry-After: 90` leaves a 90 s pause in the limiter; a day fetched with the clock 30 days ahead is asked for again once the clock is right, and only once.

### 2.1a YAML reader, taxonomy matcher, IDF
Create `src/delta_radar/yamlfile.py`, `src/delta_radar/taxonomy/{__init__,loader,idf}.py`, `tests/test_yamlfile.py`, `tests/test_taxonomy.py`. Change `store.py`, ARCHITECTURE §1 and §7. Run `uv add "pyyaml>=6.0.5,<7"`.

**`yamlfile.py`**
```python
class YamlError(Exception):            # message: "line 7: this key appears twice"; never holds file text
def load_yaml(text: str) -> object: ...
```
- Private subclass of `yaml.BaseLoader`, run with `loader.get_single_data()` and `loader.dispose()` in `finally`. `BaseLoader` keeps every value as text. That matters: the normal loader reads the seed `2410.12340` as a number and turns it into `2410.1234`, a different paper.
- `compose_node`: an `AliasEvent` → error `aliases are not supported`. `construct_mapping`: a repeated key → error `this key appears twice`.
- More than 64 KB, `yaml.YAMLError` (line from `problem_mark`), `RecursionError` or `ValueError` → `YamlError`. Reasons are fixed texts: the two above, `is too large`, `is not valid YAML`.
- Docs: https://pyyaml.org/wiki/PyYAMLDocumentation; loader behaviour read in the installed 6.0.5 source.

**`taxonomy/loader.py`**
```python
class Technique(BaseModel):            # extra="forbid", frozen
    slug: str                          # ^[a-z0-9]+(-[a-z0-9]+)*$ in the file
    name: str                          # shown to people and sent to models; also a phrase
    group: str
    aliases: tuple[str, ...] = ()      # phrases in papers, READMEs and notes
    packages: tuple[str, ...] = ()     # PyPI or import names, normalised
    npm: tuple[str, ...] = ()
    symbols: tuple[str, ...] = ()      # exact names in code and config keys
    models: tuple[str, ...] = ()       # lower-case beginnings of model names

class Taxonomy:
    techniques: dict[str, Technique]
    public_terms: frozenset[str]       # see 2.5a
    def __init__(self, techniques: Iterable[Technique]) -> None: ...
    def with_phrases(self, phrases: Iterable[str]) -> "Taxonomy": ...   # adds the user's own terms
    def mentions(self, text: str) -> Counter[str]: ...                  # slug -> number of mentions
    def for_package(self, name: str) -> tuple[str, ...]: ...            # slugs
    def for_npm(self, name: str) -> tuple[str, ...]: ...
    def for_symbol(self, name: str) -> tuple[str, ...]: ...
    def for_model(self, text: str) -> tuple[str, tuple[str, ...]] | None: ...   # (matched beginning, slugs)

def normalize_package(name: str) -> str: ...     # re.sub(r"[-_.]+", "-", name).lower()
def parse_taxonomy(text: str) -> Taxonomy: ...   # {group: {slug: {fields}}}
```
Package names are normalised as in https://packaging.python.org/en/latest/specifications/name-normalization/.

*How phrases match (`mentions`):*
1. Tokens are `re.findall(r"[^\W_]+", NFKC text)`, so `fine-tuning` and `fine tuning` are the same.
2. The normal form of a token is `casefold()`, minus a final `s` when it is longer than 3 letters and doesn't end in `ss`. Both sides use it.
3. A name or alias that is **one token with at least two capital letters** (`RAG`, `LoRA`, `MoE`) matches only in exactly that case, with or without a final `s`. Otherwise "a rag" or "react" would match.
4. Every other phrase matches as a run of normal forms. Index phrases by their first token, so each text token costs one lookup.
5. Overlaps all count: "cross-encoder reranking" gives two mentions of `reranking`.

*`for_model`:* lower-case the text, turn `_` into `-`, and take the part after the last `/`. A beginning matches if the next character is missing or not a letter; after a beginning that ends in a digit, it must not be a digit either (`o1` is not `o10`). The longest beginning wins, so `BAAI/bge-reranker-v2-m3` is reranking, not embeddings.

*`with_phrases`:* a phrase that is already a slug is skipped. A new one becomes `Technique(slug=phrase, name=phrase, group="yours")`.

**`taxonomy/idf.py`**
```python
MIN_PAPERS = 500
class PaperCounts(NamedTuple): total: int; by_slug: Counter[str]      # papers that mention it, not mentions
def count_papers(taxonomy: Taxonomy, texts: Iterable[str]) -> PaperCounts: ...
def idf(taxonomy: Taxonomy, counts: PaperCounts) -> dict[str, float]: ...
```
`idf = log((n + 1) / (df + 1)) / log(n + 1)`: 1 for a term in no paper, 0 for a term in every paper. With fewer than `MIN_PAPERS`, every value is 1.0.

**`store.py`:** `recent_texts(self, since: datetime, limit: int = 20_000) -> list[PaperText]`, newest published first. Callers pass `f"{paper.title}\n{paper.abstract}"` to `mentions` and `count_papers`.

**Tests:** all four YAML errors, a `!!python/object` tag gives plain data, `2410.12340` and `no` stay text; each match rule above; `mentions` gives the same result for hyphens, spaces and upper case (property, non-acronym phrases); acronym case; `bge-reranker` beats `bge`, `bertopic` is not `bert`; `idf` stays within 0 and 1 and falls as `df` grows (property); 499 papers give 1.0.

### 2.1b The technique list
Create `src/delta_radar/taxonomy/techniques.yaml` (copy the appendix exactly) and `tests/test_techniques.py`. Add to `loader.py`:
```python
@cache
def load_taxonomy() -> Taxonomy: ...   # importlib.resources.files("delta_radar.taxonomy") / "techniques.yaml"
```
`uv_build` puts every file under the module in the wheel (https://docs.astral.sh/uv/concepts/build-backend/). Prove it: `uv build --wheel`, then list the file inside.

**Tests:** 240 to 280 techniques; valid slugs; package names already normalised; model beginnings in lower case; no phrase belongs to two techniques after normalising. If that last test fails on the appendix, keep the first and drop the later one, and list them in the report.

Package names in the appendix were not checked one by one on PyPI. delta-radar never installs them, so a wrong name only means no match.

**Proof on Shrey's real cache** (local, no network): print for the last 30 days the 20 most common techniques, the ones in 0 papers, and the time taken. Stop and report if a technique is in more than 15% of papers, or if 16,000 papers take more than 10 s.

### 2.5a Redaction
Create `src/delta_radar/redact.py`, `tests/test_redact.py`. Change `sources/arxiv.py`, `tests/test_arxiv.py`.
```python
# redact.py
PUBLIC_NAMES: frozenset[str]           # well-known names that look like code
def redact(text: str, *, private: Collection[str] = ()) -> str: ...

# sources/arxiv.py
def seed_id(text: str) -> str | None: ...   # split_id, but only IDs that can exist; no version
```
`split_id` accepts any `folder/1234567`, which is fine for arXiv's own answers but not for user text. `seed_id` also requires the month to be 01 to 12 (`YYMM.number`, `archive/YYMMnnn`, https://info.arxiv.org/help/arxiv_identifier.html) and, for old IDs, that the part before `/` (without `.XX`) is one of arXiv's archives (https://arxiv.org/archive): `astro-ph cond-mat cs gr-qc hep-ex hep-lat hep-ph hep-th math math-ph nlin nucl-ex nucl-th physics q-bio quant-ph acc-phys adap-org alg-geom ao-sci atom-ph bayes-an chao-dyn chem-ph cmp-lg comp-gas dg-ga funct-an mtrl-th patt-sol plasm-ph q-alg solv-int supr-con`.

Used for notes now, for `dradar ask` in 6.3, and in 6.1 to check host-written search queries (the query must come back unchanged). It only deletes, and it prefers deleting too much.

`PUBLIC_NAMES`: `arXiv bioRxiv medRxiv ChatGPT DeepMind DeepSeek GitHub GitLab HuggingFace JavaScript TypeScript NumPy OpenAI PhD PyPI PyTorch SciPy TensorFlow YouTube LangChain LlamaIndex MATLAB NeurIPS OpenReview BERTopic RoBERTa DeBERTa ImageNet LLaMA InternLM ChatGLM MiniMax QwQ AlphaGo AlphaZero MLflow`.
`Taxonomy.public_terms` holds every symbol, package and npm name, plus each word of every name and alias, both whole and split at hyphens.

**One pass**
1. NFKC; tabs become spaces; drop `Cc`, `Cf` and `Cs` characters except line breaks.
2. Delete private names (4 characters or longer, not a public term), ignoring case, only as whole words.
3. Delete fenced blocks (```` ``` ```` or `~~~`; without an end, to the end of the text) and `-----BEGIN …-----` blocks. For inline code, keep the content only if it is a public term.
4. Delete lines that are code: indented by 4 or more spaces and not a list item (`-`, `*`, `+`, `•`, `1.`); or matching one of
   `^\s*(async\s+)?def\s+\w+\s*\(` · `^\s*class\s+\w+\s*[(:]` · `^\s*from\s+[\w.]+\s+import\b` · `^\s*import\s+[\w.]+(\s+as\s+\w+)?\s*$` · `^\s*(const|let|var)\s+\w+\s*=` · `^\s*(>>>|\$ |#include\b)` · `[;{}]\s*$` · `^\s*[\w.\[\]]+\s*=\s*\S` · `^\s*(File "|Traceback )`
5. Split each line at spaces. For every token, strip leading `([{<"'` and trailing `)]}>"'.,;:!?`, then use the first rule that fits. "Keep" keeps the token as written, with its punctuation; "delete" removes both; rule b replaces the inner part and keeps the punctuation.

| # | The token | Result |
|---|---|---|
| a | is a public term or public name (exact case) | keep |
| b | is an arXiv ID or link (`seed_id`) | `arXiv:<base ID>` |
| c | holds `://` or `@`, or starts with `www.` or `--` | delete |
| d | holds `/` or `\`, and isn't one of `and/or w/o i/o n/a input/output read/write cpu/gpu train/test` | delete |
| e | holds `_`, or any of `( ) [ ] { } = $`, `::`, `->` | delete |
| f | starts with `sk- gsk_ AIza ghp_ gho_ github_pat_ hf_ glpat- AKIA eyJ`, or matches `^xox[a-z]-` | delete |
| g | has a run of 20 or more `[A-Za-z0-9+]` with a letter and a digit; or is 12 or more `[0-9a-f-]` with a digit and a letter; or is an IPv4 address | delete |
| h | starts with `.` and a letter; or has a `.` followed by a letter with some part longer than 2 characters (`train.py`, `np.linalg`; not `e.g.`, not `v1.5`) | delete |
| i | has a hyphen part with a lower-case letter followed by a capital, or two capitals followed by two lower-case letters, and that part is neither a public term nor `^[a-z]{1,2}[A-Z]{2,5}s?$` (`mRNA`, `kNN`) | delete |
| j | anything else | keep |

6. Join tokens with one space and keep line breaks, at most one blank line in a row.

Repeat the pass until nothing changes. Each pass only deletes, apart from rule b, which settles at once, so this always ends.

**Changes made while building (all but the second delete more):**
- Private names come out after the code-line check, and a token the shape rules delete goes whole.
- Rule f matches a key beginning after any non-alphanumeric character. Rule g looks for a 12+ hex run inside a token, in either case. A token with a stray backtick is deleted.
- Tabs become 4 spaces. Text that still changes after 10 passes becomes empty.

**Added after review:**
- A backtick is left where inline code, a fence or a key block was deleted, and beside a kept term that touches a word, so nothing is glued together. Key blocks and fences are marked first and become backticks after inline code is paired.
- A private name is split at separators and camel-case humps and matched with any or no separators; the public-term check ignores them too.
- A fence still open at the end, after one that began inside a sentence, deletes from that first one. Backticks pair only within a paragraph; a paragraph with an unpaired run loses everything from its first run to its last.
- After `password passwd pass pwd secret token api key` (also `api_key`, `api-key`) followed by `:` or `=`, or `bearer` followed by those or a space, the rest of the line goes.
- Code lines also cover `import a, b`, a trailing comment, `for x in y:`, any of these after quote or list marks, and org `#+begin_src` blocks.

**Known limits, written in the module docstring:** a code name that is one plain lower-case word, or words joined by hyphens, looks like English and stays. Callers pass the profile name and folder name as `private` for that reason. A private name that is itself a technique word (a folder called `reranking`) also stays, because it identifies nothing.

**Tests:** properties: redacting twice equals once; generated snake_case, camelCase, PascalCase, CONSTANT_CASE and dotted names never survive inside a sentence; the same for POSIX, `~`, relative and Windows paths, emails, URLs and fake keys in each shape of rule f; **every name and alias in the taxonomy comes back unchanged**; plain lower-case words come back unchanged (lines starting with `import` or `from` excepted, since they look like code). Examples for each rule, `src/1234567` (deleted) and `hep-th/9901001` (kept as an ID), `scRNA-seq`, `GPT-4o`, `Llama-3.1-8B`, `bge-small-en-v1.5`, `U.S.`, a pasted traceback, an unclosed fence, and a private name in another case.

### 2.2a Repo scan: file walk, Python, notebooks
Create `src/delta_radar/profile/__init__.py`, `src/delta_radar/profile/repo_scan.py`, `tests/test_repo_scan.py`.
```python
AI_APP_DIRS = frozenset({".claude", ".codex", ".gemini", ".agents", ".cursor"})
Kind = Literal["import", "symbol", "model", "declared", "readme"]

class ScanError(Exception): ...
class Hit(BaseModel): slug: str; kind: Kind; term: str; files: int     # frozen, extra="forbid"
class RepoScan(BaseModel): files: int; complete: bool; hits: tuple[Hit, ...]

def project_files(root: Path) -> tuple[list[Path], bool]: ...
def scan_repo(root: Path, taxonomy: Taxonomy) -> RepoScan: ...
```
**The rule that protects the user's code:** `Hit.term` is always a string from the taxonomy (the package, symbol or model beginning that matched) or the word `README`. Names found in the project are compared in memory and never stored, logged or put in an error.

**`project_files`**
- `os.walk(root, followlinks=False)`, removing folders from `dirnames` **before** they are visited, so a skipped folder is never opened.
- Skip every folder whose name starts with `.` (this covers `AI_APP_DIRS`, `.git`, `.venv`), any folder holding `pyvenv.cfg`, and `node_modules __pycache__ site-packages venv env build dist target vendor third_party external wandb mlruns tests test` (ignoring case). Folders whose name looks private (next line) are skipped too.
- Skip symbolic links, files starting with `.`, `test_*.py`, `*.d.ts`, `*.min.js`, `*.lock`, `package-lock.json`, `pnpm-lock.yaml`, `mcp.json`, `claude_desktop_config.json`, and any file or folder name matching `secret|credential|passw|private|api[_.-]?key|(api|hf|access|auth|refresh|bearer)[_.-]?tokens?(?![a-z])|^tokens?(\.|$)|id_(rsa|dsa|ecdsa|ed25519)|service[_.-]?account` (ignoring case; tokenizer and token-classification code is read).
- Count at most 100,000 directory entries: a folder that doesn't fit in what is left is skipped, and the walk goes on with the others. Sort by depth, then path, and keep the first 3,000 files of the types read here and in 2.2b. `complete` is false if either limit was hit.
- `scan_repo` and `project_files` refuse the home folder and any folder above it: `ScanError("Run this inside a project folder, not your home folder.")`.
- Both refuse an `AI_APP_DIRS` folder in home and anything inside it, and any root named like one (ignoring case): `ScanError("This is an AI app's folder. Run this inside a project folder.")`. A project's own `.claude/worktrees/...` is scanned.
- A root that can't be listed: `ScanError("This folder can't be read.")`.

**Reading:** open as bytes and read at most the limit plus one byte. Too large or unreadable → skip the file. Limits: code 1 MB, notebook 5 MB.

**Python** (`ast.parse(bytes)`, warnings silenced, https://docs.python.org/3/library/ast.html), collected per file with `ast.walk`:

| Found | Compared with |
|---|---|
| first part of `import a.b` and `from a.b import c` (not relative imports) | `for_package` → `import` |
| other parts of the dotted name, imported names, `Name`, `Attribute`, keyword argument, class and function names | `for_symbol` → `symbol` |
| text constants matching `^[A-Za-z0-9][\w./:-]{1,99}$` that hold a digit, `-` or `/` | `for_model` → `model` |

- An import whose name is also a `.py` file or folder in the project counts only if a dependency file declares it (2.2b passes the set; until then, none is declared). This stops a local `evaluate.py` from looking like a package.
- `SyntaxError`, `ValueError`, `RecursionError` or `MemoryError` → fall back to a line pattern for imports and `[A-Za-z_]\w*` for symbols.
- **Notebooks** (`.ipynb`, https://nbformat.readthedocs.io/en/latest/format_description.html): `json.loads`; join `source` of each `code` cell (text or list); drop lines starting with `%` or `!`; then as Python, one parse per cell, skipping a cell over the 1 MB code limit. Unexpected shapes are skipped.
- `files` in a `Hit` counts files, not occurrences.

**Tests:** each table row; the fallback; a notebook with both `source` forms; a local `evaluate.py`; both limits; links to a folder and a file outside the root are not followed; hostile files (null bytes, deep nesting, invalid UTF-8) never raise (property over random bytes); **property: for random identifiers in the source, every string in `RepoScan` is a taxonomy string or `README`**; a spy on `os.scandir` and `open` shows that nothing inside `AI_APP_DIRS`, `.git` or `.env` is touched.

### 2.2b Repo scan: dependency files, configs, JS/TS, README
Change `profile/repo_scan.py`; create `tests/test_repo_scan_files.py`. Nothing here is run or installed.

| File | How it is read | Hits |
|---|---|---|
| `requirements*.txt`, `requirements/*.txt` | each line: `^\s*([A-Za-z0-9][\w.-]*)`, skipping lines that start with `-` or `#` | `declared` |
| `pyproject.toml`, `Pipfile` | `tomllib`: `project.dependencies`, `project.optional-dependencies`, `dependency-groups`, `tool.poetry.dependencies`, `tool.poetry.group.*.dependencies`, `packages`; names only | `declared` |
| `environment.yml`, `environment.yaml` | lines matching `^\s*-\s*(?:[\w.-]+::)?([A-Za-z0-9][\w.-]*)`; not parsed as YAML | `declared` |
| `package.json` | keys of `dependencies`, `devDependencies`, `peerDependencies`, `optionalDependencies` | `declared` via `for_npm` |
| `.js .jsx .ts .tsx .mjs .cjs` | patterns for `from "x"`, `import "x"`, `import("x")`, `require("x")`; package = first part, or two for `@scope/name`; relative paths ignored; `[A-Za-z_]\w*` for symbols | `import`, `symbol` |
| other `.yaml .yml .toml .json .cfg .ini` up to 64 KB | words `[A-Za-z_]\w*` as symbols; `[\w./:-]+` as model names under the same rule as Python text constants | `symbol`, `model` |
| `README`, `README.md`, `README.rst`, `README.txt` in the root | first 20,000 characters without fenced code and HTML tags → `taxonomy.mentions` | `readme`, term `README` |

A broken file is skipped. Config files are read as plain words because real ones use anchors, custom tags and templates that a parser would refuse.

**Tests:** one per row, with a broken version of each; `sentence_transformers` in code and `sentence-transformers[train]>=3` in requirements give one technique; an npm name never matches a PyPI name; a declared package makes the local-file rule of 2.2a count the import; a large JSON data file is skipped.

### 2.3a Profile file and notes
Create `src/delta_radar/profile/model.py`, `src/delta_radar/profile/notes.py`, `tests/test_profile_model.py`, `tests/test_notes.py`. Change ARCHITECTURE §1 and §4.
```python
# model.py
class ProfileError(Exception): ...
class Profile(BaseModel):                            # extra="forbid", frozen, hide_input_in_errors
    name: str                                        # cleaned, 1 to 60 characters; never leaves the machine
    notes: str = ""                                  # up to 2,000 characters
    notes_files: tuple[str, ...] = ()                # up to 5: .md .txt .rst .org
    seeds: tuple[str, ...] = ()                      # up to 200 arXiv IDs or links, stored as base IDs
    bibtex: str | None = None                        # one .bib file
    trusted_authors: tuple[str, ...] = ()            # up to 50, each up to 80 characters
    trusted_venues: tuple[str, ...] = ()
    techniques: dict[str, float] = {}                # up to 100; a slug or your own words; 0 to 1, 0 hides it

def profile_path(root: Path) -> Path: ...            # root / ".delta/profile.yaml"
def scan_path(root: Path) -> Path: ...               # root / ".delta/scan.json"
def load_profile(root: Path) -> Profile: ...
def create_profile(root: Path, profile: Profile) -> None: ...    # ProfileError if one exists
def save_scan(root: Path, scan: RepoScan, *, at: datetime) -> None: ...
def load_scan(root: Path) -> tuple[RepoScan, datetime] | None: ...   # None if missing or unreadable
def find_root(start: Path) -> Path | None: ...       # start or the nearest parent with a profile, never home or above
def project_file(root: Path, name: str, suffixes: Collection[str], max_bytes: int) -> Path: ...

class Registered(NamedTuple): ref: str; folder: Path
def registered() -> list[Registered]: ...
def register(folder: Path) -> str: ...               # "p1", "p2"…; the same folder keeps its ref

# notes.py
class Notes(NamedTuple): raw: str; clean: str; warnings: tuple[str, ...]
def read_notes(root: Path, profile: Profile) -> Notes: ...
```
**Loading.** `load_yaml`, drop keys with an empty value (so `seeds:` alone means "none"), then validate. Every text field goes through `clean_text`, except `notes`: redaction finds code line by line, so `notes` keeps line breaks and leading indentation (tabs become spaces; control, format and surrogate characters, trailing space and blank lines at the ends are dropped). Weights use `allow_inf_nan=False`. An error shows at most 5 problems, then `and N more`. Errors read `.delta/profile.yaml: seeds: not an arXiv ID (item 3)` and never quote the value. A technique key that is not a slug must match `^[^\W_]+(?:[ -][^\W_]+)*$`, be 3 to 60 characters, and come back unchanged from `redact(key, private=(name, root.name))`; otherwise `techniques: use a name from the list or plain words`. The folder check needs `root`, so it runs in `load_profile` and `create_profile`, not in the model.

**Scan and folders.** `load_scan` also returns None unless every count is 0 or more and every hit's slug and term are in the taxonomy (the term `README` for kind `readme`), because a cloned repo can bring its own `scan.json`. `find_root` never looks in an AI app's folder, by the same rule as `project_files`.

**Seed IDs** go through `seed_id` (2.5a). An impossible one is refused here, because one bad ID can make arXiv refuse the whole request.

**Writing.** `create_profile` fills a fixed template. No YAML writer is needed: a JSON string is a valid YAML string. Use `json.dumps(value, ensure_ascii=False)`, then turn every character that isn't `isprintable()` into `\uXXXX` or `\UXXXXXXXX`:
```yaml
# Your delta-radar profile. Edit it freely: delta-radar never changes this file.
# The name stays on this machine. Notes, technique names, seed titles and trusted names
# can be sent to the model you chose. Your code never is.
name: "my-rag-app"
notes: "speeding up reranking"
notes_files: []          # .md, .txt, .rst or .org files in this project
seeds: ["2106.09685"]    # arXiv IDs of papers you value
bibtex:                  # a .bib file in this project
trusted_authors: []
trusted_venues: []
techniques: {}           # your weights win: {reranking: 0.9, "my own term": 0.7, tokenization: 0}
```
**Files.** `.delta/` is made with a `.gitignore` holding `*`, so a profile isn't committed by accident. A `.delta` or `profile.yaml` that is a symbolic link is refused. All files are written to a temporary file in the same folder and moved into place with `os.replace`, mode 0600 (`write_private(path, text)` in `config.py`, which 2.4a also uses). It replaces a link instead of writing through it: a cloned repo could bring `.delta/scan.json` as a link to one of your files.

**`project_file`** protects against a cloned repo whose profile points at your private files. The name must be relative; the resolved path (links followed) must be inside the resolved root; no part of either may start with `.`; the ending must be allowed; it must be a normal file within the size limit (notes 200 KB, `.bib` 2 MB). Otherwise `ProfileError`.

**Registry:** `~/.config/delta/profiles.json`: `{"next": 3, "profiles": [{"ref": "p1", "folder": "/…"}]}`. A ref is never reused. The database columns called `profile` will hold the ref, never the name (D8).

**Notes:** `raw` = `notes` plus the files, used only for matching on this machine. `clean` = each text (`notes`, then each file) put through `redact(text, private=(profile.name, root.name))` on its own, the non-empty results joined with a blank line, then cut at a word to 4,000 characters; redacting them together would let a fence left open in one be closed by a fence in the next. A missing or refused notes file is a warning, not an error.

**Tests:** property: load(create(p)) equals p, for any valid profile; each limit; duplicate keys; unquoted `2410.12340`; blank fields; error texts never hold the value (reuse the canary approach of `test_config.py`); every `project_file` refusal, including a link to `~/.ssh/id_rsa`, `../x.md` and `.env`; an existing profile is never overwritten; a linked `scan.json` leaves its target untouched; a technique called like the folder is refused; refs survive removal of a middle entry; a damaged registry → `ProfileError`, file untouched; `clean` holds neither the profile name nor the folder name.

### 2.3b Seed papers
Create `src/delta_radar/profile/seeds.py`, `tests/test_seeds.py`. Change `sources/arxiv.py`, `store.py`, `ingest.py`, `tests/fake_net.py`, their tests, `tests/test_no_leak.py` (allow the parameter `id_list`). Run `uv add "bibtexparser>=2.1,<3"`.
```python
# seeds.py
class SeedList(NamedTuple): ids: tuple[str, ...]; titles: tuple[str, ...]; warnings: tuple[str, ...]
class BibPapers(NamedTuple): ids: tuple[str, ...]; titles: tuple[str, ...]; failed: int | None
def read_bibtex(text: str) -> BibPapers: ...     # titles only of entries without an ID; failed is None if nothing could be read
def read_seeds(root: Path, profile: Profile) -> SeedList: ...     # profile seeds first, then the .bib; 200 in all

# arxiv.py, on ArxivSource only; the plugin protocol doesn't change
def by_ids(self, ids: Sequence[str]) -> Iterator[Paper]: ...

# store.py
def papers_by_id(self, ids: Sequence[str]) -> dict[str, PaperText]: ...

# ingest.py
class SeedReport(NamedTuple): found: int; missing: tuple[str, ...]
def fetch_seeds(store: Store, ids: Sequence[str], *, now: datetime) -> SeedReport: ...
def refresh(..., seeds: Sequence[str] = ()) -> FetchReport: ...
```
**`by_ids`:** up to 100 IDs per request: `id_list=a,b,c`, `start=0`, `max_results=<count>` (https://info.arxiv.org/help/api/user-manual.html), through `_request`, so the limiter and retries apply. An ID that isn't a plain base ID → `ValueError`. Yield only papers that were asked for.

**`read_bibtex`** (https://bibtexparser.readthedocs.io/en/main/customize.html): `parse_string(text, parse_stack=[ResolveStringReferencesMiddleware(), RemoveEnclosingMiddleware()])`; the docs advise fixing the stack, because the default may change. Make field names lower-case yourself; the parser keeps them as written. Silence the `bibtexparser` logger. Any exception → `failed=None`, which `read_seeds` reports as the warning `The .bib file could not be read.`
- ID: `eprint` through `seed_id`; else the first match in `url`, `doi`, `journal`, `note`, `howpublished`, `volume` of `arxiv(?:\.org/(?:abs|pdf)/|[.:]\s*)(<ID>)`, ignoring case, through `seed_id`.
- Title: delete `\\["'^~=.`]` and `\\[A-Za-z]+\s*`, then `{`, `}` and `$`, then `clean_text`; 1 to 300 characters. No LaTeX decoding.
- `failed_blocks` are skipped and counted: `3 entries in the .bib file could not be read.`

**`fetch_seeds`:** asks only for IDs the store doesn't have; none missing → no request. Saves with `save_papers`. In `refresh` it runs before the vectors are made, so seeds get theirs. There, a `SourceError` becomes the warning `The seed papers could not be looked up. They are tried again with the next fetch.`, and missing ones become `arXiv has no paper 2106.99999. Check the seeds in .delta/profile.yaml.` (the first five).

**Tests:** `ids.xml` and `missing.xml`; 101 IDs make two requests; a paper that wasn't asked for is dropped; second `fetch_seeds` sends nothing; BibTeX with upper-case field names, nested braces, `@string`, an arXiv DOI (`10.48550/arXiv.2106.09685`), `arXiv preprint arXiv:2106.09685v2`, a broken entry between two good ones, a duplicate key; `read_bibtex` never raises (property over random text); more than 200 seeds gives a warning.

### 2.3c Weights, and what may leave the machine
Create `src/delta_radar/profile/build.py`, `tests/test_profile_build.py`.
```python
class ProfileTechnique(BaseModel): slug: str; name: str; weight: float; yours: bool; why: tuple[str, ...]
class Seed(BaseModel): id: str | None; title: str | None
class ProfileView(BaseModel):                       # for this machine only
    name: str; scanned_files: int | None; scanned_at: datetime | None
    techniques: tuple[ProfileTechnique, ...]; notes: str; seeds: tuple[Seed, ...]
    trusted_authors: tuple[str, ...]; trusted_venues: tuple[str, ...]; warnings: tuple[str, ...]

class TechniqueTerm(BaseModel): name: str; weight: float
class ProfileFacts(BaseModel):
    """Everything about a profile that may leave the machine (ARCHITECTURE §3). MCP results also leave out the trusted names."""
    techniques: tuple[TechniqueTerm, ...]; notes: str; seed_titles: tuple[str, ...]
    trusted_authors: tuple[str, ...]; trusted_venues: tuple[str, ...]

def rescan(root: Path, taxonomy: Taxonomy, *, now: datetime) -> RepoScan: ...     # scan_repo + save_scan
def load_view(root: Path, taxonomy: Taxonomy, store: Store) -> tuple[ProfileView, Taxonomy]: ...   # taxonomy with the user's own terms
def facts(view: ProfileView) -> ProfileFacts: ...   # at most 20 seed titles
```
`scan.json` holds only the repo hits. Notes and seeds are matched each time the profile is loaded, so an edit counts at once.

**Weight of a technique.** Each kind of evidence gives `strength × reach`; several kinds combine as `1 − Π(1 − value)`, rounded to 2 decimals.

| Kind | Strength | Reach |
|---|---|---|
| `notes` | 0.7 | 1 |
| `symbol` | 0.6 | 0.5 + 0.1 × min(files, 5) |
| `seeds` (title and abstract of seed papers) | 0.6 | 0.5 + 0.1 × min(papers, 5) |
| `import`, `model` | 0.5 | 0.5 + 0.1 × min(files, 5) |
| `declared`, `readme` | 0.35 | 1 |

Several terms of one kind: use the one with the most files. Keep the 25 highest with a weight of at least 0.30 (ties: by slug). Then the user's `techniques` replace weights or add terms; 0 removes one; these don't count toward the 25. A `scan.json` with a hit the taxonomy no longer has counts as none until the next rescan (2.3a). `why` holds up to 4 taxonomy terms, strongest kind first, or `notes`, `seed papers`, `README`, `your weight`.

**Tests:** worked examples (one import in one file → 0.30; `CrossEncoder` in 2 files + README + a model name in 1 file → 0.74, checked by hand in the test); more evidence never lowers a weight (property); overrides win, 0 hides; a notes-only and a seeds-only profile; no `scan.json`; **`facts(...).model_dump_json()` holds no profile name, folder name, path or canary**, and its fields are exactly the five above, so a new field needs a deliberate test change.

**Added after review:**
- A `.bib` title with no arXiv ID is left out of `ProfileView.seeds` (so it can't reach `facts`) if it holds the profile or folder name (`redact.holds_private`) or looks like a path or file name: a word starting `/` or `~`, holding a backslash or `://`, with two or more slashes, or ending in a known file extension. The warning gives the count only. The title still counts for local matching. Titles are not put through `redact`, and seeds with an ID keep their title.
- A `techniques` key that is the slug or display name (not an alias) of a listed technique, whatever its case or hyphens, becomes the slug (`Taxonomy.slug_for`). Two keys that end up the same are refused: `a name appears twice`.

### 2.4a Mode detection and writing `config.toml`
Create `src/delta_radar/agent/__init__.py`, `src/delta_radar/agent/modes.py`, `tests/test_modes.py`, `tests/test_config_write.py`. Change `config.py`, `llm.py`, their tests.
```python
# agent/modes.py
KEY_VARS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY", "groq": "GROQ_API_KEY"}
AI_APPS = {"claude": "Claude Code", "codex": "Codex"}
SUGGESTED_MODELS = {"openai": "gpt-6-luna", "gemini": "gemini-3.5-flash-lite", "groq": "openai/gpt-oss-20b"}
class Found(BaseModel): keys: tuple[str, ...]; ollama: tuple[str, ...] | None; apps: tuple[str, ...]
def detect() -> Found: ...                           # names of set variables, Ollama models, app names
def suggested_mode(found: Found) -> Mode: ...

# config.py
class LLMChoice(NamedTuple): provider: Provider; model: str | None = None; base_url: str | None = None
def write_private(path: Path, text: str) -> None: ...
def save_choice(mode: Mode, llm: LLMChoice | None = None, path: Path | None = None) -> None: ...
```
- `detect`: `bool(os.environ.get(name, "").strip())` for the four names; `shutil.which(command)` for the two apps (https://docs.python.org/3/library/shutil.html); `llm.ollama_models()`. It never lists the environment, opens an app's folder or runs anything. No value is stored or returned. `Found.ollama` leaves out models whose name contains `embed`, `bge` or `minilm`; they can't chat.
- Ollama cloud models (`remote_host` set, or a `:cloud` / `-cloud` tag) run on ollama.com, so `ollama_models()` leaves them out (https://docs.ollama.com/api/tags). 2.4b must also not say `Everything stays on this machine.` for a cloud model the user types.
- `suggested_mode`: an app found → agent; else Ollama with at least one model → key; else basic.
- Suggested models, checked on the providers' pages: https://developers.openai.com/api/docs/models/gpt-6-luna, https://aistudio.google.com/docs/pricing (free tier), https://console.groq.com/docs/models. Re-check them when building; if one is gone, stop and report. Anthropic uses the defaults already in `config.py`. OpenAI is written as `openai_compatible` with `base_url = "https://api.openai.com/v1"`.

**`save_choice`** must not lose the user's comments, so it edits text and checks the result:
1. No file → write a short file: a comment line, `mode`, and `[llm]` with `provider`, `base_url` and `models = {default = "…"}` where given. Values are written with `json.dumps(..., ensure_ascii=False)`.
2. A file exists → load it with `load_config` first (a broken file → its `ConfigError`). Nothing to change → don't write. In the part above the first line starting with `[`, replace only the quoted value of the first `^mode\s*=\s*("[^"]*"|'[^']*')`, or put a `mode` line at the top. If `llm` is given and there is no `llm` table, add `[llm]` at the end. If there already is one, leave it alone and ignore `llm`.
3. Parse the new text with `tomllib`. If it isn't the old content plus exactly these changes, or doesn't validate, write nothing: `ConfigError("<path> could not be changed safely. Set mode = \"<mode>\" in it by hand.")`
4. Write to `path.resolve()`, so a `config.toml` that is a link into a dotfiles folder stays a link.

**Leftovers from 0.4c:**
- `api_key_env` ending in `ADMIN_KEY` is refused: `names an admin key; delta-radar only uses normal API keys`.
- Ollama, unknown model: `Ollama has no model called <model>. Run: ollama pull <model>`.
- Ollama on another machine that doesn't answer: `The Ollama server in config.toml did not answer.` The existing "isn't running on this machine" text stays for loopback addresses.

**Tests:** each variable alone, empty and blank; no value in `Found` (canary); a fake `claude` on PATH is found and not run; `suggested_mode` for all eight combinations, and never key because of a key variable; `save_choice` keeps every comment (also one after `mode`) and every other setting (property over a set of valid files); a linked `config.toml` stays a link; `mode =` inside a multi-line string → refused, file unchanged; a new file has mode 0600.

### 2.4b `dradar init`
Create `src/delta_radar/init.py` (the questions and the order of work), `tests/test_init.py`. Change `cli.py` (a thin command), ARCHITECTURE §1.

`dradar init [--mode key|agent|basic] [--provider anthropic|openai|gemini|groq|ollama] [--model NAME] [--name NAME] [--notes TEXT] [--seed ID]… [--yes]`

`--yes` asks nothing: given options, defaults for the rest. An option skips its question. Without a terminal and without `--yes`: `Run dradar init in a terminal, or add --yes to use the defaults.`, exit 1. `init.py` checks this in `_interactive()`: stdin and stdout are both terminals. Questions use `typer.prompt(..., default="", show_default=False)` and `typer.confirm`. All questions come first and nothing is written before the last answer, so Ctrl-C leaves no trace.

```
dradar · init · my-rag-app

What are you working on? One sentence helps most. (Enter to skip)
> speeding up reranking
Papers you already value: arXiv IDs or links, with spaces between. (Enter to skip)
> 2106.09685
Use the papers in refs.bib too? [Y/n]:

How do you want to run it?
  1  key    your own model. Found: GROQ_API_KEY, Ollama (3 models)
  2  agent  inside your AI app, no key. Found: Claude Code
  3  basic  no model, matched on this machine
Choose 1, 2 or 3 [2]:
```
- Name: the folder name, or `project` if nothing is left after cleaning. The `.bib` question appears only if the project has one (from `project_files`, extended to list `.bib`); with several, offer the largest.
- A bad seed: `That is not an arXiv ID: <text>. Try again.` With `--seed` or `--yes`: exit 1.
- Default mode: the one in an existing `config.toml`, else `suggested_mode`.
- **Key mode.** If `config.toml` already has `[llm]`: `Using the model settings in config.toml (groq).` Otherwise ask `Which provider?` in the order Anthropic, OpenAI, Gemini, Groq, Ollama, with `set` or `not set` next to each variable name (Ollama: `running, 3 models` or `not running`). Default: Ollama if it runs and has a model, so that pressing Enter never picks a paid key; else the first one whose variable is set; else no default. Then, except for Anthropic, `Model [<suggested>]:` (Ollama: its first model; not running → no default). Last line: `For another OpenAI-compatible server, edit config.toml.`
- `--yes` in key mode without `--provider` and without `[llm]`: Ollama with its first model if there is one, else `Add --provider to choose who runs the model.`, exit 1.
- `--provider` or `--model` while `config.toml` already has `[llm]` → `config.toml already has model settings. Change them there.`, exit 1. With a mode other than key → `--provider and --model only work with --mode key.`, exit 1.

**The project already has a profile**

| Case | What happens |
|---|---|
| registered here | No notes or seed questions. `Keeping your profile. Edit .delta/profile.yaml to change it.` With `--name`, `--notes` or `--seed`: `This project already has a profile. Edit .delta/profile.yaml instead.`, exit 1 |
| not registered (it came with a cloned repo) | Show notes, notes files, `.bib`, seed count, trusted names and techniques (names and weights), then `This profile came with the folder. Use it? [y/N]`. No, or `--yes` → `Delete .delta/profile.yaml to start your own.`, exit 1 |

**Then:** `save_choice` → `register` → `create_profile` → `fetch_seeds` → `rescan` → `load_view` → result:
```
Read 212 files. Found 14 techniques: Reranking, Dense retrieval, LoRA, Chunking, …
Saved .delta/profile.yaml. It is yours to edit. See everything with: dradar profile

Sends technique names, your notes, seed paper titles, trusted names and paper text to Groq. Never your code.
Set GROQ_API_KEY in your shell before the first run. delta-radar reads it when it runs and never stores it.

Next: dradar fetch
```
- First 8 names, by weight. Nothing found: `Found no techniques it knows. Add a sentence to notes, or a few seed papers, in .delta/profile.yaml.`
- The "Set …" line appears only if the variable isn't set. Gemini adds: `On the free tier Google may use this to improve its products, and people may read it. Keep confidential details out of your notes.` Ollama on this machine: `Everything stays on this machine.`
- Agent mode, instead of the "Sends" line (`AGENT_NOT_READY`, replaced in 6.1 by the setup lines from `agent/apps.py`): `Agent mode needs the delta-radar MCP server, which this version does not have yet. Until then, papers are matched on this machine.`
- Basic mode: `Nothing is sent to a model.`
- Seeds can't be looked up: a warning on stderr; exit 0. `ConfigError`, `ProfileError`, `ScanError`, `StoreError` → message, exit 1.
- `Next: dradar fetch` is one constant; 3.3 changes it to `dradar radar`.

**Tests** (patch `_interactive`; feed answers through `CliRunner.invoke(input=…)`): every path above, with the exact texts; pressing Enter at every question works, with no app, with Claude Code, and with Ollama, and never picks a paid provider even when all four key variables are set; Ctrl-C at each question leaves no file; running it twice changes neither the profile nor the config; the home folder is refused.

### 2.4c `dradar profile`, and seeds in `dradar fetch`
Create `tests/test_profile_cli.py`. Change `cli.py`, `tests/test_fetch.py`, PRD §5.1, BUILD_PLAN 2.4.

`dradar profile [--rescan] [--json]`
```
dradar · profile · my-rag-app · p1
212 files read on <date>

  Technique             Weight  Why                                  Papers
  Reranking               0.82  notes, CrossEncoder, bge-reranker        41
  Dense retrieval         0.61  README, faiss-cpu                       120
  state space tokenizer   0.70  your weight                               2

Notes    speeding up reranking
Seeds    LoRA: Low-Rank Adaptation of Large Language Models (2106.09685)
Trusted  Ada Lovelace · NeurIPS

To change this, edit .delta/profile.yaml. Your weights win, and 0 hides a technique.
A model may see the technique names and weights, notes, seed titles and trusted names shown here. Nothing else.
```
- `Papers` = papers from the last 30 days in the local database that mention it (`count_papers`); the column is left out when there are none. Notes are shown cleaned, exactly as a model would get them.
- Profile and paper text is printed through `rich.text.Text`, never as markup. Works at 80 columns and with `NO_COLOR`.
- `--rescan` reads the project again and rewrites only `.delta/scan.json`. `--json` prints the `ProfileView` with `ref` and `papers`.
- No profile: `No profile here. Run dradar init in your project folder.`, exit 1. Not registered: works, without the ref.

**`dradar fetch`:** for every registered profile, `read_seeds` → `refresh(..., seeds=…)`. A folder that is gone or a profile that can't be read is a warning (`Skipped profile p2: its folder is gone.`), never a failed fetch.

**Tests:** the output with and without papers, long names, `[red]` in notes printed as it is; `--rescan` leaves `profile.yaml` byte for byte the same; `--json`; both error states; `fetch` with two profiles asks for each seed once.

### 2.5b No-leak test and audit hook
Create `tests/sample_repo.py`. Change `tests/test_no_leak.py`, `tests/test_no_ai_creds.py`, `tests/fake_net.py`, ARCHITECTURE §1 and §3, BUILD_PLAN 2.5.

**`make_sample_repo(root: Path) -> None`** writes the sample project into a temporary folder: Python, a notebook, TS, `requirements.txt`, `package.json`, configs, README, notes, a `.bib`, `.env`, `.git/config`, `node_modules/`, and `.claude`, `.codex`, `.gemini`, `.agents`, `.cursor`, each with a file. It uses about 8 real techniques. Canaries sit in function, class and variable names, comments, text constants, file and folder names, a private package name, the README, the git remote, `.env`, code and paths inside the notes, the `file` and `abstract` fields of the `.bib` (Zotero writes local paths there), and every AI-app file. It is code instead of the planned `tests/fixtures/sample_repo` folder: a real folder would need exceptions in `.gitignore`, `guard.sh`, ruff, pyright and GitHub's dependency scan (D9).

**`test_no_leak.py`:** in that folder, named `DRADARCANARY-project`: `init --yes` with a seed, `fetch --days 2`, `profile --json`. Then:
- Every request passes the existing checks. `id_list` holds only valid IDs. One more host is allowed: `localhost:11434`, `GET /api/tags` only.
- No canary, profile name, folder name or path from the temporary folder in: any request, `ProfileFacts`, or `scan.json`.
- `ProfileFacts` still holds the expected techniques and the plain words of the notes, so the test can't pass on empty output.

**`test_no_ai_creds.py`:** run `dradar init --yes` in a subprocess with a fake `HOME`, AI-app folders with canary files in both `HOME` and the project, fake `claude` and `codex` programs on PATH that would write a marker file, and `PYTHONPATH` set to this repo's `src` (full path). A driver script adds a `sys.addaudithook` (https://docs.python.org/3/library/audit_events.html) before importing delta-radar and records:
- `open`, `os.listdir`, `os.scandir`, `sqlite3.connect` with a path below the temporary folder that has an `AI_APP_DIRS` part, or a file name in the list at the top of that test file. Only paths below the temporary folder count: this repo itself may be checked out under `.claude/worktrees/`.
- `subprocess.Popen`, `os.system`, `os.exec`, `os.posix_spawn`, `os.spawn`, `os.fork`.
- `socket.connect`: raises `ConnectionRefusedError`, so the test never reaches a real server, and notes the address.

Assert: no AI-app access, no process started, no marker file, and only the Ollama address was tried. A second run, in which the driver itself opens `.claude/x`, must fail, to prove the hook works. The docstring says what it can't see: `stat` calls and files opened by native code. Later tasks that touch AI apps extend this test (BUILD_PLAN names them).

### 2.6 Five real repos (with Shrey)
Shrey names five projects on his Mac, ideally of different kinds, one with notes or seeds only. For each, in a terminal (network for the seeds only):
```sh
TRY=$(mktemp -d)                                               # so his real settings stay untouched
cd <project>
HOME=$TRY <Delta-Radar>/.venv/bin/dradar init --yes --mode basic      # add --notes or --seed where useful
HOME=$TRY <Delta-Radar>/.venv/bin/dradar profile
rm -r .delta                                                   # only if it wasn't there before
```
(Not `uv run`: with another `HOME`, uv would download everything again.)
Shrey marks each technique right, wrong or missing. **Pass:** he says the five lists look right. As a guide: at most 2 wrong among the top 10, and nothing central missing. Also note the scan time; more than 30 s on any repo → stop and report.

Fixes go into `techniques.yaml` only, must make sense for any project, and get at most two rounds; after that, back to the architect. Private project names don't go into the PR, `TASKS.md` or any tracked file. Paste the last no-leak and audit-hook test output as proof.

## 3. Decisions
- **D1. Packages.** `pyyaml` (MIT, no dependencies, approved in Phase 0 D3): used through its plainest loader instead of `safe_load`, because that one damages arXiv IDs. `bibtexparser` 2.1 (MIT, now stable, https://pypi.org/project/bibtexparser/) brings `pylatexenc` (MIT, no dependencies). Alternative: our own small reader or only searching for arXiv IDs. That saves two packages, but BibTeX has nested braces and `@string`, and papers without an arXiv ID would lose their titles. Each new package gets a `supply-chain-risk-auditor` pass first; if it finds a problem, use the ID search. No package for writing TOML or YAML.
- **D2. No `keyring` in Phase 2.** Phase 0 moved the question here. It brings several packages and differs per system, and an environment variable is enough for `init`, `fetch` and `radar` in a terminal. Look at it again in 5.4 or 6.7, where scheduled runs need a key without a shell. Its "service name" test waits with it.
- **D3. Real runs.** One arXiv request for `missing.xml`; seed lookups in 2.6. Tuning the technique list on held-out eval profiles would spoil Gate A, so they stay out.
- **D4. Yours and ours in separate files.** Alternatives: one file that delta-radar rewrites (loses comments, and "edits win" needs guessing what was edited), or edit commands such as `--set`. BUILD_PLAN says "show/edit"; PRD §5.1 says editable by hand. Pick: by hand, one small commented file.
- **D5. Notes go through the same `redact` as questions.** Stricter than ARCHITECTURE §3 requires: a notes file often holds code and paths, and rule 2 has no exception for them. Cost: an unusual product name written like code may vanish from the notes; `dradar profile` shows exactly what is left. Files outside the project are refused because a cloned repo could bring a profile that lists `~/.ssh/id_rsa`.
- **D6. The default mode is never a paid key.** Finding `ANTHROPIC_API_KEY` doesn't mean the user wants to spend it here. An AI app or Ollama is suggested first, otherwise basic.
- **D7. No MCP setup lines yet.** `dradar mcp` and `dradar skill` don't exist until Phase 6, so printing them would give a command that fails. DESIGN.md already says to check the exact lines then.
- **D8. Profiles are known as `p1`, `p2`… in the database, and the list of folders lives in `profiles.json`,** not in `config.toml` as ARCHITECTURE §4 says. The program writes one and the user writes the other. With refs in the database, history and MCP results can't leak a profile name. Phase 3 stores the ref in `shown`, `feedback`, `cards` and `runs`.
- **D9. The sample repo is made by code** (reason in 2.5b).
- **D10. The user's own words are allowed as techniques.** The list covers AI and basic bio-ML; a physicist needs their own terms. A typo becomes such a term, so `dradar profile` marks it `your weight`.
- **D11. Threshold and max picks are not in the profile yet.** They mean nothing before 3.2, which adds them.
- **D12. Notebooks are read too.** BUILD_PLAN doesn't list them, but much research code lives there.
- **D13. The scan stores matches, not names.** Everything `repo_scan` returns is a term from our own list, so there is nothing to leak later.

No new skill, plugin or MCP server is needed.

**Changes to other docs, made in the task that needs them:** ARCHITECTURE §1 (`yamlfile.py`, `init.py`, `profile/model.py`; `sample_repo.py`), §2 (2.0), §3 (notes are redacted; the sample repo; `ProfileFacts`), §4 (two files in `.delta/`, `profiles.json`, no threshold yet), §7 (`pyyaml`); SECURITY_PLAN, one new threat row in 2.3a (a cloned repo brings a profile that points at private files); PRD §5.1 (your own terms, hand editing); BUILD_PLAN 2.4 and 2.5.

## 4. Risks
| Risk | Caught by |
|---|---|
| A project name, path or code name reaches a request or a stored file | The scan returns only taxonomy strings (2.2a property); `ProfileFacts` is the only way out (2.3c); canaries through the whole run (2.5b) |
| Redaction misses an unusual name | Property tests per shape; known limits are written down; the profile and folder names are removed separately |
| Redaction eats real research terms | Test: every taxonomy phrase passes unchanged |
| A cloned repo brings a hostile profile | `project_file` rules; `init` shows it and asks, default no |
| The technique lists look wrong | Counts on the real cache in 2.1b, before anything is built on them; weights in one table; 2.6 with a two-round limit |
| A huge or hostile repo makes the scan slow or crash | Limits on files, sizes and entries; random-bytes test; scan time measured in 2.6. Python's docs say `ast.parse` can crash on extreme input; the 1 MB limit lowers that risk but doesn't remove it |
| Editing `config.toml` breaks it | The result is parsed and compared before it is written |
| arXiv's answer for an unknown ID is not documented | Recorded once, before 2.3b |
| Suggested models disappear | Re-checked in 2.4a; the user can type any name |

## 5. Out of scope
Ranking and using the weights (Phase 3), `dradar radar`, any model call, mapping notes to techniques with a model (PROMPTS §7), `agent/session.py`, `validate.py` and `apps.py`, `dradar doctor`, `dradar ask`, keyring, removing or renaming a registered profile, languages other than Python and JS/TS, an import graph.

**Open items that stay open**
- `guard.sh` gaps (Phase 0): only Shrey can edit it. Nothing in this phase depends on them.
- Gemini's JSON format was never tried against the real server, and OpenAI's page for `gpt-6-luna` lists structured outputs but doesn't mention the JSON mode we use. Check both with Shrey's OK in 3.2, the first real model call.

**Notes for later phases**
- 3.1: never offer a seed paper as a pick. Fix the lost Hugging Face votes first (phase-1.md, notes).
- 3.1: trusted **venues** can't match yet: arXiv puts "Accepted at NeurIPS" in the comment and journal fields, which we read past. Store them in the next migration, before many days settle.
- 3.1: `count_papers` and per-paper `mentions` can share one pass over the papers.
- 3.3: run `rescan` when `scan.json` is older than a week. Only registered folders may be used by `radar`.
- 6.1: the warning about `ANTHROPIC_API_KEY` in agent mode (DESIGN.md) comes to `init` together with the setup lines. MCP results leave out trusted names, which ARCHITECTURE §3 doesn't allow there.
- 6.1: `delta_ask(file)` must use the same folder rules as `project_files` and `project_file`.
- 6.3: pass the profile name and folder name to `redact` as `private`.

## Appendix: `techniques.yaml`
Copy exactly. Deliberately left out, because they match almost everything: transformer, large language model, neural network, deep learning, fine-tuning. Also left out, because they mean something else in many READMEs: `NAS` (storage), `ESM` (JavaScript modules), plain `Mamba` (the conda tool), and the package `modal` (a cloud service).

```yaml
retrieval:
  rag: {name: Retrieval-augmented generation, aliases: [RAG, retrieval augmentation, retrieval-augmented language model], packages: [llama-index, llama-index-core, haystack-ai, haystack, ragas, ragatouille, txtai], npm: [llamaindex], symbols: [RetrievalQA, VectorStoreIndex, create_retrieval_chain]}
  dense-retrieval: {name: Dense retrieval, aliases: [dense passage retrieval, DPR, bi-encoder, dual encoder, embedding-based retrieval], packages: [beir, pyserini, tevatron]}
  text-embeddings: {name: Text embedding, aliases: [sentence embedding, embedding model], packages: [sentence-transformers, fastembed, mteb, flagembedding], symbols: [SentenceTransformer, OpenAIEmbeddings, HuggingFaceEmbeddings, TextEmbedding], models: [bge, e5-small, e5-base, e5-large, e5-mistral, multilingual-e5, gte, all-minilm, all-mpnet, text-embedding, nomic-embed, jina-embeddings, voyage, embed-english, embed-multilingual, qwen3-embedding]}
  reranking: {name: Reranking, aliases: [re-ranking, reranker, re-ranker, cross-encoder, listwise ranking], packages: [rerankers, flashrank], symbols: [CrossEncoder, CohereRerank, FlagReranker], models: [bge-reranker, ms-marco, rerank, jina-reranker, mxbai-rerank, qwen3-reranker]}
  late-interaction: {name: Late interaction, aliases: [ColBERT, multi-vector retrieval, MaxSim], packages: [colbert-ai, ragatouille, pylate], models: [colbert, jina-colbert]}
  sparse-retrieval: {name: Sparse retrieval, aliases: [BM25, SPLADE, learned sparse, lexical retrieval], packages: [rank-bm25, bm25s, pyserini, elasticsearch, opensearch-py], symbols: [BM25Okapi, BM25Retriever], models: [splade]}
  hybrid-search: {name: Hybrid search, aliases: [hybrid retrieval, reciprocal rank fusion], symbols: [EnsembleRetriever, hybrid_search, reciprocal_rank_fusion]}
  ann-search: {name: Approximate nearest neighbor search, aliases: [HNSW, vector search, nearest neighbour search, vector similarity search, product quantization], packages: [faiss, faiss-cpu, faiss-gpu, hnswlib, annoy, scann, usearch, nmslib], npm: [hnswlib-node], symbols: [IndexFlatIP, IndexFlatL2, IndexIVFPQ, IndexHNSWFlat]}
  vector-databases: {name: Vector database, aliases: [vector store], packages: [chromadb, qdrant-client, pinecone, pinecone-client, weaviate-client, weaviate, pymilvus, lancedb, pgvector], npm: [chromadb, '@pinecone-database/pinecone', '@qdrant/js-client-rest', weaviate-client]}
  chunking: {name: Document chunking, aliases: [text chunking, chunking strategy, passage segmentation], packages: [chonkie, semantic-chunkers], symbols: [RecursiveCharacterTextSplitter, SentenceSplitter, SemanticChunker, CharacterTextSplitter]}
  query-rewriting: {name: Query rewriting, aliases: [query expansion, query reformulation, HyDE], symbols: [MultiQueryRetriever, HyDEQueryTransform]}
  graph-rag: {name: GraphRAG, aliases: [graph-based retrieval, graph retrieval-augmented generation], packages: [graphrag, lightrag-hku, nano-graphrag]}
  knowledge-graphs: {name: Knowledge graph, aliases: [knowledge graph completion, entity linking, ontology construction], packages: [neo4j, rdflib, pykeen]}
  question-answering: {name: Question answering, aliases: [open-domain QA, multi-hop QA, reading comprehension]}
  text-to-sql: {name: Text-to-SQL, aliases: [NL2SQL, text2sql, table question answering], packages: [vanna]}
  document-parsing: {name: Document parsing, aliases: [document understanding, document layout analysis, PDF parsing, document intelligence], packages: [unstructured, docling, marker-pdf, pymupdf4llm, layoutparser], models: [layoutlm, layoutlmv3, donut-base]}
  ocr: {name: Optical character recognition, aliases: [OCR, scene text recognition, handwriting recognition], packages: [pytesseract, easyocr, paddleocr, python-doctr, surya-ocr], models: [trocr, got-ocr]}
  recommender-systems: {name: Recommender system, aliases: [recommendation system, collaborative filtering, sequential recommendation, click-through rate prediction, generative recommendation], packages: [implicit, lightfm, recbole, torchrec, scikit-surprise]}
  learning-to-rank: {name: Learning to rank, aliases: [pairwise ranking, learned ranking], packages: [allrank], symbols: [LGBMRanker, XGBRanker]}
  deep-research: {name: Deep research agent, aliases: [agentic search, search agent, agentic RAG], packages: [tavily-python, gpt-researcher], npm: ['@tavily/core']}
  attribution: {name: Attributed generation, aliases: [citation generation, source attribution, groundedness, grounded generation]}
  fact-checking: {name: Fact checking, aliases: [fact verification, claim verification, factuality, misinformation detection]}
  summarization: {name: Text summarization, aliases: [abstractive summarization, document summarization, text summarisation], packages: [rouge-score, sumy]}
  topic-modeling: {name: Topic modeling, aliases: [topic model, topic modelling, topic discovery], packages: [bertopic, gensim, top2vec]}
  information-extraction: {name: Information extraction, aliases: [NER, named entity recognition, relation extraction, event extraction], packages: [spacy, gliner, flair, stanza], symbols: [AutoModelForTokenClassification]}
  text-classification: {name: Text classification, aliases: [sentiment analysis, intent classification, intent detection], packages: [setfit, fasttext], symbols: [AutoModelForSequenceClassification]}
  machine-translation: {name: Machine translation, aliases: [neural machine translation, NMT, translation quality], packages: [sacrebleu], models: [nllb, opus-mt, m2m100, madlad400]}

agents:
  llm-agents: {name: LLM agent, aliases: [language agent, autonomous agent, agentic workflow, language model agent, agentic AI, agentic system], packages: [langgraph, smolagents, crewai, autogen, pyautogen, openai-agents, agents, pydantic-ai, google-adk, claude-agent-sdk, strands-agents], npm: ['@langchain/langgraph', '@openai/agents', '@anthropic-ai/claude-agent-sdk', '@mastra/core', mastra], symbols: [AgentExecutor, create_react_agent, CodeAgent, StateGraph]}
  tool-use: {name: Tool use, aliases: [tool calling, function calling, API calling, tool learning, tool-augmented], symbols: [tool_choice, bind_tools, tool_calls, function_call]}
  mcp: {name: Model Context Protocol, aliases: [MCP], packages: [mcp, fastmcp], npm: ['@modelcontextprotocol/sdk'], symbols: [FastMCP]}
  multi-agent-systems: {name: Multi-agent system, aliases: [multi-agent collaboration, multi-agent debate, multi-agent LLM, agent orchestration], packages: [crewai, autogen, camel-ai, metagpt]}
  agent-memory: {name: Agent memory, aliases: [memory-augmented agent, episodic memory, long-term memory], packages: [mem0ai, mem0, letta, zep-python, langmem]}
  task-planning: {name: Task planning, aliases: [task decomposition, hierarchical planning, agent planning, LLM planning]}
  code-generation: {name: Code generation, aliases: [program synthesis, code LLM, code language model, code completion], packages: [human-eval, evalplus], models: [codellama, starcoder, starcoder2, deepseek-coder, qwen2.5-coder, qwen3-coder, codegen]}
  software-agents: {name: Software engineering agent, aliases: [SWE-bench, coding agent, program repair, issue resolution, vulnerability detection], packages: [swebench, aider-chat, openhands-ai]}
  gui-agents: {name: GUI agent, aliases: [computer use, computer-use agent, web agent, browser agent, mobile agent, web navigation], packages: [browser-use], npm: ['@browserbasehq/stagehand']}
  agent-evaluation: {name: Agent benchmark, aliases: [agent evaluation, agentic benchmark, agentic evaluation]}
  user-simulation: {name: User simulation, aliases: [simulated user, social simulation, generative agent, LLM-based simulation]}
  prompt-optimization: {name: Prompt optimization, aliases: [automatic prompt engineering, prompt evolution, DSPy], packages: [dspy, dspy-ai, textgrad], symbols: [MIPROv2, BootstrapFewShot, GEPA]}
  test-generation: {name: Unit test generation, aliases: [automated test generation, test case generation, fuzzing]}
  dialogue-systems: {name: Dialogue system, aliases: [conversational agent, task-oriented dialogue, chatbot, multi-turn conversation], packages: [rasa]}
  personalization: {name: LLM personalization, aliases: [personalized language model, user modeling, personalized generation]}

inference:
  speculative-decoding: {name: Speculative decoding, aliases: [speculative sampling, draft model, assisted generation, speculative execution], symbols: [assistant_model, num_speculative_tokens, speculative_model, speculative_config]}
  kv-cache: {name: KV cache, aliases: [key-value cache, prefix caching, cache eviction, context caching], packages: [lmcache], symbols: [past_key_values, enable_prefix_caching, DynamicCache, StaticCache]}
  quantization: {name: Quantization, aliases: [post-training quantization, GPTQ, AWQ, SmoothQuant, low-bit], packages: [bitsandbytes, auto-gptq, autoawq, gptqmodel, llmcompressor, optimum-quanto, torchao, neural-compressor], symbols: [BitsAndBytesConfig, load_in_4bit, load_in_8bit, GPTQConfig, AwqConfig, quantize_dynamic]}
  quantization-aware-training: {name: Quantization-aware training, aliases: [QAT, BitNet, 1-bit LLM, ternary weight, binary neural network], symbols: [prepare_qat]}
  pruning: {name: Model pruning, aliases: [structured pruning, network pruning, weight sparsity, sparse neural network, lottery ticket], packages: [torch-pruning, sparseml], symbols: [l1_unstructured, global_unstructured, ln_structured]}
  knowledge-distillation: {name: Knowledge distillation, aliases: [model distillation, distillation loss, teacher-student, on-policy distillation], packages: [torchdistill], symbols: [distillation_loss, DistillationTrainer]}
  llm-serving: {name: LLM serving, aliases: [LLM inference, inference serving, continuous batching, disaggregated serving, inference engine], packages: [vllm, sglang, lmdeploy, bentoml, litserve, tensorrt-llm], symbols: [SamplingParams, gpu_memory_utilization, tensor_parallel_size]}
  on-device-inference: {name: On-device inference, aliases: [edge inference, edge deployment, mobile inference, on-device LLM, edge device], packages: [llama-cpp-python, llama-cpp, mlx, mlx-lm, coremltools, executorch, ollama, tflite-runtime, ai-edge-litert], npm: ['@mlc-ai/web-llm', node-llama-cpp, onnxruntime-web, '@huggingface/transformers', '@xenova/transformers', ollama]}
  efficient-attention: {name: Efficient attention, aliases: [FlashAttention, linear attention, sparse attention, sliding window attention, multi-query attention, grouped-query attention], packages: [flash-attn, xformers], symbols: [scaled_dot_product_attention, flash_attention_2, memory_efficient_attention]}
  constrained-decoding: {name: Constrained decoding, aliases: [structured generation, structured output, grammar-constrained, guided decoding], packages: [outlines, guidance, lm-format-enforcer, xgrammar, instructor, jsonformer], npm: ['@instructor-ai/instructor'], symbols: [guided_json, with_structured_output, response_format]}
  decoding-strategies: {name: Decoding strategy, aliases: [nucleus sampling, contrastive decoding, beam search, min-p sampling], symbols: [num_beams, contrastive_search]}
  early-exit: {name: Early exit, aliases: [early exiting, adaptive computation, layer skipping, dynamic inference, dynamic depth]}
  model-compression: {name: Model compression, aliases: [low-rank factorization, tensor decomposition, compressed language model]}
  mixture-of-experts: {name: Mixture of experts, aliases: [MoE, mixture-of-experts model, expert routing, sparse expert], symbols: [num_experts_per_tok, num_local_experts], models: [mixtral, deepseek-v3, deepseek-v2]}
  model-routing: {name: LLM routing, aliases: [model routing, model cascade, LLM cascade, query routing], packages: [routellm, semantic-router]}
  prompt-compression: {name: Prompt compression, aliases: [token pruning, context compression, token merging, visual token reduction], packages: [llmlingua]}
  ml-compilers: {name: Deep learning compiler, aliases: [machine learning compiler, graph compilation, kernel fusion, tensor compiler], packages: [apache-tvm, tvm, triton, iree-compiler, torch-tensorrt, openvino]}
  request-scheduling: {name: Request scheduling, aliases: [GPU scheduling, cluster scheduling, inference scheduling, GPU sharing]}
  diffusion-language-models: {name: Diffusion language model, aliases: [diffusion LLM, discrete diffusion, block diffusion, masked diffusion], models: [llada]}

training:
  lora: {name: LoRA, aliases: [low-rank adaptation, low-rank adapter], packages: [peft, loralib, unsloth], symbols: [LoraConfig, lora_alpha, lora_r, lora_rank, lora_dropout, get_peft_model]}
  qlora: {name: QLoRA, aliases: [quantized low-rank adaptation], symbols: [prepare_model_for_kbit_training, bnb_4bit_quant_type, bnb_4bit_compute_dtype]}
  parameter-efficient-fine-tuning: {name: Parameter-efficient fine-tuning, aliases: [PEFT, parameter-efficient finetuning, adapter tuning, prefix tuning, prompt tuning, soft prompt, DoRA], packages: [peft, adapters, adapter-transformers], symbols: [PrefixTuningConfig, PromptTuningConfig, IA3Config]}
  instruction-tuning: {name: Instruction tuning, aliases: [instruction following, supervised fine-tuning, supervised finetuning, SFT, instruction-tuned], packages: [trl, axolotl, llamafactory, torchtune], symbols: [SFTTrainer, SFTConfig]}
  preference-optimization: {name: Direct preference optimization, aliases: [DPO, preference optimization, KTO, ORPO, SimPO], symbols: [DPOTrainer, DPOConfig, KTOTrainer, ORPOTrainer, CPOTrainer]}
  rlhf: {name: Reinforcement learning from human feedback, aliases: [RLHF, RLAIF, LLM alignment, preference learning, human preference], packages: [openrlhf, trlx], symbols: [PPOTrainer, AutoModelForCausalLMWithValueHead]}
  reward-models: {name: Reward model, aliases: [reward modeling, process reward model, PRM, reward hacking, rubric-based reward], packages: [rewardbench], symbols: [RewardTrainer, RewardConfig]}
  rl-for-reasoning: {name: Group relative policy optimization, aliases: [GRPO, reinforcement learning for reasoning, RLVR, verifiable reward], packages: [verl, verifiers, prime-rl], symbols: [GRPOTrainer, GRPOConfig]}
  model-merging: {name: Model merging, aliases: [task arithmetic, weight averaging, model soup, task vector], packages: [mergekit]}
  continual-learning: {name: Continual learning, aliases: [lifelong learning, catastrophic forgetting, incremental learning], packages: [avalanche-lib, avalanche]}
  domain-adaptation: {name: Domain adaptation, aliases: [domain generalization, distribution shift, out-of-distribution generalization, domain shift], packages: [wilds]}
  transfer-learning: {name: Transfer learning, aliases: [cross-lingual transfer, cross-domain transfer]}
  few-shot-learning: {name: Few-shot learning, aliases: [few-shot classification, meta-learning, MAML, one-shot learning], packages: [learn2learn, higher]}
  multi-task-learning: {name: Multi-task learning, aliases: [multitask learning, task balancing]}
  curriculum-learning: {name: Curriculum learning, aliases: [data ordering, self-paced learning, training curriculum]}
  active-learning: {name: Active learning, aliases: [uncertainty sampling, label-efficient learning], packages: [modal-python, small-text, baal]}
  semi-supervised-learning: {name: Semi-supervised learning, aliases: [pseudo-labeling, pseudo-label, self-training, weak supervision, weakly supervised], packages: [snorkel]}
  machine-unlearning: {name: Machine unlearning, aliases: [LLM unlearning, concept erasure, selective forgetting]}
  knowledge-editing: {name: Knowledge editing, aliases: [model editing, factual editing], packages: [easyeditor]}
  test-time-training: {name: Test-time training, aliases: [test-time adaptation, TTT]}
  contrastive-learning: {name: Contrastive learning, aliases: [InfoNCE, contrastive loss, SimCLR, triplet loss, metric learning], packages: [pytorch-metric-learning], symbols: [MultipleNegativesRankingLoss, TripletLoss, NTXentLoss, TripletMarginLoss]}
  distributed-training: {name: Distributed training, aliases: [data parallelism, model parallelism, pipeline parallelism, tensor parallelism, FSDP, sharded training], packages: [deepspeed, fairscale, horovod, megatron-core, colossalai, torchtitan], symbols: [FullyShardedDataParallel, DistributedDataParallel, fsdp, init_process_group]}
  memory-efficient-training: {name: Memory-efficient training, aliases: [gradient checkpointing, activation checkpointing, GaLore, optimizer offloading], symbols: [gradient_checkpointing, gradient_checkpointing_enable]}
  mixed-precision: {name: Mixed-precision training, aliases: [low-precision training, FP8, half precision], packages: [transformer-engine], symbols: [GradScaler, fp8_autocast]}
  optimizers: {name: Optimizer design, aliases: [Muon optimizer, Shampoo, second-order optimization, adaptive optimizer, sharpness-aware minimization, AdamW], packages: [pytorch-optimizer, torch-optimizer, muon-optimizer, lion-pytorch, prodigyopt, schedulefree], symbols: [Muon, Shampoo]}
  decentralized-training: {name: Decentralized training, aliases: [low-communication training, DiLoCo, fault-tolerant training, elastic training], packages: [hivemind]}
  generalization-theory: {name: Generalization theory, aliases: [implicit bias, neural tangent kernel, loss landscape, double descent, grokking, generalization bound]}
  scaling-laws: {name: Scaling law, aliases: [compute-optimal, neural scaling]}
  pretraining: {name: Language model pretraining, aliases: [LLM pre-training, LLM pretraining, continual pre-training, continued pretraining, mid-training], packages: [nanotron, litgpt]}

models:
  state-space-models: {name: State space model, aliases: [SSM, Mamba model, Mamba-based, Mamba block, Mamba2, vision Mamba, selective state space], packages: [mamba-ssm], models: [mamba-130m, mamba-370m, mamba-790m, mamba-1.4b, mamba-2.8b, mamba2, falcon-mamba, jamba]}
  linear-rnns: {name: Linear recurrent network, aliases: [RWKV, xLSTM, linear RNN, recurrent language model], models: [rwkv]}
  positional-encoding: {name: Positional encoding, aliases: [rotary position embedding, RoPE, positional embedding, position encoding, ALiBi], symbols: [apply_rotary_pos_emb, rope_theta, RotaryEmbedding]}
  long-context: {name: Long context, aliases: [long-context language model, context window extension, context extension, context length extension], symbols: [rope_scaling]}
  tokenization: {name: Tokenization, aliases: [byte-level model, subword segmentation, BPE, tokenizer-free, tokenizer design], symbols: [BpeTrainer, SentencePieceTrainer, train_new_from_iterator, WordPieceTrainer]}
  small-language-models: {name: Small language model, aliases: [SLM, compact language model, lightweight language model], models: [phi, smollm, smollm2, smollm3, tinyllama]}
  encoder-models: {name: Encoder language model, aliases: [BERT, masked language model, ModernBERT, masked language modeling], symbols: [AutoModelForMaskedLM], models: [bert, roberta, deberta, modernbert, distilbert, electra]}
  multilingual-models: {name: Multilingual language model, aliases: [low-resource language, cross-lingual, multilingual NLP, code-switching], models: [xlm-roberta, aya]}
  memory-models: {name: Memory-augmented model, aliases: [external memory, neural memory, memory layer, associative memory]}
  hypernetworks: {name: Hypernetwork, aliases: [weight generation, parameter generation]}
  equivariant-networks: {name: Equivariant neural network, aliases: [equivariance, geometric deep learning, group equivariant], packages: [e3nn, escnn]}
  architecture-search: {name: Neural architecture search, aliases: [differentiable architecture search, automated architecture design], packages: [nni]}
  neural-odes: {name: Neural ODE, aliases: [neural ordinary differential equation, neural differential equation], packages: [torchdiffeq, diffrax, torchsde]}
  kolmogorov-arnold-networks: {name: Kolmogorov-Arnold network, aliases: [KAN], packages: [pykan]}
  spiking-networks: {name: Spiking neural network, aliases: [SNN, neuromorphic computing, neuromorphic], packages: [snntorch, spikingjelly, norse]}
  normalizing-flows: {name: Normalizing flow, aliases: [flow-based model, invertible neural network], packages: [nflows, normflows, zuko]}
  variational-autoencoders: {name: Variational autoencoder, aliases: [VAE, VQ-VAE, vector-quantized, discrete latent], packages: [vector-quantize-pytorch], symbols: [AutoencoderKL, VectorQuantizer]}
  energy-based-models: {name: Energy-based model, aliases: [EBM, score matching]}
  world-models: {name: World model, aliases: [latent dynamics model, learned simulator, predictive world model]}

data:
  data-curation: {name: Data curation, aliases: [data filtering, data selection, data quality, data pruning], packages: [datatrove, nemo-curator, data-juicer, cleanlab]}
  deduplication: {name: Data deduplication, aliases: [near-duplicate detection, MinHash], packages: [datasketch, text-dedup, semhash], symbols: [MinHashLSH]}
  synthetic-data: {name: Synthetic data, aliases: [synthetic data generation, LLM-generated data, self-instruct, synthetic dataset], packages: [distilabel, synthetic-data-kit, sdv]}
  data-augmentation: {name: Data augmentation, aliases: [mixup, CutMix, augmentation policy], packages: [albumentations, nlpaug, audiomentations, imgaug], symbols: [RandAugment, AutoAugment]}
  data-contamination: {name: Data contamination, aliases: [benchmark contamination, test set leakage, training data memorization]}
  annotation: {name: Data annotation, aliases: [LLM annotation, crowdsourcing, annotator disagreement, human annotation], packages: [label-studio, label-studio-sdk, argilla]}
  data-attribution: {name: Training data attribution, aliases: [influence function, data valuation, data influence], packages: [dattri, pydvl]}
  dataset-distillation: {name: Dataset distillation, aliases: [dataset condensation, coreset selection, coreset]}

reasoning:
  chain-of-thought: {name: Chain of thought, aliases: [CoT, step-by-step reasoning, reasoning trace, chain-of-thought prompting]}
  reasoning-models: {name: Reasoning model, aliases: [LLM reasoning, mathematical reasoning, math reasoning, overthinking, reasoning language model], packages: [math-verify], symbols: [reasoning_effort, enable_thinking, thinking_budget], models: [deepseek-r1, qwq, o1, o3, o4-mini]}
  test-time-compute: {name: Test-time compute, aliases: [inference-time scaling, test-time scaling, best-of-N, self-consistency, inference-time compute]}
  tree-search: {name: Tree search, aliases: [Monte Carlo tree search, MCTS, tree of thoughts]}
  in-context-learning: {name: In-context learning, aliases: [few-shot prompting, ICL, demonstration selection, many-shot], symbols: [FewShotPromptTemplate, FewShotChatMessagePromptTemplate, SemanticSimilarityExampleSelector]}
  prompt-engineering: {name: Prompt engineering, aliases: [prompting strategy, prompt design, prompt sensitivity], symbols: [ChatPromptTemplate, PromptTemplate]}
  self-correction: {name: Self-correction, aliases: [self-refinement, self-reflection, self-critique, self-improvement, self-improving]}
  theorem-proving: {name: Theorem proving, aliases: [formal verification, autoformalization, Lean 4, proof generation, formal proof], packages: [lean-dojo, z3-solver]}
  neurosymbolic: {name: Neuro-symbolic, aliases: [neurosymbolic, symbolic reasoning, logic programming, symbolic regression], packages: [pysr]}
  causal-inference: {name: Causal inference, aliases: [causal discovery, treatment effect, causal graph, counterfactual], packages: [dowhy, econml, causalml, causal-learn]}

evaluation:
  llm-evaluation: {name: LLM evaluation, aliases: [language model evaluation, LLM benchmark, evaluation harness], packages: [lm-eval, deepeval, crfm-helm, lighteval, opencompass, inspect-ai], npm: [promptfoo]}
  llm-as-judge: {name: LLM-as-a-judge, aliases: [LLM judge, LLM-as-judge, judge model, LLM evaluator], packages: [prometheus-eval, autoevals], symbols: [GEval]}
  hallucination: {name: Hallucination detection, aliases: [hallucination, faithfulness, hallucination mitigation], packages: [selfcheckgpt, lettucedetect]}
  calibration: {name: Confidence calibration, aliases: [model calibration, calibration error, verbalized confidence, overconfidence], packages: [netcal], symbols: [CalibratedClassifierCV]}
  uncertainty: {name: Uncertainty quantification, aliases: [predictive uncertainty, uncertainty estimation, epistemic uncertainty, Bayesian deep learning], packages: [uncertainty-toolbox, laplace-torch]}
  conformal-prediction: {name: Conformal prediction, aliases: [conformal inference, prediction set, coverage guarantee], packages: [mapie, crepes, torchcp]}
  retrieval-evaluation: {name: RAG evaluation, aliases: [retrieval evaluation, retrieval benchmark, context relevance], packages: [ragas, trulens, trulens-eval, ranx, ir-measures, pytrec-eval], symbols: [context_precision, context_recall, answer_relevancy]}
  model-monitoring: {name: Model monitoring, aliases: [data drift, concept drift, drift detection, LLM observability], packages: [evidently, langfuse, langsmith, arize-phoenix, whylogs, alibi-detect, nannyml], npm: [langfuse, langsmith]}
  anomaly-detection: {name: Anomaly detection, aliases: [out-of-distribution detection, OOD detection, novelty detection, outlier detection], packages: [pyod, pytorch-ood, anomalib], symbols: [IsolationForest, LocalOutlierFactor, OneClassSVM]}
  human-ai: {name: Human-AI collaboration, aliases: [human-AI interaction, human-in-the-loop, AI-assisted decision]}
  fairness: {name: Algorithmic fairness, aliases: [bias mitigation, social bias, gender bias, debiasing, group fairness], packages: [fairlearn, aif360]}

safety:
  jailbreaks: {name: Jailbreak attack, aliases: [jailbreak, jailbreaking, adversarial prompt, LLM red teaming, red-teaming], packages: [garak, pyrit, nanogcg]}
  prompt-injection: {name: Prompt injection, aliases: [indirect prompt injection, tool poisoning, agent security, agent hijacking], packages: [rebuff, llm-guard]}
  guardrails: {name: LLM guardrail, aliases: [guardrail, content moderation, safety classifier, toxicity detection, harmful content], packages: [guardrails-ai, guardrails, nemoguardrails, detoxify], models: [llama-guard, shieldgemma, omni-moderation, text-moderation]}
  safety-alignment: {name: Safety alignment, aliases: [refusal behavior, over-refusal, safety tuning, constitutional AI, harmlessness]}
  adversarial-robustness: {name: Adversarial robustness, aliases: [adversarial example, adversarial attack, adversarial training, certified robustness], packages: [foolbox, adversarial-robustness-toolbox, torchattacks, cleverhans, autoattack], symbols: [FastGradientMethod, ProjectedGradientDescent]}
  backdoor-attacks: {name: Backdoor attack, aliases: [data poisoning, trojan attack, backdoor defense]}
  watermarking: {name: Watermarking, aliases: [AI-generated text detection, machine-generated text, deepfake detection, content provenance]}
  mechanistic-interpretability: {name: Mechanistic interpretability, aliases: [circuit analysis, circuit discovery, activation patching, causal tracing, induction head], packages: [transformer-lens, nnsight, baukit, pyvene], symbols: [HookedTransformer]}
  sparse-autoencoders: {name: Sparse autoencoder, aliases: [SAE, superposition hypothesis, monosemanticity, dictionary learning, transcoder], packages: [sae-lens, dictionary-learning]}
  activation-steering: {name: Activation steering, aliases: [steering vector, representation engineering, activation engineering, linear probe, linear probing], packages: [repeng, steering-vectors]}
  explainability: {name: Explainable AI, aliases: [XAI, feature attribution, saliency map, post-hoc explanation, SHAP], packages: [shap, lime, captum, alibi, interpret], symbols: [IntegratedGradients, TreeExplainer]}
  privacy-attacks: {name: Membership inference, aliases: [membership inference attack, model extraction, training data extraction, privacy leakage, model inversion]}
  differential-privacy: {name: Differential privacy, aliases: [DP-SGD, differentially private], packages: [opacus, tensorflow-privacy, diffprivlib], symbols: [PrivacyEngine]}
  federated-learning: {name: Federated learning, aliases: [federated optimization, FedAvg, federated fine-tuning], packages: [flwr, fedml, tensorflow-federated, openfl]}
  ai-deception: {name: AI deception, aliases: [deceptive alignment, sandbagging, scheming, sycophancy, scalable oversight]}

vision:
  object-detection: {name: Object detection, aliases: [DETR, YOLO, open-vocabulary detection, detection transformer], packages: [ultralytics, detectron2, mmdet, supervision, effdet], models: [yolo, yolov, detr, rt-detr, grounding-dino]}
  image-segmentation: {name: Image segmentation, aliases: [semantic segmentation, instance segmentation, segment anything, panoptic segmentation, segmentation model], packages: [segment-anything, sam2, segmentation-models-pytorch, mmsegmentation], symbols: [SamPredictor, UNet], models: [sam-vit, sam2, mask2former, segformer]}
  image-classification: {name: Image classification, aliases: [image recognition, fine-grained recognition], packages: [timm], symbols: [AutoModelForImageClassification], models: [resnet, efficientnet, convnext]}
  vision-transformers: {name: Vision transformer, aliases: [ViT, Swin transformer, patch embedding], packages: [vit-pytorch], symbols: [ViTModel, ViTForImageClassification], models: [vit-tiny, vit-small, vit-base, vit-large, vit-huge, swin, deit]}
  self-supervised-learning: {name: Self-supervised learning, aliases: [self-supervised representation, DINOv2, DINOv3, masked autoencoder, JEPA, masked image modeling], packages: [lightly, solo-learn], models: [dinov2, dinov3, vit-mae]}
  object-tracking: {name: Object tracking, aliases: [multi-object tracking, visual tracking, tracking-by-detection, point tracking], packages: [deep-sort-realtime, norfair, boxmot]}
  pose-estimation: {name: Pose estimation, aliases: [human pose, keypoint detection, motion capture, human motion generation], packages: [mediapipe, mmpose, smplx]}
  depth-estimation: {name: Depth estimation, aliases: [monocular depth, stereo matching, depth completion], models: [depth-anything, midas, dpt, zoedepth]}
  3d-reconstruction: {name: 3D reconstruction, aliases: [structure from motion, multi-view stereo, SLAM, visual odometry, novel view synthesis], packages: [pycolmap, kornia, pytorch3d], models: [dust3r, mast3r, vggt]}
  gaussian-splatting: {name: Gaussian splatting, aliases: [3D Gaussian, 3DGS], packages: [gsplat, diff-gaussian-rasterization]}
  neural-radiance-fields: {name: Neural radiance field, aliases: [NeRF, neural rendering, radiance field, implicit neural representation], packages: [nerfstudio, nerfacc]}
  point-clouds: {name: Point cloud, aliases: [LiDAR, 3D object detection, 3D perception], packages: [open3d, spconv, laspy]}
  video-understanding: {name: Video understanding, aliases: [action recognition, video question answering, temporal grounding, video-language model], packages: [decord, pytorchvideo, mmaction2], models: [videomae, internvideo, timesformer]}
  image-restoration: {name: Image restoration, aliases: [super-resolution, image denoising, deblurring, image inpainting, image enhancement], packages: [realesrgan, basicsr], symbols: [StableDiffusionInpaintPipeline]}
  face-recognition: {name: Face recognition, aliases: [face verification, facial expression recognition, person re-identification], packages: [insightface, facenet-pytorch, deepface, face-recognition, torchreid]}
  remote-sensing: {name: Remote sensing, aliases: [satellite imagery, earth observation, geospatial], packages: [torchgeo, rasterio, segment-geospatial, geopandas]}
  medical-imaging: {name: Medical imaging, aliases: [medical image analysis, radiology report, chest X-ray, MRI, computational pathology, histopathology, medical image segmentation], packages: [monai, torchio, nnunetv2, pydicom, nibabel, simpleitk, openslide-python, tiatoolbox], models: [biomedclip, medsam]}
  autonomous-driving: {name: Autonomous driving, aliases: [self-driving, trajectory prediction, motion forecasting, BEV, end-to-end driving], packages: [nuscenes-devkit, carla]}

generative:
  diffusion-models: {name: Diffusion model, aliases: [denoising diffusion, DDPM, score-based generative, latent diffusion, Stable Diffusion, classifier-free guidance], packages: [diffusers, k-diffusion], symbols: [DDPMScheduler, DDIMScheduler, StableDiffusionPipeline, UNet2DConditionModel, guidance_scale]}
  flow-matching: {name: Flow matching, aliases: [rectified flow, stochastic interpolant], packages: [torchcfm, flow-matching], symbols: [FlowMatchEulerDiscreteScheduler]}
  image-generation: {name: Image generation, aliases: [text-to-image, image synthesis, T2I], symbols: [StableDiffusionXLPipeline, FluxPipeline, AutoPipelineForText2Image], models: [flux.1, flux.2, stable-diffusion, sdxl, dall-e, gpt-image, imagen]}
  image-editing: {name: Image editing, aliases: [instruction-based editing, ControlNet, controllable generation, DreamBooth, textual inversion, subject-driven generation], packages: [controlnet-aux], symbols: [ControlNetModel, StableDiffusionControlNetPipeline, StableDiffusionImg2ImgPipeline]}
  video-generation: {name: Video generation, aliases: [text-to-video, video diffusion, image-to-video, T2V, video editing], symbols: [CogVideoXPipeline, WanPipeline], models: [wan2.1, wan2.2, cogvideox, hunyuanvideo, stable-video-diffusion, ltx-video, sora, veo]}
  3d-generation: {name: 3D generation, aliases: [text-to-3D, image-to-3D, 3D asset generation, mesh generation, shape generation], packages: [trimesh], models: [hunyuan3d, triposr, trellis]}
  gans: {name: Generative adversarial network, aliases: [GAN, StyleGAN], packages: [stylegan2-pytorch]}
  few-step-generation: {name: Few-step generation, aliases: [consistency model, one-step generation, diffusion distillation, step distillation], symbols: [LCMScheduler], models: [lcm, sdxl-turbo, sd-turbo]}
  autoregressive-images: {name: Autoregressive image generation, aliases: [visual autoregressive, image tokenizer, visual tokenizer]}
  diffusion-transformers: {name: Diffusion transformer, aliases: [DiT, MMDiT], symbols: [DiTTransformer2DModel, FluxTransformer2DModel], models: [dit-xl]}
  avatar-generation: {name: Talking head generation, aliases: [audio-driven animation, lip sync, avatar generation, digital human]}

multimodal:
  vision-language-models: {name: Vision-language model, aliases: [VLM, multimodal large language model, multimodal LLM, MLLM, LVLM, visual instruction tuning], packages: [qwen-vl-utils], symbols: [LlavaForConditionalGeneration, AutoModelForVision2Seq, AutoModelForImageTextToText], models: [llava, qwen2-vl, qwen2.5-vl, qwen3-vl, internvl, internvl2, internvl3, paligemma, idefics, smolvlm, pixtral]}
  clip: {name: CLIP, aliases: [contrastive language-image pretraining, image-text matching, SigLIP, zero-shot image classification], packages: [open-clip-torch, open-clip, clip], symbols: [CLIPModel, CLIPProcessor], models: [clip-vit, siglip, siglip2]}
  visual-question-answering: {name: Visual question answering, aliases: [VQA, visual reasoning, chart understanding, visual grounding, spatial reasoning]}
  image-captioning: {name: Image captioning, aliases: [dense captioning, image description, video captioning], models: [blip, blip2]}
  multimodal-retrieval: {name: Multimodal retrieval, aliases: [cross-modal retrieval, image-text retrieval, composed image retrieval, visual document retrieval, ColPali], packages: [byaldi, colpali-engine], models: [colpali, colqwen2, colqwen2.5]}
  multimodal-fusion: {name: Multimodal fusion, aliases: [multimodal learning, sensor fusion, missing modality]}
  omni-models: {name: Omni-modal model, aliases: [any-to-any, unified multimodal model, audio-visual], models: [qwen2.5-omni, qwen3-omni]}

audio:
  speech-recognition: {name: Speech recognition, aliases: [automatic speech recognition, ASR, speech-to-text], packages: [openai-whisper, whisper, faster-whisper, whisperx, jiwer, nemo-toolkit, espnet, vosk], symbols: [WhisperForConditionalGeneration, WhisperModel, AutoModelForSpeechSeq2Seq], models: [whisper, wav2vec2, hubert, parakeet]}
  text-to-speech: {name: Text-to-speech, aliases: [TTS, speech synthesis, voice cloning, vocoder, voice conversion], packages: [tts, coqui-tts, piper-tts, kokoro, chatterbox-tts, edge-tts, elevenlabs], npm: ['@elevenlabs/elevenlabs-js'], models: [xtts, bark, vits, f5-tts, tts-1, kokoro]}
  speaker-recognition: {name: Speaker recognition, aliases: [speaker verification, speaker diarization, speaker identification], packages: [pyannote-audio, pyannote, resemblyzer, speechbrain], models: [ecapa-tdnn, speaker-diarization]}
  speech-enhancement: {name: Speech enhancement, aliases: [speech separation, source separation, noise suppression, audio denoising], packages: [demucs, asteroid, deepfilternet, noisereduce]}
  music-generation: {name: Music generation, aliases: [music information retrieval, symbolic music, audio generation, text-to-audio], packages: [audiocraft, pretty-midi, miditok, madmom, essentia], models: [musicgen, audioldm, stable-audio]}
  audio-classification: {name: Audio classification, aliases: [audio tagging, sound event detection, acoustic scene, bioacoustics], packages: [openl3, panns-inference], models: [ast-finetuned, clap, yamnet]}
  speech-language-models: {name: Speech language model, aliases: [spoken dialogue, speech LLM, audio language model, full-duplex, voice agent], packages: [livekit-agents, pipecat-ai, pipecat], npm: ['@livekit/agents'], models: [moshi, qwen2-audio, gpt-realtime]}

decisions:
  deep-rl: {name: Deep reinforcement learning, aliases: [policy gradient, actor-critic, PPO, Q-learning, policy optimization], packages: [stable-baselines3, gymnasium, gym, tianshou, torchrl, sb3-contrib], symbols: [rllib, PPO, SAC, DQN]}
  offline-rl: {name: Offline reinforcement learning, aliases: [offline RL, batch reinforcement learning, conservative Q-learning, decision transformer], packages: [d3rlpy, minari, d4rl]}
  multi-agent-rl: {name: Multi-agent reinforcement learning, aliases: [MARL, cooperative multi-agent, self-play], packages: [pettingzoo, smac]}
  model-based-rl: {name: Model-based reinforcement learning, aliases: [model-based RL, model predictive control, Dreamer agent], packages: [mbrl]}
  imitation-learning: {name: Imitation learning, aliases: [behavior cloning, behaviour cloning, learning from demonstration, inverse reinforcement learning, diffusion policy], packages: [imitation, robomimic]}
  robot-manipulation: {name: Robot manipulation, aliases: [robotic manipulation, dexterous manipulation, robotic grasping, robot learning, bimanual], packages: [robosuite, lerobot, mani-skill]}
  vla-models: {name: Vision-language-action model, aliases: [VLA, robot foundation model, generalist robot policy], models: [openvla, smolvla, pi0, octo-base, octo-small]}
  sim-to-real: {name: Sim-to-real, aliases: [sim2real, domain randomization, physics simulation, robot simulation], packages: [mujoco, mujoco-py, isaacgym, isaaclab, brax, genesis-world, mujoco-mjx, pybullet]}
  legged-locomotion: {name: Legged locomotion, aliases: [humanoid robot, quadruped, whole-body control, humanoid control]}
  robot-navigation: {name: Robot navigation, aliases: [visual navigation, vision-and-language navigation, embodied navigation, motion planning, embodied AI], packages: [habitat-sim, ompl]}
  bandits: {name: Multi-armed bandit, aliases: [contextual bandit, Thompson sampling, regret bound], packages: [vowpalwabbit, mabwiser, contextualbandits, obp]}
  bayesian-optimization: {name: Bayesian optimization, aliases: [Gaussian process, black-box optimization, hyperparameter optimization, hyperparameter tuning, acquisition function], packages: [botorch, gpytorch, optuna, hyperopt, ax-platform, bayesian-optimization, scikit-optimize, skopt], symbols: [GaussianProcessRegressor]}

classical:
  graph-neural-networks: {name: Graph neural network, aliases: [GNN, message passing, graph attention network, graph transformer, node classification, link prediction, graph representation learning], packages: [torch-geometric, dgl, spektral, jraph, ogb], symbols: [GCNConv, GATConv, SAGEConv, MessagePassing]}
  time-series: {name: Time series forecasting, aliases: [time series foundation model, time series analysis, temporal forecasting, demand forecasting, time series], packages: [prophet, neuralforecast, statsforecast, darts, gluonts, sktime, pytorch-forecasting, chronos-forecasting, timesfm, pmdarima], models: [chronos, timesfm, moirai, patchtst]}
  tabular-learning: {name: Tabular data, aliases: [tabular learning, gradient boosting, tabular foundation model, boosted trees], packages: [xgboost, lightgbm, catboost, tabpfn, pytorch-tabnet], symbols: [XGBClassifier, XGBRegressor, LGBMClassifier, CatBoostClassifier, HistGradientBoostingClassifier]}
  automl: {name: AutoML, aliases: [automated machine learning, algorithm selection], packages: [autogluon, autogluon-tabular, auto-sklearn, flaml, tpot, pycaret]}
  clustering: {name: Clustering, aliases: [deep clustering, spectral clustering, density-based clustering, k-means], packages: [hdbscan], symbols: [KMeans, DBSCAN, HDBSCAN, AgglomerativeClustering]}
  dimensionality-reduction: {name: Dimensionality reduction, aliases: [UMAP, t-SNE, manifold learning], packages: [umap-learn, umap, opentsne, pacmap], symbols: [TSNE]}
  imbalanced-learning: {name: Class imbalance, aliases: [long-tailed recognition, imbalanced classification, long-tailed learning, imbalanced data], packages: [imbalanced-learn, imblearn], symbols: [SMOTE, FocalLoss]}
  bayesian-inference: {name: Bayesian inference, aliases: [variational inference, probabilistic programming, MCMC, simulation-based inference], packages: [pymc, pyro-ppl, pyro, numpyro, pystan, cmdstanpy, blackjax, sbi, tensorflow-probability]}
  optimal-transport: {name: Optimal transport, aliases: [Wasserstein distance, Sinkhorn], packages: [pot, ott-jax, geomloss]}
  fraud-detection: {name: Fraud detection, aliases: [financial fraud, anti-money laundering, credit scoring]}
  financial-ml: {name: Financial machine learning, aliases: [stock prediction, portfolio optimization, algorithmic trading, financial LLM], packages: [backtrader, vectorbt, pyqlib, qlib, finrl], models: [finbert, fingpt]}
  legal-nlp: {name: Legal NLP, aliases: [legal reasoning, legal judgment prediction, contract analysis, legal LLM]}
  education-ai: {name: AI tutoring, aliases: [intelligent tutoring, knowledge tracing, automated grading, essay scoring]}

systems:
  mlops: {name: MLOps, aliases: [machine learning operations, ML pipeline, feature store], packages: [mlflow, kfp, feast, zenml, metaflow, dvc]}
  ai-hardware: {name: AI accelerator, aliases: [hardware-software co-design, in-memory computing, FPGA, neural processing unit, NPU], packages: [hls4ml, brevitas]}
  energy-efficiency: {name: Energy-efficient AI, aliases: [carbon footprint, inference energy, green AI, energy consumption], packages: [codecarbon, eco2ai]}

science:
  physics-informed: {name: Physics-informed neural network, aliases: [PINN, neural operator, scientific machine learning, Fourier neural operator, PDE solver, surrogate model], packages: [deepxde, neuraloperator, nvidia-physicsnemo]}
  weather-forecasting: {name: Weather forecasting, aliases: [climate model, weather model, data assimilation, precipitation nowcasting], packages: [earth2studio, graphcast, microsoft-aurora]}
  scientific-discovery: {name: Scientific discovery, aliases: [AI scientist, automated research, hypothesis generation, autonomous laboratory]}
  materials: {name: Materials discovery, aliases: [crystal structure prediction, crystal generation, materials informatics, inorganic materials, catalyst discovery], packages: [pymatgen, matminer, matgl, chgnet]}
  protein-structure: {name: Protein structure prediction, aliases: [AlphaFold, protein folding, protein complex prediction, protein structure], packages: [openfold, colabfold, boltz, chai-lab, biotite], models: [esmfold, alphafold]}
  protein-language-models: {name: Protein language model, aliases: [protein representation, ESM-2, ESM2, ESM3, protein function prediction], packages: [fair-esm, esm], models: [esm2, esm3, prot-t5, protbert, progen, ankh]}
  protein-design: {name: Protein design, aliases: [protein engineering, antibody design, inverse folding, de novo protein, binder design, enzyme design], packages: [rfdiffusion, abnumber, pyrosetta], models: [proteinmpnn, ligandmpnn, rfdiffusion]}
  molecule-generation: {name: Molecule generation, aliases: [molecular generation, de novo drug design, molecular design, molecular optimization, SMILES], packages: [rdkit, selfies, molsets, guacamol, reinvent], symbols: [MolFromSmiles]}
  molecular-properties: {name: Molecular property prediction, aliases: [molecular representation, molecular fingerprint, ADMET, QSAR], packages: [deepchem, chemprop, molfeat], symbols: [GetMorganFingerprintAsBitVect], models: [chemberta, molformer, unimol]}
  drug-discovery: {name: Drug discovery, aliases: [virtual screening, drug-target interaction, drug repurposing, hit identification], packages: [pytdc, tdc, deeppurpose]}
  molecular-docking: {name: Molecular docking, aliases: [protein-ligand binding, binding affinity prediction, binding affinity, DiffDock], packages: [vina, posebusters, plip], models: [diffdock, gnina]}
  molecular-dynamics: {name: Molecular dynamics, aliases: [machine learning force field, interatomic potential, machine-learned potential, coarse-grained simulation], packages: [openmm, mdtraj, mdanalysis, mace-torch, torchmd-net, schnetpack, ase, nequip, fairchem-core]}
  retrosynthesis: {name: Retrosynthesis, aliases: [reaction prediction, synthesis planning, chemical reaction], packages: [aizynthfinder, rxnmapper, rdchiral]}
  single-cell: {name: Single-cell analysis, aliases: [single-cell RNA sequencing, scRNA-seq, cell type annotation, single-cell foundation model, single-cell transcriptomics], packages: [scanpy, anndata, scvi-tools, scvi, cellxgene-census, celltypist], models: [geneformer, scgpt]}
  spatial-omics: {name: Spatial transcriptomics, aliases: [spatial omics, spatial proteomics], packages: [squidpy, spatialdata, cell2location]}
  genomics: {name: Genomic language model, aliases: [DNA language model, regulatory genomics, variant effect prediction, gene expression prediction, genomic foundation model], packages: [kipoi, selene-sdk, enformer-pytorch, pysam], models: [nucleotide-transformer, dnabert, hyenadna, evo-1, evo2, enformer, caduceus]}
  rna: {name: RNA structure prediction, aliases: [RNA language model, RNA design, RNA folding, mRNA design], packages: [viennarna], models: [rna-fm, rnabert]}
  perturbation-prediction: {name: Perturbation prediction, aliases: [gene perturbation, virtual cell, gene regulatory network, CRISPR screen], packages: [pertpy, cell-gears, celloracle]}
  mass-spectrometry: {name: Mass spectrometry, aliases: [proteomics, metabolomics, peptide sequencing], packages: [pyteomics, matchms, pyopenms, spectrum-utils]}
  cryo-em: {name: Cryo-EM, aliases: [cryo-electron microscopy, cryo-electron tomography], packages: [cryodrgn, mrcfile]}
  microscopy: {name: Microscopy image analysis, aliases: [cell segmentation, high-content screening, cell painting, bioimage], packages: [cellpose, stardist, napari, micro-sam]}
  clinical-nlp: {name: Clinical NLP, aliases: [electronic health record, EHR, clinical text, medical question answering, clinical decision support, medical LLM], packages: [medspacy, scispacy, ehrapy, pyhealth, medcat], models: [biobert, pubmedbert, clinicalbert, medgemma, biogpt, meditron]}
  biosignals: {name: Biosignal analysis, aliases: [EEG, ECG, brain-computer interface, neural decoding, fMRI], packages: [mne, braindecode, neurokit2, wfdb, nilearn]}
  immunology: {name: Immune repertoire, aliases: [TCR, T-cell receptor, epitope prediction, peptide-MHC, vaccine design], packages: [scirpy, tcrdist3, mhcflurry]}
```

Approve this plan before building? (yes / changes)
