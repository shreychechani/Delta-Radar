"""What this machine can run delta-radar with.

Only looks: no key value is kept, AI apps are found on PATH and never run, and their folders
and settings are never opened (product rule 7).
"""

import os
import shutil

from pydantic import BaseModel, ConfigDict

from delta_radar import llm
from delta_radar.config import Mode

KEY_VARS = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "groq": "GROQ_API_KEY",
}
AI_APPS = {"claude": "Claude Code", "codex": "Codex"}
# Anthropic's defaults are in config.py. Checked on:
# https://developers.openai.com/api/docs/models/gpt-6-luna
# https://aistudio.google.com/docs/pricing
# https://console.groq.com/docs/models
SUGGESTED_MODELS = {
    "openai": "gpt-6-luna",
    "gemini": "gemini-3.5-flash-lite",
    "groq": "openai/gpt-oss-20b",
}
# Ollama also lists models that only make embeddings.
_NOT_CHAT = ("embed", "bge", "minilm")


class Found(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    keys: tuple[str, ...]  # names of the set variables, never their values
    ollama: tuple[str, ...] | None  # None when no Ollama answers on this machine
    apps: tuple[str, ...]


def detect() -> Found:
    models = llm.ollama_models()
    return Found(
        keys=tuple(name for name in KEY_VARS.values() if os.environ.get(name, "").strip()),
        ollama=None
        if models is None
        else tuple(m for m in models if not any(part in m.lower() for part in _NOT_CHAT)),
        apps=tuple(app for command, app in AI_APPS.items() if shutil.which(command)),
    )


def suggested_mode(found: Found) -> Mode:
    """Never key because of a key variable: a paid key has to be the user's own choice."""
    if found.apps:
        return Mode.AGENT
    return Mode.KEY if found.ollama else Mode.BASIC
