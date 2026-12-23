"""The repo scan of dependency files, configs, JavaScript, TypeScript and READMEs.

Private names in project files hold DRADARCANARY.
"""

import json
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from delta_radar.profile import repo_scan
from delta_radar.profile.repo_scan import Hit, RepoScan, scan_repo
from delta_radar.taxonomy.loader import Taxonomy, Technique, load_taxonomy

CANARY = "DRADAR" + "CANARY"
TAXONOMY = load_taxonomy()
OWN_TERMS = frozenset(
    term
    for t in TAXONOMY.techniques.values()
    for term in (*t.packages, *t.npm, *t.symbols, *t.models)
) | {"README"}

EMBED = "sentence-transformers"
ST = ("text-embeddings", "declared", "sentence-transformers")
FAISS = ("ann-search", "declared", "faiss-cpu")
RERANKERS = ("reranking", "declared", "rerankers")
RERANK = ("reranking", "symbol", "CrossEncoder")
BGE = ("text-embeddings", "model", "bge")
STAGEHAND = "@browserbasehq/stagehand"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    # tmp_path itself is the fake home folder, which the scan refuses.
    project = tmp_path / "project"
    project.mkdir()
    return project


def write(root: Path, name: str, content: str | bytes = "") -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode() if isinstance(content, str) else content)
    return path


def found(scan: RepoScan) -> set[tuple[str, str, str]]:
    return {(hit.slug, hit.kind, hit.term) for hit in scan.hits}


def scanned(root: Path, name: str, content: str | bytes) -> set[tuple[str, str, str]]:
    write(root, name, content)
    return found(scan_repo(root, TAXONOMY))


# --- requirements ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["requirements.txt", "requirements-dev.txt", "requirements/base.txt", "a/b/requirements.txt"],
)
def test_requirements_files_declare_packages(root: Path, name: str):
    content = (
        "\ufeff  Sentence_Transformers[train]>=3 ; python_version > '3'\r\n"
        "faiss-cpu==1.8  # pinned\n"
        f"# rerankers\n-r rerankers\n  --index-url rerankers\n{CANARY}-internal==1\n"
    )
    assert scanned(root, name, content) == {ST, FAISS}


@pytest.mark.parametrize(
    "content",
    [b"\xff\xfe\0\x01", b"\n" * 1_000_000, b" " * 1_000_000, b"a" * 1_000_000,
     b"-" * 1_000_000, b"a." * 500_000, b"===[[[", b""],
)  # fmt: skip
def test_a_broken_requirements_file_is_harmless(root: Path, content: bytes):
    write(root, "requirements.txt", content)
    assert scanned(root, "a.py", "CrossEncoder") == {RERANK}


# --- pyproject.toml and Pipfile -------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        '[project]\ndependencies = ["faiss-cpu>=1"]',
        '[project.optional-dependencies]\nextra = ["faiss-cpu[x]"]',
        '[dependency-groups]\ndev = [{include-group = "x"}, "faiss-cpu"]',
        '[tool.poetry.dependencies]\npython = "^3.11"\nfaiss-cpu = "^1"',
        '[tool.poetry.group.ml.dependencies]\nfaiss-cpu = {version = "1", extras = ["rerankers"]}',
        '[packages]\n"faiss-cpu" = "*"',
    ],
)
@pytest.mark.parametrize("name", ["pyproject.toml", "Pipfile"])
def test_toml_dependency_files(root: Path, name: str, content: str):
    assert scanned(root, name, content) == {FAISS}


def test_only_names_of_dependencies_are_read_from_pyproject(root: Path):
    content = '[project]\nname = "rerankers"\n[tool.x]\nCrossEncoder = "BAAI/bge-m3"'
    assert scanned(root, "pyproject.toml", content) == set()


@pytest.mark.parametrize(
    "content",
    [
        'dependencies = ["faiss-cpu"',  # not TOML
        "project = 1\ntool = []\npackages = 'faiss-cpu'\ndependency-groups = 2",
        "[project]\ndependencies = 'faiss-cpu'\noptional-dependencies = ['faiss-cpu']",
        "[project]\ndependencies = [1, 2.5, true, ['faiss-cpu'], {faiss-cpu = 1}, '']",
        "[project.optional-dependencies]\nx = 'faiss-cpu'\ny = 3",
        "[tool]\npoetry = 'x'",
        "[tool.poetry]\ndependencies = ['faiss-cpu']\ngroup = ['x']",
        "[tool.poetry.group]\nx = 1",
        "packages = [{include = 'faiss-cpu'}]",
        "a = " + "[" * 50_000,
        "a = " + "{a=" * 15_000,
        "a." * 30_000 + "a = 1",
        "[" + "a." * 30_000 + "a]",
        "a = " + "9" * 60_000,
        "a = 2020-99-99",
        "[[a]]\n" * 9_000,
        "",
    ],
)
@pytest.mark.parametrize("name", ["pyproject.toml", "Pipfile"])
def test_a_broken_or_odd_toml_file_is_skipped(root: Path, name: str, content: str):
    write(root, name, content)
    assert scanned(root, "a.py", "CrossEncoder") == {RERANK}


def test_a_toml_dependency_file_over_64_kb_is_skipped(root: Path):
    # tomllib takes quadratic time on long dotted keys, so it gets little to work on.
    content = '[project]\ndependencies = ["faiss-cpu"]\n'
    padding = "#" * (64 * 1024 - len(content))
    assert scanned(root, "pyproject.toml", content + padding) == {FAISS}
    assert scanned(root, "pyproject.toml", content + padding + "#") == set()


@pytest.mark.parametrize("line", ["a{} = 1", "[a{}]", "[[a{}]]", "x = {{ a{} = 1 }}"])
def test_a_line_with_more_than_1_000_dots_is_not_given_to_tomllib(
    root: Path, line: str, monkeypatch: pytest.MonkeyPatch
):
    content = '[project]\ndependencies = ["faiss-cpu"]\n'
    # Newer Pythons cap a key at 1,000 parts themselves, so watch what reaches the parser.
    assert scanned(root, "pyproject.toml", content + line.format(".a" * 900)) == {FAISS}

    parsed: list[str] = []
    monkeypatch.setattr(repo_scan.tomllib, "loads", parsed.append)
    assert scanned(root, "pyproject.toml", content + line.format(".a" * 1_001)) == set()
    assert parsed == []


# --- environment.yml ------------------------------------------------------------------


@pytest.mark.parametrize("name", ["environment.yml", "environment.yaml"])
def test_environment_files(root: Path, name: str):
    content = (
        "channels: [conda-forge]\nx: &a !custom {{ y }}\ndependencies:\n"
        f"  - conda-forge::faiss-cpu=1.8\n  - {CANARY}\n  - pip:\n    - rerankers>=0.5\n"
    )
    assert scanned(root, name, content) == {FAISS, RERANKERS}


def test_an_environment_file_is_read_only_as_list_lines(root: Path):
    content = "name: rerankers\nCrossEncoder: BAAI/bge-m3\n"
    assert scanned(root, "environment.yml", content) == set()


@pytest.mark.parametrize(
    "content",
    [b"\xff\xfe\0", b"- " * 500_000, b"-" + b" " * 900_000 + b"!", b"\n" * 1_000_000,
     b"- " + b"a" * 900_000 + b":", b"- " + b"a." * 400_000 + b"::", b"[[[{{{"],
)  # fmt: skip
def test_a_broken_environment_file_is_harmless(root: Path, content: bytes):
    write(root, "environment.yml", content)
    assert scanned(root, "a.py", "CrossEncoder") == {RERANK}


# --- package.json ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "key", ["dependencies", "devDependencies", "peerDependencies", "optionalDependencies"]
)
def test_package_json_keys_are_npm_packages(root: Path, key: str):
    content = json.dumps({key: {STAGEHAND: "^1", f"@{CANARY}/x": "1"}})
    assert scanned(root, "package.json", content) == {("gui-agents", "declared", STAGEHAND)}


def test_only_dependency_keys_are_read_from_package_json(root: Path):
    content = json.dumps({"name": "llamaindex", "scripts": {"llamaindex": "CrossEncoder"}})
    assert scanned(root, "package.json", content) == set()


@pytest.mark.parametrize(
    "content",
    ["{", "[]", "null", '"llamaindex"', '{"dependencies": ["llamaindex"]}',
     '{"dependencies": "llamaindex", "devDependencies": 5}', "[" * 200_000,
     '{"dependencies":' * 100_000, '{"a": ' + "9" * 100_000 + "}", b"\xff\xfe\x00\xd8", ""],
)  # fmt: skip
def test_a_broken_package_json_is_skipped(root: Path, content: str | bytes):
    write(root, "package.json", content)
    assert scanned(root, "a.py", "CrossEncoder") == {RERANK}


# --- JavaScript and TypeScript --------------------------------------------------------


@pytest.mark.parametrize("suffix", [".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"])
def test_every_javascript_suffix_is_read(root: Path, suffix: str):
    content = 'import { x } from "llamaindex";'
    assert scanned(root, f"a{suffix}", content) == {("rag", "import", "llamaindex")}


@pytest.mark.parametrize(
    "source",
    ['import x from "PKG"', "import x from'PKG'", 'export * from "PKG"', 'import "PKG"',
     "import('PKG')", 'await import ( "PKG" )', 'const x = require("PKG")', "require ('PKG')",
     'import {\n a,\n b,\n} from\n  "PKG"', 'from "PKG/sub/path.js"'],
)  # fmt: skip
@pytest.mark.parametrize("package", ["llamaindex", STAGEHAND])
def test_the_ways_to_import_a_package(root: Path, source: str, package: str):
    hits = scanned(root, "a.ts", source.replace("PKG", package))
    assert {hit for hit in hits if hit[1] == "import"} == {
        ("rag" if package == "llamaindex" else "gui-agents", "import", package)
    }


@pytest.mark.parametrize(
    "source",
    ['import x from "./llamaindex"', 'require("../llamaindex")', 'import "/llamaindex"',
     'x = "llamaindex"', 'Array.from(llamaindex)', 'import x from "llamaindexer"',
     'import x from "@browserbasehq"', 'platform "llamaindex"', 'import x from llamaindex'],
)  # fmt: skip
def test_what_is_not_a_package_import(root: Path, source: str):
    assert not [hit for hit in scanned(root, "a.js", source) if hit[1] == "import"]


def test_javascript_words_are_symbols(root: Path):
    content = f"const m = new CrossEncoder({CANARY}); load('BAAI/bge-m3')"
    # Symbols only: the plan gives JavaScript no model names.
    assert scanned(root, "a.js", content) == {RERANK}


@pytest.mark.parametrize(
    "content",
    [b"\xff\xfe\0(((", b"import " + b" " * 900_000, b"from " * 150_000, b'from "' * 150_000,
     b"require(" + b" " * 900_000 + b"x", b'import "' + b"a" * 900_000, b"a" * 900_000],
)  # fmt: skip
def test_broken_javascript_is_harmless(root: Path, content: bytes):
    write(root, "a.js", content)
    assert scanned(root, "a.py", "CrossEncoder") == {RERANK}


# --- other configs --------------------------------------------------------------------


@pytest.mark.parametrize("name", ["a.yaml", "a.yml", "a.toml", "a.json", "a.cfg", "a.ini"])
def test_config_words_are_symbols_and_model_names(root: Path, name: str):
    content = f"a: &x !Custom {{{{ CrossEncoder }}}}\nmodel: BAAI/bge-m3\n{CANARY}: *x\n"
    assert scanned(root, name, content) == {RERANK, BGE}


def test_a_config_word_is_a_model_name_under_the_python_rule(root: Path):
    # No digit, hyphen or slash; too long; starting with a dot.
    content = f"a: colbert\nb: bge-{'a' * 200}\nc: ./.bge-\n"
    assert scanned(root, "a.yaml", content) == set()


@pytest.mark.parametrize(
    "content",
    [b"\xff\xfe\0: [", b"a: " + b"[" * 60_000, b"a" * 65_536, b"-" * 65_536, b"/" * 65_536],
)  # fmt: skip
def test_a_broken_config_is_harmless(root: Path, content: bytes):
    write(root, "a.yaml", content)
    assert scanned(root, "a.py", "CrossEncoder") == {RERANK}


def test_a_large_json_data_file_is_skipped(root: Path):
    row = json.dumps({"model": "BAAI/bge-m3"})
    write(root, "data.json", row + " " * (64 * 1024 - len(row)))
    scan = scan_repo(root, TAXONOMY)
    assert (scan.files, found(scan)) == (1, {BGE})
    write(root, "data.json", row + " " * (64 * 1024 - len(row) + 1))
    scan = scan_repo(root, TAXONOMY)
    assert (scan.files, scan.hits) == (0, ())


# --- README ---------------------------------------------------------------------------

ABOUT = ("reranking", "readme", "README")


@pytest.mark.parametrize("name", ["README", "README.md", "README.rst", "README.txt"])
def test_the_readme_in_the_root_is_read_as_text(root: Path, name: str):
    assert scanned(root, name, f"# {CANARY}\nWe use a cross-encoder.") == {ABOUT}


def test_a_readme_further_down_is_not_read(root: Path):
    assert scanned(root, "docs/README.md", "cross-encoder") == set()


@pytest.mark.parametrize(
    "content",
    [
        "```\ncross-encoder\n```",
        "  ~~~python\ncross-encoder\n  ~~~",
        "````md\n```\ncross-encoder\n```\n````",
        "```\ncross-encoder",  # never closed
        "```\n~~~\ncross-encoder\n```",
        '<img alt="cross-encoder"\n src="x">',
        "<!-- cross-encoder -->",
        '<a href="/cross-encoder">x</a>',
    ],
)
def test_code_blocks_and_html_tags_in_a_readme_are_left_out(root: Path, content: str):
    assert scanned(root, "README.md", content) == set()


@pytest.mark.parametrize(
    "content",
    [
        "```\nx\n```\ncross-encoder",
        "``` inline ``` then\ncross-encoder",  # not a fence
        "a < b, a cross-encoder > c",  # not a tag
        "<p>cross-encoder</p>",
    ],
)
def test_text_around_code_and_tags_is_kept(root: Path, content: str):
    assert scanned(root, "README.md", content) == {ABOUT}


def test_only_the_first_20_000_characters_of_a_readme_count(root: Path):
    word = "cross-encoder"
    assert scanned(root, "README.md", "\u00e9 " * 9_990 + word) == {ABOUT}
    assert scanned(root, "README.md", "\u00e9 " * 10_000 + word) == set()


@pytest.mark.parametrize(
    "content",
    [b"\xff\xfe\0\x01", b"<" * 900_000, b"<a" * 400_000, b"`" * 900_000,
     b" " * 900_000 + b"x", b"\n" * 900_000, ("\ufdfa" * 100_000).encode()],
)  # fmt: skip
def test_a_broken_readme_is_harmless(root: Path, content: bytes):
    write(root, "README.md", content)
    assert scanned(root, "a.py", "CrossEncoder") == {RERANK}


# --- together -------------------------------------------------------------------------


def test_code_and_requirements_give_one_technique(root: Path):
    write(root, "a.py", "import sentence_transformers")
    write(root, "requirements.txt", "sentence-transformers[train]>=3")
    write(root, "b/requirements.txt", "sentence_transformers")
    scan = scan_repo(root, TAXONOMY)
    assert scan.hits == (
        Hit(slug="text-embeddings", kind="declared", term=EMBED, files=2),
        Hit(slug="text-embeddings", kind="import", term=EMBED, files=1),
    )
    assert scan.files == 3


def test_an_npm_name_never_matches_a_pypi_name(root: Path):
    taxonomy = Taxonomy(
        [Technique(slug="x", name="X", group="g", packages=("onlypypi",), npm=("onlynpm",))]
    )
    write(root, "requirements.txt", "onlynpm")
    write(root, "pyproject.toml", '[project]\ndependencies = ["onlynpm"]')
    write(root, "environment.yml", "- onlynpm")
    write(root, "a.py", "import onlynpm")
    write(root, "package.json", '{"dependencies": {"onlypypi": "1"}}')
    write(root, "a.js", 'require("onlypypi")')
    assert scan_repo(root, taxonomy).hits == ()


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("requirements.txt", "Sentence-Transformers>=3"),
        ("pyproject.toml", '[project]\ndependencies = ["sentence.transformers"]'),
        ("Pipfile", '[packages]\nsentence_transformers = "*"'),
        ("environment.yaml", "- pip:\n  - sentence-transformers"),
        ("deep/down/requirements/ml.txt", "sentence-transformers"),
    ],
)
@pytest.mark.parametrize(
    "source", ["import sentence_transformers", "import sentence_transformers;("]
)
def test_a_declared_package_is_counted_beside_a_local_file(
    root: Path, name: str, content: str, source: str
):
    write(root, "sentence_transformers.py")
    write(root, "main.py", source)
    imported = ("text-embeddings", "import", EMBED)
    assert imported not in found(scan_repo(root, TAXONOMY))
    write(root, name, content)
    assert imported in found(scan_repo(root, TAXONOMY))


def test_package_json_does_not_declare_python_packages(root: Path):
    write(root, "sentence_transformers.py")
    write(root, "main.py", "import sentence_transformers")
    write(root, "package.json", '{"dependencies": {"sentence-transformers": "1"}}')
    assert found(scan_repo(root, TAXONOMY)) == set()


# --- only our own terms come out, whatever is in the files ----------------------------

NAMES = [
    "requirements.txt", "pyproject.toml", "Pipfile", "environment.yml", "package.json",
    "a.ts", "a.yaml", "a.json", "README.md",
]  # fmt: skip


@settings(deadline=None, max_examples=75)
@given(st.sampled_from(NAMES), st.binary(max_size=300))
def test_random_bytes_never_raise(name: str, content: bytes):
    with tempfile.TemporaryDirectory() as folder:
        write(Path(folder), name, content)
        scan_repo(Path(folder), TAXONOMY)


toml_like = st.lists(
    st.sampled_from(
        ["[", "]", "[[", "]]", "{", "}", "=", ".", ",", "\n", " ", '"', "'", "a", "1", "-", ":",
         "project", "dependencies", "optional-dependencies", "dependency-groups", "tool",
         "poetry", "group", "packages", "true", "inf", "1979-05-27", '"""', "#", "\\"]
    ),
    max_size=40,
).map("".join)  # fmt: skip


@settings(deadline=None, max_examples=150)
@given(toml_like)
def test_any_toml_like_text_never_raises(content: str):
    with tempfile.TemporaryDirectory() as folder:
        write(Path(folder), "pyproject.toml", content)
        scan_repo(Path(folder), TAXONOMY)


names = st.one_of(
    st.from_regex(r"[A-Za-z][A-Za-z0-9_-]{0,20}", fullmatch=True),
    st.sampled_from(sorted(OWN_TERMS)),
    st.sampled_from(["bge", "faiss", "CrossEncoder", "llamaindex", "@openai/agents"]).map(
        lambda term: f"{term}-{CANARY}"
    ),
)


@settings(deadline=None, max_examples=100)
@given(st.lists(names, min_size=3, max_size=3))
def test_every_string_from_these_files_is_our_own(three: list[str]):
    a, b, c = three
    files = {
        "requirements.txt": f"{a}\n{b}>={c}",
        "pyproject.toml": f"[project]\ndependencies = {json.dumps([a, b])}",
        "Pipfile": f"[packages]\n{json.dumps(c)} = '*'",
        "environment.yml": f"- {a}::{b}\n- {c}",
        "package.json": json.dumps({"dependencies": {a: b, c: "1"}}),
        "a.ts": f"import {{ {a} }} from '{b}'; require('@{c}/{a}')",
        "a.yaml": f"{a}: bge-{b}-1\n{c}: {a}/{b}",
        "README.md": f"# {a}\n{b} and {c} with a cross-encoder",
    }
    with tempfile.TemporaryDirectory() as folder:
        for name, content in files.items():
            write(Path(folder), f"{name}" if name != "a.yaml" else f"{c}/{name}", content)
        scan = scan_repo(Path(folder), TAXONOMY)
    assert {hit.term for hit in scan.hits} <= OWN_TERMS
    assert {hit.slug for hit in scan.hits} <= TAXONOMY.techniques.keys()
    assert CANARY not in scan.model_dump_json()
