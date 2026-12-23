"""The repo scan: a safe walk over an untrusted folder that only ever returns our own terms.

Private names in project files hold DRADARCANARY.
"""

import builtins
import json
import os
import tempfile
import warnings
from pathlib import Path

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from delta_radar.profile import repo_scan
from delta_radar.profile.repo_scan import (
    AI_APP_DIRS,
    Hit,
    RepoScan,
    ScanError,
    project_files,
    scan_repo,
)
from delta_radar.taxonomy.loader import Taxonomy, Technique, load_taxonomy

CANARY = "DRADAR" + "CANARY"
TAXONOMY = load_taxonomy()
OWN_TERMS = frozenset(
    term
    for t in TAXONOMY.techniques.values()
    for term in (*t.packages, *t.npm, *t.symbols, *t.models)
) | {"README"}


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


def listed(root: Path) -> list[str]:
    files, _ = project_files(root)
    return [path.relative_to(root).as_posix() for path in files]


def refusals(path: Path) -> list[str]:
    """What scan_repo and project_files each say when they refuse a folder."""
    said = []
    for scan in (lambda: scan_repo(path, TAXONOMY), lambda: project_files(path)):
        with pytest.raises(ScanError) as caught:
            scan()
        said.append(str(caught.value))
    return said


def notebook(*sources: object, cell_type: str = "code") -> str:
    cells = [{"cell_type": cell_type, "source": source} for source in sources]
    return json.dumps({"cells": cells, "metadata": {}, "nbformat": 4, "nbformat_minor": 5})


RERANK = ("reranking", "symbol", "CrossEncoder")
EMBED = ("text-embeddings", "import", "sentence-transformers")


# --- what Python gives ----------------------------------------------------------------


@pytest.mark.parametrize(
    "source",
    ["import sentence_transformers", "import sentence_transformers.util as u",
     "from sentence_transformers import util", "from Sentence_Transformers.util import x"],
)  # fmt: skip
def test_the_first_part_of_an_import_is_a_package(root: Path, source: str):
    write(root, "a.py", source)
    assert EMBED in found(scan_repo(root, TAXONOMY))


@pytest.mark.parametrize(
    "source",
    ["from . import sentence_transformers", "from .sentence_transformers import x",
     "from ..sentence_transformers.y import x"],
)  # fmt: skip
def test_a_relative_import_is_not_a_package(root: Path, source: str):
    write(root, "a.py", source)
    assert EMBED not in found(scan_repo(root, TAXONOMY))


@pytest.mark.parametrize(
    "source",
    ["import x.CrossEncoder", "from x.CrossEncoder import y", "from x import CrossEncoder",
     "from . import CrossEncoder", "CrossEncoder()", "x.CrossEncoder", "f(CrossEncoder=1)",
     "class CrossEncoder: pass", "def CrossEncoder(): pass", "async def CrossEncoder(): pass"],
)  # fmt: skip
def test_names_are_symbols(root: Path, source: str):
    write(root, "a.py", source)
    assert RERANK in found(scan_repo(root, TAXONOMY))


def test_a_text_constant_can_be_a_model_name(root: Path):
    write(root, "a.py", f"load('BAAI/bge-reranker-{CANARY}-v2')")
    assert found(scan_repo(root, TAXONOMY)) == {("reranking", "model", "bge-reranker")}


@pytest.mark.parametrize(
    "source",
    ["x = 'colbert'",  # no digit, hyphen or slash
     "x = 'we use bge-m3 here'", "x = b'BAAI/bge-m3'", "# BAAI/bge-m3", f"x = 'bge-{'a' * 200}'"],
)  # fmt: skip
def test_other_text_is_not_a_model_name(root: Path, source: str):
    write(root, "a.py", source)
    assert scan_repo(root, TAXONOMY).hits == ()


def test_files_counts_files_not_occurrences(root: Path):
    write(root, "a.py", "CrossEncoder\nCrossEncoder\nCrossEncoder")
    write(root, "b/c.py", "CrossEncoder")
    scan = scan_repo(root, TAXONOMY)
    assert scan.hits == (Hit(slug="reranking", kind="symbol", term="CrossEncoder", files=2),)
    assert (scan.files, scan.complete) == (2, True)


@pytest.mark.parametrize("local", ["sentence_transformers.py", "src/sentence_transformers/a.py"])
def test_a_local_file_or_folder_is_not_a_package(root: Path, local: str):
    write(root, local)
    write(root, "main.py", "import sentence_transformers")
    assert EMBED not in found(scan_repo(root, TAXONOMY))


def test_a_local_evaluate_py_stops_only_the_import(root: Path):
    # The shipped list has no "evaluate" package, so this one does.
    taxonomy = Taxonomy(
        [
            Technique(
                slug="evals", name="Evals", group="g", packages=("evaluate",), symbols=("load",)
            )
        ]
    )
    write(root, "main.py", "import evaluate\nevaluate.load()")
    assert found(scan_repo(root, taxonomy)) == {
        ("evals", "import", "evaluate"),
        ("evals", "symbol", "load"),
    }
    write(root, "evaluate.py")
    assert found(scan_repo(root, taxonomy)) == {("evals", "symbol", "load")}


@pytest.mark.parametrize("broken", ["def (:", "x = (" * 500, "-" * 200_000 + "1", "a\0b"])
def test_code_the_parser_refuses_is_read_by_line(root: Path, broken: str):
    write(
        root,
        "a.py",
        f"import os, sentence_transformers as s  # x\nfrom faiss.x import y\n{broken}\n"
        "from .vllm import z\nm = CrossEncoder\n",
    )
    hits = found(scan_repo(root, TAXONOMY))
    assert {EMBED, RERANK} <= hits
    assert any(term == "faiss" and kind == "import" for _, kind, term in hits)
    assert not any(term == "vllm" and kind == "import" for _, kind, term in hits)


@pytest.mark.parametrize("error", [SyntaxError, ValueError, RecursionError, MemoryError])
def test_each_parser_error_falls_back(
    root: Path, error: type[Exception], monkeypatch: pytest.MonkeyPatch
):
    def fail(*args: object, **kwargs: object) -> None:
        raise error

    monkeypatch.setattr(repo_scan.ast, "parse", fail)
    write(root, "a.py", "import sentence_transformers")
    assert EMBED in found(scan_repo(root, TAXONOMY))


def test_parser_warnings_are_silenced(root: Path):
    write(root, "a.py", "x = '\\d'\nCrossEncoder is 1")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert RERANK in found(scan_repo(root, TAXONOMY))


def test_the_scanned_code_is_never_run(root: Path, tmp_path: Path):
    marker = tmp_path / "ran"
    code = f"open({str(marker)!r}, 'w').close()\n"
    write(root, "a.py", code)
    write(root, "setup.py", code)
    write(root, "n.ipynb", notebook(code, f"!touch {marker}"))
    scan_repo(root, TAXONOMY)
    assert not marker.exists()


# --- notebooks ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "source",
    ["import sentence_transformers\n", ["import os\n", "import sentence_transformers\n"]],
)
def test_a_notebook_source_is_text_or_a_list(root: Path, source: object):
    write(root, "n.ipynb", notebook(source))
    assert EMBED in found(scan_repo(root, TAXONOMY))


def test_notebook_magics_are_dropped_and_each_cell_is_parsed_alone(root: Path):
    write(
        root,
        "n.ipynb",
        notebook("%load_ext x\n!pip install y\nm = 'BAAI/bge-m3'", "def (:", "x = 'e5-large-v2'"),
    )
    # A constant is only a model name when its cell parses, so magics did not break the first.
    assert found(scan_repo(root, TAXONOMY)) == {
        ("text-embeddings", "model", "bge"),
        ("text-embeddings", "model", "e5-large"),
    }


def test_only_code_cells_are_read(root: Path):
    write(root, "n.ipynb", notebook("import sentence_transformers", cell_type="markdown"))
    assert scan_repo(root, TAXONOMY).hits == ()


@pytest.mark.parametrize(
    "content",
    ["", "{", "[]", "1", '"cells"', "null", '{"cells": 1}', '{"cells": [1, null, []]}',
     '{"cells": [{"cell_type": "code"}]}', '{"cells": [{"cell_type": "code", "source": 3}]}',
     '{"cells": [{"cell_type": "code", "source": ["import faiss", 3]}]}',
     '{"cells": [{"cell_type": "code", "source": "\\ud800"}]}',
     "[" * 100_000, '{"cells":' * 100_000, "1" * 10_000, b"\xff\xfe\x00\xd8"],
)  # fmt: skip
def test_a_hostile_notebook_is_skipped(root: Path, content: str | bytes):
    write(root, "n.ipynb", content)
    write(root, "a.py", "CrossEncoder")
    assert found(scan_repo(root, TAXONOMY)) == {RERANK}


# --- hostile Python -------------------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [b"\0" * 1000, b"\xff\xfe\xfa\n", b"# coding: nope\nx", b"# coding: rot13\nx",
     b"# coding: undefined\nx", b"# coding: idna\n\xff.", b"# coding: utf-16\nx",
     b"(" * 100_000, b"[" * 100_000, b"-" * 500_000 + b"1", b"a+" * 400_000 + b"a",
     b"a." * 400_000 + b"a", b"if x:\n pass\n" + b"elif x:\n pass\n" * 20_000,
     b"x = " + b"9" * 100_000, b" " * 500_000 + b"x\0"],
)  # fmt: skip
def test_hostile_python_never_raises(root: Path, content: bytes):
    write(root, "a.py", content)
    assert scan_repo(root, TAXONOMY).files == 1


@settings(deadline=None, max_examples=75)
@given(st.binary(max_size=300))
@example(b"# coding: raw_unicode_escape\nx = '\\ud800'")
def test_random_bytes_never_raise(content: bytes):
    with tempfile.TemporaryDirectory() as folder:
        write(Path(folder), "a.py", content)
        write(Path(folder), "n.ipynb", content)
        write(Path(folder), "m.ipynb", notebook(content.decode("latin-1")))
        scan_repo(Path(folder), TAXONOMY)


json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=20),
    lambda inner: (
        st.lists(inner, max_size=4)
        | st.dictionaries(st.sampled_from(["cells", "cell_type", "source", "x"]), inner, max_size=4)
    ),
    max_leaves=20,
)


@settings(deadline=None, max_examples=100)
@given(json_values)
def test_any_json_as_a_notebook_never_raises(value: object):
    with tempfile.TemporaryDirectory() as folder:
        write(Path(folder), "n.ipynb", json.dumps(value))
        scan_repo(Path(folder), TAXONOMY)


# --- only our own terms come out ------------------------------------------------------


identifiers = st.one_of(
    st.from_regex(r"[A-Za-z_][A-Za-z0-9_]{0,20}", fullmatch=True),
    st.sampled_from(sorted(term for term in OWN_TERMS if term.isidentifier())),
    st.sampled_from(["bge", "e5", "sentence_transformers", "CrossEncoder"]).map(
        lambda term: f"{term}_{CANARY}"
    ),
)


@settings(deadline=None, max_examples=150)
@given(st.lists(identifiers, min_size=6, max_size=6))
def test_every_string_in_a_scan_is_our_own(names: list[str]):
    a, b, c, d, e, f = names
    source = (
        f"import {a}.{b}\nfrom {c} import {d}\nclass {e}: pass\n{f}.{a}({b}='{c}/{d}')\n"
        f"x = 'bge-{e}-1'\n"
    )
    with tempfile.TemporaryDirectory() as folder:
        write(Path(folder), f"{e}_dir/{f}.py", source)
        write(Path(folder), "broken.py", source + "def (:")
        write(Path(folder), "n.ipynb", notebook(source))
        scan = scan_repo(Path(folder), TAXONOMY)
    assert {hit.term for hit in scan.hits} <= OWN_TERMS
    assert {hit.slug for hit in scan.hits} <= TAXONOMY.techniques.keys()
    assert CANARY not in scan.model_dump_json()


# --- which files are read -------------------------------------------------------------


def test_the_types_that_are_read(root: Path):
    wanted = [
        "Pipfile", "README", "README.md", "README.rst", "README.txt", "a.cfg", "a.cjs", "a.ini",
        "a.ipynb", "a.js", "a.json", "a.jsx", "a.mjs", "a.py", "a.toml", "a.ts", "a.tsx",
        "a.yaml", "a.yml", "requirements-dev.txt", "requirements.txt", "requirements/base.txt",
    ]  # fmt: skip
    for name in [*wanted, "a.md", "a.txt", "a.csv", "a.pyc", "docs/README.md", "Makefile"]:
        write(root, name)
    assert sorted(listed(root)) == wanted


@pytest.mark.parametrize(
    "folder",
    [*sorted(AI_APP_DIRS), ".git", ".venv", ".anything", "node_modules", "__pycache__",
     "site-packages", "venv", "env", "build", "dist", "target", "vendor", "third_party",
     "external", "wandb", "mlruns", "tests", "test", "secrets", "My-Credentials", "passwords",
     "private"],
)  # fmt: skip
def test_skipped_folders(root: Path, folder: str):
    write(root, f"{folder}/a.py", "CrossEncoder")
    write(root, f"src/{folder}/a.py", "CrossEncoder")
    assert listed(root) == []


@pytest.mark.parametrize(
    "name",
    [".env", ".hidden.py", "test_a.py", "a.d.ts", "a.min.js", "a.lock", "package-lock.json",
     "pnpm-lock.yaml", "SECRETS.yaml", "credentials.json", "passwd.py", "my_private.toml",
     "mcp.json", "claude_desktop_config.json"],
)  # fmt: skip
def test_skipped_files(root: Path, name: str):
    write(root, name, "CrossEncoder")
    assert listed(root) == []


def test_a_virtual_environment_under_any_name_is_skipped(root: Path):
    write(root, "myenv/pyvenv.cfg")
    write(root, "myenv/lib/a.py", "CrossEncoder")
    assert listed(root) == []


def test_links_are_not_followed(root: Path, tmp_path: Path):
    outside = tmp_path / "outside"
    write(outside, "a.py", "CrossEncoder")
    (root / "folder").symlink_to(outside, target_is_directory=True)
    (root / "file.py").symlink_to(outside / "a.py")
    (root / "gone.py").symlink_to(outside / "nothing.py")
    (root / "loop").symlink_to(root, target_is_directory=True)
    write(root, "real/b.py")
    assert listed(root) == ["real/b.py"]
    assert scan_repo(root, TAXONOMY).hits == ()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_special_files_are_never_waited_on(root: Path):
    os.mkfifo(root / "a.py")
    os.mkfifo(root / "n.ipynb")
    assert listed(root) == []
    # Even if a file is swapped for a pipe or a link after the walk.
    assert repo_scan._read(root / "a.py", 10) is None
    write(root, "b.py", "x")
    (root / "link.py").symlink_to(root / "b.py")
    assert repo_scan._read(root / "link.py", 10) is None
    assert repo_scan._read(root, 10) is None
    assert repo_scan._read(root / "b.py", 10) == b"x"


def test_nothing_in_ai_app_folders_git_or_env_is_touched(
    root: Path, monkeypatch: pytest.MonkeyPatch
):
    hidden = [f"{folder}/a.py" for folder in [*AI_APP_DIRS, ".git"]]
    for name in [*hidden, *(f"src/{name}" for name in hidden), ".env", "src/.env"]:
        write(root, name, CANARY)
    write(root, "src/a.py", "CrossEncoder")
    touched: list[str] = []

    def spy(real):
        def call(path, *args, **kwargs):
            touched.append(os.fspath(path))
            return real(path, *args, **kwargs)

        return call

    with monkeypatch.context() as patch:
        patch.setattr(os, "scandir", spy(os.scandir))
        patch.setattr(os, "open", spy(os.open))
        patch.setattr(builtins, "open", spy(builtins.open))
        scan_repo(root, TAXONOMY)

    assert str(root.resolve() / "src") in touched
    assert str(root.resolve() / "src/a.py") in touched
    banned = AI_APP_DIRS | {".git", ".env"}
    assert not [path for path in touched if banned & set(Path(path).parts)]


# --- limits and refusals --------------------------------------------------------------


@pytest.mark.parametrize(("name", "limit"), [("a.py", 1_000_000), ("n.ipynb", 5_000_000)])
def test_a_file_that_is_too_large_is_skipped(root: Path, name: str, limit: int):
    text = "CrossEncoder" if name == "a.py" else notebook("CrossEncoder")
    write(root, name, text + " " * (limit - len(text)))
    assert found(scan_repo(root, TAXONOMY)) == {RERANK}
    write(root, name, text + " " * (limit - len(text) + 1))
    scan = scan_repo(root, TAXONOMY)
    assert (scan.files, scan.hits) == (0, ())


def test_an_unreadable_file_is_skipped(root: Path):
    path = write(root, "a.py", "CrossEncoder")
    path.chmod(0)
    try:
        assert scan_repo(root, TAXONOMY).hits == ()
    finally:
        path.chmod(0o600)


def test_the_file_limit_keeps_the_shallowest(root: Path, monkeypatch: pytest.MonkeyPatch):
    for name in ["b.py", "a/z.py", "a/y/x.py", "c.py", "a.csv"]:
        write(root, name)
    monkeypatch.setattr(repo_scan, "_MAX_FILES", 4)
    assert project_files(root)[1] is True
    monkeypatch.setattr(repo_scan, "_MAX_FILES", 3)
    assert listed(root) == ["b.py", "c.py", "a/z.py"]
    assert project_files(root)[1] is False
    assert scan_repo(root, TAXONOMY).complete is False


def test_the_entry_limit_stops_the_walk(root: Path, monkeypatch: pytest.MonkeyPatch):
    for i in range(6):
        write(root, f"{i}.csv")
    write(root, "d/a.py")
    monkeypatch.setattr(repo_scan, "_MAX_ENTRIES", 8)
    assert project_files(root) == ([root / "d/a.py"], True)
    monkeypatch.setattr(repo_scan, "_MAX_ENTRIES", 7)
    assert project_files(root) == ([], False)


def test_a_very_deep_tree_does_not_crash(root: Path):
    folder = root
    try:
        for _ in range(1100):
            folder /= "d"
            folder.mkdir()
    except OSError:  # the system's path limit came first
        pass
    write(root, "a.py", "CrossEncoder")
    assert RERANK in found(scan_repo(root, TAXONOMY))


def test_a_walk_that_recurses_too_deep_is_incomplete(root: Path, monkeypatch: pytest.MonkeyPatch):
    # os.walk calls itself once per level up to Python 3.11.
    def walk(*args: object, **kwargs: object):
        yield str(root), [], ["a.py"]
        raise RecursionError

    write(root, "a.py")
    monkeypatch.setattr(repo_scan.os, "walk", walk)
    assert project_files(root) == ([root / "a.py"], False)


@pytest.mark.parametrize("above", [0, 1, 2])
def test_the_home_folder_and_everything_above_it_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, above: int
):
    home = tmp_path / "users" / "me"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    folder = [home, *home.parents][above]
    link = home / "link"
    link.symlink_to(folder, target_is_directory=True)
    for path in (folder, link):
        assert refusals(path) == ["Run this inside a project folder, not your home folder."] * 2


def test_a_missing_folder_is_an_error(tmp_path: Path):
    with pytest.raises(ScanError) as caught:
        scan_repo(tmp_path / CANARY, TAXONOMY)
    assert CANARY not in str(caught.value)


def test_a_link_loop_as_the_folder_is_an_error(tmp_path: Path):
    (tmp_path / "a").symlink_to(tmp_path / "b")
    (tmp_path / "b").symlink_to(tmp_path / "a")
    with pytest.raises(ScanError):
        scan_repo(tmp_path / "a", TAXONOMY)


# --- AI-app folders as the folder to scan ---------------------------------------------

AI_REFUSED = ["This is an AI app's folder. Run this inside a project folder."] * 2


@pytest.mark.parametrize("app", sorted(AI_APP_DIRS))
def test_an_ai_app_folder_in_home_is_refused(tmp_path: Path, app: str):
    write(tmp_path, f"{app}/skills/x/a.py", "CrossEncoder")
    (tmp_path / "link").symlink_to(tmp_path / app / "skills", target_is_directory=True)
    for path in (app, f"{app}/skills", f"{app}/skills/x", "link", "link/x"):
        assert refusals(tmp_path / path) == AI_REFUSED


def test_an_ai_app_folder_that_is_itself_a_link_is_refused(tmp_path: Path):
    write(tmp_path, "dotfiles/codex/skills/a.py")
    (tmp_path / ".codex").symlink_to(tmp_path / "dotfiles/codex", target_is_directory=True)
    for path in (".codex", ".codex/skills", "dotfiles/codex", "dotfiles/codex/skills"):
        assert refusals(tmp_path / path) == AI_REFUSED
    write(tmp_path, "dotfiles/other/a.py")
    assert project_files(tmp_path / "dotfiles/other")[1] is True


@pytest.mark.parametrize("name", [".claude", ".Claude", ".CODEX"])
def test_a_folder_named_like_an_ai_app_is_refused_anywhere(root: Path, name: str):
    write(root, f"{name}/a.py", "CrossEncoder")
    assert refusals(root / name) == AI_REFUSED


def test_a_worktree_inside_a_projects_claude_folder_is_scanned(tmp_path: Path):
    worktree = tmp_path / "repo/.claude/worktrees/w"
    write(worktree, "a.py", "CrossEncoder")
    assert found(scan_repo(worktree, TAXONOMY)) == {RERANK}


def test_a_refused_folder_is_never_opened(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    write(tmp_path, ".codex/x/a.py")

    def fail(*args: object, **kwargs: object) -> None:
        raise AssertionError("opened")

    with monkeypatch.context() as patch:
        for owner, name in [(os, "scandir"), (os, "listdir"), (os, "open"), (builtins, "open")]:
            patch.setattr(owner, name, fail)
        assert refusals(tmp_path / ".codex/x") == AI_REFUSED


# --- a folder that can't be listed ----------------------------------------------------


def test_a_folder_that_cannot_be_listed_is_an_error(root: Path):
    write(root, "a.py")
    root.chmod(0)
    try:
        assert refusals(root) == ["This folder can't be read."] * 2
    finally:
        root.chmod(0o700)


def test_an_unlistable_subfolder_is_skipped(root: Path):
    write(root, "locked/a.py")
    write(root, "src/b.py", "CrossEncoder")
    (root / "locked").chmod(0)
    try:
        assert found(scan_repo(root, TAXONOMY)) == {RERANK}
    finally:
        (root / "locked").chmod(0o700)


# --- cells, encodings, names and the entry limit --------------------------------------


def test_a_cell_as_large_as_a_python_file_may_be_is_read(root: Path):
    code = "CrossEncoder"
    write(root, "n.ipynb", notebook(code + " " * (1_000_000 - len(code))))
    assert found(scan_repo(root, TAXONOMY)) == {RERANK}
    # One byte more (two bytes of one letter count as two) and only that cell is skipped.
    for over in (code + " " * (1_000_001 - len(code)), code + "  #" + "\u00e9" * 499_993):
        write(root, "n.ipynb", notebook(over, "import sentence_transformers"))
        assert found(scan_repo(root, TAXONOMY)) == {EMBED}


@pytest.mark.parametrize("separator", ["\x0c", "\x1c", "\x85", "\u2028"])
def test_a_cell_is_split_into_lines_only_at_newlines(root: Path, separator: str):
    write(root, "n.ipynb", notebook(f"a = 'q{separator}%'; m = 'BAAI/bge-m3'\r\n"))
    assert found(scan_repo(root, TAXONOMY)) == {("text-embeddings", "model", "bge")}


def test_a_byte_order_mark_does_not_hide_the_first_line(root: Path):
    write(root, "a.py", b"\xef\xbb\xbfimport sentence_transformers\ndef (:")
    assert found(scan_repo(root, TAXONOMY)) == {EMBED}
    write(root, "a.py", "")
    write(root, "n.ipynb", b"\xef\xbb\xbf" + notebook("import sentence_transformers").encode())
    assert found(scan_repo(root, TAXONOMY)) == {EMBED}


@pytest.mark.parametrize(
    "folder", ["Tests", "NODE_MODULES", "Venv", "Build", "api_keys", "tokens", "service-account"]
)
def test_more_skipped_folders(root: Path, folder: str):
    write(root, f"{folder}/a.py", "CrossEncoder")
    assert listed(root) == []


@pytest.mark.parametrize(
    "name",
    ["api_key.json", "api-keys.yaml", "APIKey.py", "token.json", "hf_tokens.yaml", "id_rsa.py",
     "id_ed25519.json", "service_account.json", "my-service-account-key.json",
     "ServiceAccount.yaml"],
)  # fmt: skip
def test_more_private_files(root: Path, name: str):
    write(root, name, "CrossEncoder")
    assert listed(root) == []


def test_tokenizer_code_is_not_private(root: Path):
    wanted = ["tokenisation.py", "tokenization.py", "tokenizers/bpe.py", "tokenizer.py"]
    wanted += ["token_classification.py", "token_pruning/model.py"]
    wanted += ["hf_tokenizer.py", "hf_tokenizers/a.py"]
    for name in wanted:
        write(root, name)
    assert sorted(listed(root)) == sorted(wanted)


def test_a_folder_over_the_entry_limit_does_not_hide_the_ones_after_it(
    root: Path, monkeypatch: pytest.MonkeyPatch
):
    for i in range(20):
        write(root, f"data/{i}.json")
    write(root, "data/deeper/a.py")
    write(root, "src/a.py", "CrossEncoder")
    write(root, "zz/b.py")
    monkeypatch.setattr(repo_scan, "_MAX_ENTRIES", 10)
    assert project_files(root) == ([root / "src/a.py", root / "zz/b.py"], False)
    scan = scan_repo(root, TAXONOMY)
    assert (found(scan), scan.complete) == ({RERANK}, False)


def test_bib_files_are_listed_but_not_scanned(tmp_path: Path) -> None:
    root = tmp_path / "p"
    root.mkdir()
    (root / "refs.bib").write_text('@a{a, title={"faiss" CrossEncoder}}\n', encoding="utf-8")

    assert project_files(root) == ([root / "refs.bib"], True)
    assert scan_repo(root, TAXONOMY) == RepoScan(files=0, complete=True, hits=())
