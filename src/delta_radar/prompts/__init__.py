"""Prompt text: one file per task, shared by llm.py and the agent skill."""

from functools import cache
from importlib import resources


@cache
def load(name: str) -> str:
    return (resources.files("delta_radar.prompts") / f"{name}.txt").read_text(encoding="utf-8")
