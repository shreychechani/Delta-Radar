"""The user's notes: as written for matching here, and cleaned for a model."""

from pathlib import Path
from typing import NamedTuple

from delta_radar.profile.model import (
    NOTE_SUFFIXES,
    Profile,
    ProfileError,
    private_names,
    project_file,
    read_file,
)
from delta_radar.redact import redact

_MAX_FILE = 200_000
_MAX_CLEAN = 4_000


class Notes(NamedTuple):
    raw: str
    """For matching on this machine only."""
    clean: str
    """The only form that may leave the machine."""
    warnings: tuple[str, ...]


def _cut(text: str, limit: int) -> str:
    """At most limit characters, ending with a whole word."""
    if len(text) <= limit:
        return text
    head = text[: limit + 1]
    end = max(head.rfind(" "), head.rfind("\n"))
    return head[:end].rstrip() if end > 0 else ""


def read_notes(root: Path, profile: Profile) -> Notes:
    texts = [profile.notes] if profile.notes else []
    warnings = []
    for item, name in enumerate(profile.notes_files, 1):
        try:
            data = read_file(project_file(root, name, NOTE_SUFFIXES, _MAX_FILE), _MAX_FILE)
        except ProfileError as error:
            warnings.append(f"Skipped notes file {item}: {error}.")
        else:
            texts.append(data.decode("utf-8-sig", "replace"))
    raw = "\n\n".join(texts)
    private = private_names(root, profile.name)
    # Each text alone, or a fence left open in one would be closed by a fence in the next.
    cleaned = (redact(text, private=private) for text in texts)
    return Notes(raw, _cut("\n\n".join(filter(None, cleaned)), _MAX_CLEAN), tuple(warnings))
