"""Which techniques a project's files show.

The folder is untrusted. Nothing in it is run or installed, links are not followed, and hidden folders
(AI-app folders, .git, .env) are never opened. Only strings from our own technique list
come out: names found in the project are compared in memory and never kept.
"""

import ast
import json
import os
import re
import stat
import tomllib
import warnings
from collections import Counter
from collections.abc import Collection, Iterable, Iterator
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from delta_radar.taxonomy.loader import Taxonomy, normalize_package

AI_APP_DIRS = frozenset({".claude", ".codex", ".gemini", ".agents", ".cursor"})
Kind = Literal["import", "symbol", "model", "declared", "readme"]

_SKIP_DIRS = AI_APP_DIRS | frozenset(
    [
        "node_modules",
        "__pycache__",
        "site-packages",
        "venv",
        "env",
        "build",
        "dist",
        "target",
        "vendor",
        "third_party",
        "external",
        "wandb",
        "mlruns",
        "tests",
        "test",
    ]
)
# Folders too. "token" alone would also hide tokenizer and token-classification code.
_PRIVATE_NAME = re.compile(
    r"secret|credential|passw|private|api[_.-]?key|(api|hf|access|auth|refresh|bearer)[_.-]?tokens?(?![a-z])|^tokens?(\.|$)"
    r"|id_(?:rsa|dsa|ecdsa|ed25519)|service[_.-]?account",
    re.IGNORECASE,
)
_SKIP_FILE = re.compile(r"test_.*\.py|.*\.d\.ts|.*\.min\.js|.*\.lock|package-lock\.json|pnpm-lock\.yaml|mcp\.json|claude_desktop_config\.json")  # fmt: skip
_SUFFIXES = frozenset(
    [
        ".py",
        ".ipynb",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".mjs",
        ".cjs",
        ".yaml",
        ".yml",
        ".toml",
        ".json",
        ".cfg",
        ".ini",
    ]
)
_READMES = frozenset({"README", "README.md", "README.rst", "README.txt"})
_MAX_ENTRIES = 100_000
_MAX_FILES = 3_000
_CONFIG_SUFFIXES = frozenset([".yaml", ".yml", ".toml", ".json", ".cfg", ".ini"])
# How a file is read. The first three kinds say which Python packages the project declares.
_PYTHON_DEPS = frozenset(["requirements", "toml", "conda"])
# tomllib takes quadratic time on long dotted keys on some Pythons we support, so TOML gets
# less to read than other files, and no line with that many dots. A key can't span lines.
_MAX_TOML_DOTS = 1_000
_MAX_BYTES = {
    "requirements": 1_000_000,
    "toml": 64 * 1024,
    "conda": 1_000_000,
    "npm": 1_000_000,
    "python": 1_000_000,
    "notebook": 5_000_000,
    "javascript": 1_000_000,
    "config": 64 * 1024,
    "readme": 1_000_000,
}
_README_CHARS = 20_000

_MODEL_TEXT = re.compile(r"[A-Za-z0-9][\w./:-]{1,99}")
_IMPORT_LINE = re.compile(
    r"^[ \t]*(?:from[ \t]+([\w.]+)[ \t]+import\b|import[ \t]+([^#\n\r;]+))", re.MULTILINE
)
_WORD = re.compile(r"[A-Za-z_]\w*")
_CONFIG_WORD = re.compile(r"[\w./:-]+")
# Used with match() on one line or one string at a time, so they can't backtrack for long.
_REQUIREMENT = re.compile(r"\s*([A-Za-z0-9][\w.-]*)")
_CONDA_LINE = re.compile(r"\s*-\s*(?:[\w.-]+::)?([A-Za-z0-9][\w.-]*)")
# No two \s* may meet: that would take quadratic time on a long run of spaces.
_JS_IMPORT = re.compile(r"""\b(?:from\s*|import\s*(?:\(\s*)?|require\s*\(\s*)["']([^"'\s]+)["']""")
_FENCE = re.compile(r"\s*(```+(?=[^`]*$)|~~~+)")
_HTML_TAG = re.compile(r"</?[A-Za-z!][^<>]*>")

_Found = tuple[str, Kind, str]
"""(slug, kind, term)"""


class ScanError(Exception):
    """The folder can't be scanned. For the terminal only."""


class Hit(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    slug: str
    kind: Kind
    term: str
    """A string from the technique list, or README. Never a name from the project."""
    files: int


class RepoScan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    files: int
    complete: bool
    hits: tuple[Hit, ...]


def _is_link(path: str) -> bool:
    # Windows junctions lead elsewhere too, and islink() says no to them (3.12+).
    return os.path.islink(path) or getattr(os.path, "isjunction", os.path.islink)(path)


def _is_read(parts: tuple[str, ...]) -> bool:
    name = parts[-1]
    suffix = os.path.splitext(name)[1].lower()
    # .bib files are listed for `dradar init`; scan_repo leaves them out.
    if suffix in _SUFFIXES or suffix == ".bib" or name == "Pipfile":
        return True
    if suffix == ".txt" and (name.startswith("requirements") or parts[-2:-1] == ("requirements",)):
        return True
    return len(parts) == 1 and name in _READMES


def _is_regular(path: str) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)  # not a link, pipe, socket or device
    except OSError:
        return False


def _same(a: Path, b: Path) -> bool:
    """Whether two paths are one folder. Stats only, so neither is opened."""
    try:
        # Not by text: macOS treats /Users/me and /users/me as one folder.
        return os.path.samefile(a, b)
    except OSError:
        return False


def _is_ai_app(folder: Path, home: Path) -> bool:
    """A folder named like an AI app's, or anything inside an AI app's folder in home."""
    # Only the folders in home count below them: <project>/.claude/worktrees/... is a project.
    return folder.name.casefold() in AI_APP_DIRS or any(
        _same(parent, home / name) for parent in (folder, *folder.parents) for name in AI_APP_DIRS
    )


def _checked(root: Path) -> Path:
    """The real folder behind root, or ScanError if it is not one we may scan."""
    root = Path(os.path.realpath(root))  # resolve() raises on a link loop before 3.13
    if not os.path.isdir(root):
        raise ScanError("This folder can't be read.")
    home = Path(os.path.realpath(Path.home()))
    if any(_same(root, folder) for folder in (home, *home.parents)):
        raise ScanError("Run this inside a project folder, not your home folder.")
    if _is_ai_app(root, home):
        raise ScanError("This is an AI app's folder. Run this inside a project folder.")
    return root


def _walk(root: Path) -> tuple[Path, list[tuple[str, ...]], set[str], bool]:
    """The real root, the files to read below it, the names a local import could mean, and
    whether that is all."""
    root = _checked(root)
    unlisted: list[str] = []
    found: list[tuple[str, ...]] = []
    local: set[str] = set()
    complete = True
    entries = 0
    try:
        for folder, dirnames, filenames in os.walk(
            root, followlinks=False, onerror=lambda error: unlisted.append(error.filename)
        ):
            size = len(dirnames) + len(filenames)
            if entries + size > _MAX_ENTRIES:  # leave this one out, go on with the rest
                complete = False
                dirnames.clear()
                continue
            entries += size
            # Pruned before os.walk goes on, so a skipped folder is never opened.
            dirnames[:] = sorted(
                name
                for name in dirnames
                if not name.startswith(".")
                and name.casefold() not in _SKIP_DIRS
                and not _PRIVATE_NAME.search(name)
                and not _is_link(os.path.join(folder, name))
                and not os.path.lexists(os.path.join(folder, name, "pyvenv.cfg"))
            )
            local.update(dirnames)
            above = Path(folder).relative_to(root).parts
            for name in filenames:
                if name.endswith(".py"):
                    local.add(name[:-3])
                lower = name.lower()
                if (
                    name.startswith(".")
                    or _SKIP_FILE.fullmatch(lower)
                    or _PRIVATE_NAME.search(name)
                    or not _is_read((*above, name))
                    or not _is_regular(os.path.join(folder, name))
                ):
                    continue
                found.append((*above, name))
    except RecursionError:  # os.walk calls itself once per level up to Python 3.11
        complete = False
    if os.fspath(root) in unlisted:  # an unreadable folder further down is only skipped
        raise ScanError("This folder can't be read.")
    found.sort(key=lambda parts: (len(parts), parts))
    return root, found[:_MAX_FILES], local, complete and len(found) <= _MAX_FILES


def project_files(root: Path) -> tuple[list[Path], bool]:
    """The files worth reading, shallowest first. False if a limit cut the list short."""
    root, found, _, complete = _walk(root)
    return [root.joinpath(*parts) for parts in found], complete


def _open_flags(path: str, flags: int) -> int:
    # For a file swapped after the walk: don't follow a link, don't wait for a pipe's writer.
    return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))


def _read(path: Path, limit: int) -> bytes | None:
    """The file's bytes, or None if it is too large, unreadable or not a plain file."""
    try:
        with open(path, "rb", opener=_open_flags) as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                return None
            data = file.read(limit + 1)
    except (OSError, MemoryError):
        return None
    return data if len(data) <= limit else None


def _as_import(name: str, taxonomy: Taxonomy, local: Collection[str]) -> Iterator[_Found]:
    if name not in local:  # a local evaluate.py is not the package
        for slug in taxonomy.for_package(name):
            yield slug, "import", normalize_package(name)


def _declares(name: str, taxonomy: Taxonomy) -> Iterator[_Found]:
    for slug in taxonomy.for_package(name):
        yield slug, "declared", name


def _as_symbol(name: str, taxonomy: Taxonomy) -> Iterator[_Found]:
    for slug in taxonomy.for_symbol(name):
        yield slug, "symbol", name


def _as_model(text: str, taxonomy: Taxonomy) -> Iterator[_Found]:
    if _MODEL_TEXT.fullmatch(text) and any(c.isdigit() or c in "-/" for c in text):
        model = taxonomy.for_model(text)
        if model:
            start, slugs = model
            for slug in slugs:
                yield slug, "model", start


def _from_tree(tree: ast.Module, taxonomy: Taxonomy, local: Collection[str]) -> Iterator[_Found]:
    for node in ast.walk(tree):
        packages: list[str] = []
        symbols: list[str] = []
        match node:
            case ast.Import():
                for alias in node.names:
                    first, *rest = alias.name.split(".")
                    packages.append(first)
                    symbols += rest
            case ast.ImportFrom():
                parts = node.module.split(".") if node.module else []
                if node.level == 0:
                    packages += parts[:1]
                    parts = parts[1:]
                symbols += parts + [alias.name for alias in node.names]
            case ast.Name():
                symbols.append(node.id)
            case ast.Attribute():
                symbols.append(node.attr)
            case ast.keyword() if node.arg:
                symbols.append(node.arg)
            case ast.ClassDef() | ast.FunctionDef() | ast.AsyncFunctionDef():
                symbols.append(node.name)
            case ast.Constant(value=str(text)):
                yield from _as_model(text, taxonomy)
        for name in packages:
            yield from _as_import(name, taxonomy, local)
        for name in symbols:
            yield from _as_symbol(name, taxonomy)


def _from_lines(text: str, taxonomy: Taxonomy, local: Collection[str]) -> Iterator[_Found]:
    """For code the parser refuses: import lines and every word."""
    for match in _IMPORT_LINE.finditer(text):
        source, imported = match.groups()
        for module in [source] if source else imported.split(","):
            words = module.split()
            if words:  # "a.b as c" -> a
                yield from _as_import(words[0].split(".")[0], taxonomy, local)
    for word in set(_WORD.findall(text)):
        yield from _as_symbol(word, taxonomy)


def _from_python(source: bytes, taxonomy: Taxonomy, local: Collection[str]) -> set[_Found]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(source)
        return set(_from_tree(tree, taxonomy, local))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return set(_from_lines(source.decode("utf-8-sig", "replace"), taxonomy, local))


def _cells(data: bytes) -> Iterable[str]:
    """The code of each code cell, without % and ! lines. Unexpected shapes are skipped."""
    try:
        notebook = json.loads(data)
    except (ValueError, RecursionError, MemoryError):
        return
    cells = notebook.get("cells") if isinstance(notebook, dict) else None
    for cell in cells if isinstance(cells, list) else []:
        if not isinstance(cell, dict) or cell.get("cell_type") != "code":
            continue
        source = cell.get("source")
        if isinstance(source, list) and all(isinstance(line, str) for line in source):
            source = "".join(source)
        if isinstance(source, str):
            # Only "\n" ends a line: splitlines() also cuts at form feeds and U+2028.
            yield "\n".join(line for line in source.split("\n") if not line.startswith(("%", "!")))


def _from_notebook(data: bytes, taxonomy: Taxonomy, local: Collection[str]) -> Iterator[_Found]:
    for code in _cells(data):
        source = code.encode("utf-8", "replace")
        if len(source) <= _MAX_BYTES["python"]:  # no more for the parser than a .py file gets
            yield from _from_python(source, taxonomy, local)


def _text(data: bytes) -> str:
    return data.decode("utf-8-sig", "replace")


def _table(value: object) -> dict[str, object]:
    """The value if it is a table, so that an odd type reads as an empty one."""
    return value if isinstance(value, dict) else {}


def _toml_names(data: bytes) -> Iterator[str]:
    """Dependency names in a pyproject.toml or Pipfile."""
    text = _text(data)
    if any(line.count(".") > _MAX_TOML_DOTS for line in text.split("\n")):
        return
    try:
        document = tomllib.loads(text)
    except Exception:  # whatever the parser makes of a broken file, it is skipped
        return
    project = _table(document.get("project"))
    lists = [
        project.get("dependencies"),
        *_table(project.get("optional-dependencies")).values(),
        *_table(document.get("dependency-groups")).values(),
    ]
    for requirements in lists:
        for requirement in requirements if isinstance(requirements, list) else []:
            if isinstance(requirement, str) and (match := _REQUIREMENT.match(requirement)):
                yield match[1]
    poetry = _table(_table(document.get("tool")).get("poetry"))
    yield from _table(document.get("packages"))  # Pipfile
    yield from _table(poetry.get("dependencies"))
    for group in _table(poetry.get("group")).values():
        yield from _table(_table(group).get("dependencies"))


def _declared_names(data: bytes, kind: str) -> set[str]:
    """The normalised Python package names a dependency file declares. Kept in memory only."""
    if kind == "toml":
        names = _toml_names(data)
    else:
        line_start = _REQUIREMENT if kind == "requirements" else _CONDA_LINE
        names = (match[1] for line in _text(data).splitlines() if (match := line_start.match(line)))
    return {normalize_package(name) for name in names}


def _from_npm(data: bytes, taxonomy: Taxonomy) -> Iterator[_Found]:
    """package.json."""
    try:
        document = _table(json.loads(data))
    except (ValueError, RecursionError, MemoryError):
        return
    for section in (
        "dependencies",
        "devDependencies",
        "peerDependencies",
        "optionalDependencies",
    ):
        for name in _table(document.get(section)):
            for slug in taxonomy.for_npm(name):
                yield slug, "declared", name


def _from_javascript(data: bytes, taxonomy: Taxonomy) -> Iterator[_Found]:
    text = _text(data)
    for match in _JS_IMPORT.finditer(text):
        path = match[1]
        if path.startswith((".", "/")):  # a file of the project
            continue
        name = "/".join(path.split("/")[: 2 if path.startswith("@") else 1])
        for slug in taxonomy.for_npm(name):
            yield slug, "import", name
    for word in set(_WORD.findall(text)):
        yield from _as_symbol(word, taxonomy)


def _from_config(data: bytes, taxonomy: Taxonomy) -> Iterator[_Found]:
    """Read as plain words: real configs use anchors, tags and templates a parser refuses."""
    text = _text(data)
    for word in set(_WORD.findall(text)):
        yield from _as_symbol(word, taxonomy)
    for word in set(_CONFIG_WORD.findall(text)):
        yield from _as_model(word, taxonomy)


def _prose(readme: str) -> str:
    """The README without fenced code and HTML tags."""
    kept: list[str] = []
    fence = ""
    for line in readme.split("\n"):
        if fence:
            if line.lstrip().startswith(fence):
                fence = ""
        elif match := _FENCE.match(line):
            fence = match[1]
        else:
            kept.append(line)
    return _HTML_TAG.sub(" ", "\n".join(kept))


def _from_readme(data: bytes, taxonomy: Taxonomy) -> Iterator[_Found]:
    for slug in taxonomy.mentions(_prose(_text(data)[:_README_CHARS])):
        yield slug, "readme", "README"


def _reader(parts: tuple[str, ...]) -> str:
    """How to read a file the walk listed."""
    name = parts[-1]
    suffix = os.path.splitext(name)[1].lower()
    if len(parts) == 1 and name in _READMES:
        return "readme"
    if suffix == ".txt":  # the walk lists no other .txt files
        return "requirements"
    if name in ("pyproject.toml", "Pipfile"):
        return "toml"
    if name in ("environment.yml", "environment.yaml"):
        return "conda"
    if name == "package.json":
        return "npm"
    if suffix in _CONFIG_SUFFIXES:
        return "config"
    return {".py": "python", ".ipynb": "notebook"}.get(suffix, "javascript")


def _from_file(data: bytes, kind: str, taxonomy: Taxonomy, local: set[str]) -> Iterable[_Found]:
    """What a file shows, unless it is a Python dependency file."""
    match kind:
        case "python":
            return _from_python(data, taxonomy, local)
        case "notebook":
            return _from_notebook(data, taxonomy, local)
        case "npm":
            return _from_npm(data, taxonomy)
        case "javascript":
            return _from_javascript(data, taxonomy)
        case "readme":
            return _from_readme(data, taxonomy)
    return _from_config(data, taxonomy)


def _contents(root: Path, files: Iterable[tuple[str, ...]]) -> Iterator[tuple[str, bytes]]:
    """(kind, bytes) of each file that can be read within the limit for its kind."""
    for parts in files:
        kind = _reader(parts)
        data = _read(root.joinpath(*parts), _MAX_BYTES[kind])
        if data is not None:
            yield kind, data


def scan_repo(root: Path, taxonomy: Taxonomy) -> RepoScan:
    """Read the project's files and count the ones that show each term."""
    root, found, local, complete = _walk(root)
    found = [parts for parts in found if not parts[-1].lower().endswith(".bib")]
    counts: Counter[_Found] = Counter()  # each file adds a set, so it counts once per term
    files = 0
    declared: set[str] = set()
    # Dependency files first: the Python reader needs every declared name.
    for kind, data in _contents(root, (p for p in found if _reader(p) in _PYTHON_DEPS)):
        files += 1
        names = _declared_names(data, kind)
        declared |= names
        counts.update({hit for name in names for hit in _declares(name, taxonomy)})
    # A declared name is a package, even if the project has a file or folder of that name.
    local = {name for name in local if normalize_package(name) not in declared}
    for kind, data in _contents(root, (p for p in found if _reader(p) not in _PYTHON_DEPS)):
        files += 1
        counts.update(set(_from_file(data, kind, taxonomy, local)))
    hits = tuple(
        Hit(slug=slug, kind=kind, term=term, files=count)
        for (slug, kind, term), count in sorted(counts.items())
    )
    return RepoScan(files=files, complete=complete, hits=hits)
