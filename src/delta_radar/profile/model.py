"""The profile file, the scan file beside it, and the list of registered projects.

The project folder may be a cloned repo, so everything in it is untrusted: links in .delta/
are refused or replaced, never followed, reads have a size limit, and a profile may only
point at ordinary, visible files inside the project.

A ProfileError message never holds a value from a file, but it may hold a path: it is for
the terminal and must never be returned from an MCP tool.
"""

import json
import os
import re
import stat
import unicodedata
from collections.abc import Collection
from datetime import datetime
from pathlib import Path
from typing import Annotated, NamedTuple

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from delta_radar.config import config_path, write_private
from delta_radar.profile.repo_scan import RepoScan, _is_ai_app, _is_link, _read, _same
from delta_radar.redact import redact
from delta_radar.sources.arxiv import seed_id
from delta_radar.sources.base import clean_text
from delta_radar.taxonomy.loader import load_taxonomy, normalize_package
from delta_radar.yamlfile import YamlError, load_yaml

NOTE_SUFFIXES = (".md", ".txt", ".rst", ".org")

_PROFILE = ".delta/profile.yaml"
_MAX_PROFILE = 64 * 1024  # what load_yaml takes
_MAX_SCAN = 1_000_000
_MAX_REGISTRY = 1_000_000
_MAX_PROBLEMS = 5
_PLAIN_WORDS = re.compile(r"[^\W_]+(?:[ -][^\W_]+)*")
_REF = r"p[1-9][0-9]{0,8}"
_BAD_TERM = "use a name from the list or plain words"
_MODEL = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class ProfileError(Exception):
    """A profile file can't be used. For the terminal only."""


# --- the model ---


def _clean(value: object) -> object:
    return clean_text(value) if isinstance(value, str) else value


def _clean_lines(value: object) -> object:
    """clean_text for notes: line breaks and indentation stay, as redact() finds code by line."""
    if not isinstance(value, str):
        return value
    lines = (
        "".join(
            c
            for c in line.replace("\t", "    ")
            if unicodedata.category(c) not in ("Cc", "Cf", "Cs")
        ).rstrip()
        for line in value.splitlines()
    )
    return "\n".join(lines).strip("\n")


def _ending(name: str, suffixes: Collection[str]) -> bool:
    return os.path.splitext(name)[1].lower() in suffixes


def _note_file(name: str) -> str:
    if not _ending(name, NOTE_SUFFIXES):
        raise ValueError("use a .md, .txt, .rst or .org file")
    return name


def _bib_file(name: str) -> str:
    if not _ending(name, (".bib",)):
        raise ValueError("use a .bib file")
    return name


def _seed(text: str) -> str:
    found = seed_id(text) if len(text) <= 200 else None
    if found is None:
        raise ValueError("not an arXiv ID")
    return found


_Text = Annotated[str, BeforeValidator(_clean)]
_Trusted = Annotated[_Text, Field(min_length=1, max_length=80)]
_Weight = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]


class Profile(BaseModel):
    model_config = _MODEL

    name: Annotated[_Text, Field(min_length=1, max_length=60)]
    """Never leaves the machine."""
    notes: Annotated[str, BeforeValidator(_clean_lines), Field(max_length=2_000)] = ""
    notes_files: Annotated[
        tuple[Annotated[_Text, AfterValidator(_note_file)], ...], Field(max_length=5)
    ] = ()
    seeds: Annotated[
        tuple[Annotated[_Text, AfterValidator(_seed)], ...], Field(max_length=200)
    ] = ()
    bibtex: Annotated[_Text, AfterValidator(_bib_file)] | None = None
    trusted_authors: Annotated[tuple[_Trusted, ...], Field(max_length=50)] = ()
    trusted_venues: Annotated[tuple[_Trusted, ...], Field(max_length=50)] = ()
    techniques: Annotated[dict[_Text, _Weight], Field(max_length=100)] = {}
    """A name from the technique list or your own words, with a weight. 0 hides it."""

    @field_validator("techniques", mode="before")
    @classmethod
    def _listed_names(cls, value: object) -> object:
        """A listed technique written as its slug or display name is stored as the slug."""
        if not isinstance(value, dict):
            return value
        listed = load_taxonomy()
        named = {}
        for key, weight in value.items():
            if isinstance(key, str):
                key = clean_text(key)
                key = listed.slug_for(key) or key
            named[key] = weight
        # Or one of two weights would be dropped without a word.
        if len(named) < len(value):
            raise ValueError("a name appears twice")
        return named

    @field_validator("techniques")
    @classmethod
    def _known_or_plain(cls, value: dict[str, float]) -> dict[str, float]:
        listed = load_taxonomy().techniques
        for term in value:
            if term not in listed and not (3 <= len(term) <= 60 and _PLAIN_WORDS.fullmatch(term)):
                raise ValueError(_BAD_TERM)
        return value


def private_names(root: Path, name: str) -> tuple[str, ...]:
    """The names redact() must take out: the profile's and the folder's."""
    # The real folder too: "." has no name, and a link may be called something else.
    return name, Path(root).name, Path(os.path.realpath(root)).name


def _check_terms(profile: Profile, root: Path) -> None:
    """Your own technique names can reach a model, so they must pass redaction unchanged."""
    private = private_names(root, profile.name)
    listed = load_taxonomy().techniques
    for term in profile.techniques:
        if term not in listed and redact(term, private=private) != term:
            raise ProfileError(f"{_PROFILE}: techniques: {_BAD_TERM}")


def _describe(error: ValidationError) -> str:
    """Field and reason for each problem, never the value."""
    problems: dict[str, None] = {}
    for item in error.errors(include_url=False, include_context=False, include_input=False):
        where = item["loc"]
        # An unknown key is text from the file: show only a plain word.
        field = str(where[0]) if where else ""
        if not re.fullmatch(r"[a-z_]{1,32}", field):
            field = "?"
        reason = item["msg"].removeprefix("Value error, ")
        if len(where) > 1 and isinstance(where[1], int):
            reason += f" (item {where[1] + 1})"
        problems[f"{field}: {reason}"] = None
    shown = list(problems)[:_MAX_PROBLEMS]
    if len(problems) > len(shown):
        shown.append(f"and {len(problems) - len(shown)} more")
    return "; ".join(shown)


# --- reading files ---


def read_file(path: Path, limit: int) -> bytes:
    """A normal file of at most limit bytes. The ProfileError holds only the reason."""
    try:
        found = os.lstat(path)
    except FileNotFoundError:
        problem = "no such file"
    except (OSError, ValueError):
        problem = "the file can't be read"
    else:
        if not stat.S_ISREG(found.st_mode):
            problem = "it is not a normal file"
        elif found.st_size > limit:
            problem = "the file is too large"
        else:
            data = _read(path, limit)
            if data is not None:
                return data
            problem = "the file can't be read"
    raise ProfileError(problem)


def project_file(root: Path, name: str, suffixes: Collection[str], max_bytes: int) -> Path:
    """The real path of a file a profile names, if it is one delta-radar may read.

    A cloned repo can bring a profile that points at your private files.
    """
    problem = "it is not a normal file"
    if os.path.isabs(name) or Path(name).anchor:
        problem = "the file name must be relative to the project folder"
    elif any(part.startswith(".") for part in Path(name).parts):  # ".." too
        problem = "hidden files and folders are not read"
    else:
        try:
            base = Path(os.path.realpath(root))
            target = Path(os.path.realpath(base / name))  # links followed
            if not target.is_relative_to(base):
                problem = "the file is not inside the project folder"
            elif any(part.startswith(".") for part in target.relative_to(base).parts):
                problem = "hidden files and folders are not read"
            elif not (_ending(name, suffixes) and _ending(target.name, suffixes)):
                problem = "this kind of file is not read here"
            else:
                found = os.lstat(target)
                if stat.S_ISREG(found.st_mode):
                    if found.st_size <= max_bytes:
                        return target
                    problem = "the file is too large"
        except FileNotFoundError:
            problem = "no such file"
        except (OSError, ValueError, RuntimeError):  # too long, a null byte, a link loop
            problem = "the file can't be read"
    raise ProfileError(problem)


# --- .delta/ ---


def profile_path(root: Path) -> Path:
    return root / ".delta" / "profile.yaml"


def scan_path(root: Path) -> Path:
    return root / ".delta" / "scan.json"


def _refuse_links(*paths: Path) -> None:
    for path in paths:
        if _is_link(str(path)):
            raise ProfileError(f"{path} is a link; delta-radar does not follow it")


def load_profile(root: Path) -> Profile:
    path = profile_path(root)
    _refuse_links(path.parent, path)
    # Raise outside each except block: the original exception can hold file content.
    try:
        document = load_yaml(read_file(path, _MAX_PROFILE).decode("utf-8-sig"))
    except ProfileError as error:
        problem = str(error)
    except UnicodeDecodeError:
        problem = "is not UTF-8 text"
    except YamlError as error:
        problem = str(error)
    else:
        document = {} if document is None else document
        if not isinstance(document, dict):
            problem = "not a list of settings"
        else:
            try:  # "seeds:" alone means none
                profile = Profile.model_validate({k: v for k, v in document.items() if v != ""})
            except ValidationError as error:
                problem = _describe(error)
            else:
                _check_terms(profile, root)
                return profile
    raise ProfileError(f"{_PROFILE}: {problem}")


def _write(path: Path, text: str) -> None:
    try:
        write_private(path, text)
    except OSError as error:
        problem = f"can't be written ({error.strerror})"
    else:
        return
    raise ProfileError(f"{path} {problem}")


def _delta_folder(root: Path, *, exact: bool = False) -> Path:
    """.delta/, made if needed, with a .gitignore so that it isn't committed by accident.

    With exact, a .gitignore that says anything else is rewritten.
    """
    folder = profile_path(root).parent
    _refuse_links(folder)
    try:
        folder.mkdir(exist_ok=True)
    except OSError as error:
        problem = f"can't be made ({error.strerror})"
    else:
        ignore = folder / ".gitignore"
        stale = exact and _read(ignore, 2) != b"*\n"
        if stale or _is_link(str(ignore)) or not os.path.lexists(ignore):
            _write(ignore, "*\n")
        return folder
    raise ProfileError(f"{folder} {problem}")


def save_digest(root: Path, name: str, text: str) -> Path:
    """Write a digest into .delta/digests/, replacing one of the same name."""
    folder = _delta_folder(root) / "digests"
    _refuse_links(folder)
    try:
        folder.mkdir(exist_ok=True)
    except OSError as error:
        problem = f"can't be made ({error.strerror})"
    else:
        _write(folder / name, text)
        return folder / name
    raise ProfileError(f"{folder} {problem}")


def _quoted(value: object) -> str:
    """A value as YAML. JSON is YAML, apart from the characters YAML refuses unescaped."""
    return "".join(
        c if c.isprintable() else f"\\u{ord(c):04X}" if ord(c) <= 0xFFFF else f"\\U{ord(c):08X}"
        for c in json.dumps(value, ensure_ascii=False)
    )


def _line(key: str, value: str, comment: str = "") -> str:
    line = f"{key}: {value}".rstrip()
    return f"{line:<23}  # {comment}\n" if comment else f"{line}\n"


def _render(profile: Profile) -> str:
    return "".join(
        [
            "# Your delta-radar profile. Edit it freely: delta-radar never changes this file.\n",
            "# The name stays on this machine. Notes, technique names, seed titles and trusted names\n",
            "# can be sent to the model you chose. Your code never is.\n",
            _line("name", _quoted(profile.name)),
            _line("notes", _quoted(profile.notes)),
            _line(
                "notes_files",
                _quoted(profile.notes_files),
                ".md, .txt, .rst or .org files in this project",
            ),
            _line("seeds", _quoted(profile.seeds), "arXiv IDs of papers you value"),
            _line(
                "bibtex",
                "" if profile.bibtex is None else _quoted(profile.bibtex),
                "a .bib file in this project",
            ),
            _line("trusted_authors", _quoted(profile.trusted_authors)),
            _line("trusted_venues", _quoted(profile.trusted_venues)),
            _line(
                "techniques",
                _quoted(profile.techniques),
                'your weights win: {reranking: 0.9, "my own term": 0.7, tokenization: 0}',
            ),
        ]
    )


def create_profile(root: Path, profile: Profile) -> None:
    """Write a new profile.yaml. An existing one is never touched."""
    _check_terms(profile, root)
    text = _render(profile)
    if len(text.encode("utf-8")) > _MAX_PROFILE:  # it could not be read back
        raise ProfileError(f"{_PROFILE}: the file is too large")
    path = profile_path(root)
    _refuse_links(path.parent, path)
    if os.path.lexists(path):  # checked first: a refusal changes nothing
        raise ProfileError(f"{path} already exists")
    _delta_folder(root, exact=True)
    _write(path, text)


class _Scan(BaseModel):
    model_config = _MODEL

    at: AwareDatetime
    scan: RepoScan


def save_scan(root: Path, scan: RepoScan, *, at: datetime) -> None:
    saved = _Scan(at=at, scan=scan)
    _write(_delta_folder(root) / "scan.json", saved.model_dump_json() + "\n")


def _from_our_list(scan: RepoScan) -> bool:
    """Whether a scan holds only what scan_repo can report. A cloned repo can bring its own."""
    taxonomy = load_taxonomy()
    for hit in scan.hits:
        technique = taxonomy.techniques.get(hit.slug)
        if technique is None or hit.files < 0:
            return False
        match hit.kind:
            case "readme":
                known = hit.term == "README"
            case "symbol":
                known = hit.term in technique.symbols
            case "model":
                known = hit.term in technique.models
            case _:  # import or declared, from PyPI or npm
                known = hit.term in technique.npm or (
                    hit.term == normalize_package(hit.term)
                    and hit.slug in taxonomy.for_package(hit.term)
                )
        if not known:
            return False
    return scan.files >= 0


def load_scan(root: Path) -> tuple[RepoScan, datetime] | None:
    """The saved scan and when it was made. None if there is none we can use."""
    path = scan_path(root)
    if _is_link(str(path.parent)) or _is_link(str(path)):
        return None
    data = _read(path, _MAX_SCAN)
    if data is None:
        return None
    try:
        saved = _Scan.model_validate_json(data)
    except ValueError:
        return None
    try:
        saved.at.astimezone()  # it is shown in local time, which the ends of the calendar lack
    except (OverflowError, ValueError, OSError):
        return None
    return (saved.scan, saved.at) if _from_our_list(saved.scan) else None


def find_root(start: Path) -> Path | None:
    """start or the nearest folder above it with a profile.

    Never home or above, and never an AI app's folder.
    """
    start = Path(os.path.realpath(start))
    home = Path(os.path.realpath(Path.home()))
    for folder in (start, *start.parents):
        if any(_same(folder, other) for other in (home, *home.parents)):
            break
        if not _is_ai_app(folder, home) and os.path.lexists(profile_path(folder)):
            return folder
    return None


# --- the registry ---


class Registered(NamedTuple):
    ref: str
    folder: Path


class _Entry(BaseModel):
    model_config = _MODEL

    ref: Annotated[str, Field(pattern=f"^{_REF}$")]
    folder: str


class _Registry(BaseModel):
    model_config = _MODEL

    next: Annotated[int, Field(ge=1)]
    """A ref is never used twice."""
    profiles: tuple[_Entry, ...]

    @model_validator(mode="after")
    def _consistent(self) -> "_Registry":
        refs = [entry.ref for entry in self.profiles]
        if (
            len(set(refs)) < len(refs)
            or any(int(ref[1:]) >= self.next for ref in refs)
            or any("\0" in e.folder or not os.path.isabs(e.folder) for e in self.profiles)
        ):
            raise ValueError("inconsistent")
        return self


def _registry_path() -> Path:
    # Resolved, so that a file that is a link into a dotfiles folder stays a link.
    return Path(os.path.realpath(config_path().with_name("profiles.json")))


def _load_registry() -> _Registry:
    path = _registry_path()
    if not os.path.lexists(path):
        return _Registry(next=1, profiles=())
    try:
        return _Registry.model_validate(json.loads(read_file(path, _MAX_REGISTRY)))
    except (ProfileError, ValueError, RecursionError):
        pass
    # Not "delete it": refs would start again, and old history would point at other projects.
    raise ProfileError(
        f"{path} is damaged. Fix the file by hand, so that each project keeps its ref."
    )


def registered() -> list[Registered]:
    return [Registered(e.ref, Path(e.folder)) for e in _load_registry().profiles]


def register(folder: Path, *, taken: Collection[str] = ()) -> str:
    """The folder's ref ("p1", "p2"...), adding it to the list if it is new.

    A new ref is above every ref in taken: those already in the database, which would
    otherwise be given out again if profiles.json were lost.
    """
    folder = Path(os.path.realpath(folder))
    current = _load_registry()
    for entry in current.profiles:
        if entry.folder == str(folder) or _same(Path(entry.folder), folder):
            return entry.ref
    used = [int(ref[1:]) for ref in taken if re.fullmatch(_REF, ref)]
    number = max([current.next, *(n + 1 for n in used)])
    ref = f"p{number}"
    updated = _Registry(
        next=number + 1, profiles=(*current.profiles, _Entry(ref=ref, folder=str(folder)))
    )
    path = _registry_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        problem = f"can't be written ({error.strerror})"
    else:
        _write(path, json.dumps(updated.model_dump(), indent=2) + "\n")
        return ref
    raise ProfileError(f"{path} {problem}")
