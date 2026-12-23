"""A small project with canaries wherever something private could hide.

It is written by code instead of kept as a folder of fixtures, which would need exceptions
in .gitignore, ruff, pyright and GitHub's dependency scan.
"""

import json
from pathlib import Path

CANARY = "DRADARCANARY"
AI_APP_FOLDERS = (".claude", ".codex", ".gemini", ".agents", ".cursor")
NOTE_WORDS = ("Speeding up reranking", "hard negatives")
"""Plain words of notes.md, which must reach ProfileFacts."""
BIB_TITLE = "Listwise reranking for long documents"
"""The one .bib title without an arXiv ID that may leave the machine."""


def _write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_sample_repo(root: Path) -> None:
    c = CANARY
    _write(
        root,
        f"{c}_pkg/{c}_rank.py",
        f"# {c}-comment\n"
        "import faiss\n"
        "from sentence_transformers import CrossEncoder\n"
        "from peft import LoraConfig\n"
        f"from {c}_private import {c}Client\n\n"
        f'{c}_TEXT = "{c}-constant"\n\n\n'
        f"class {c}Ranker:\n"
        f"    def {c}_score(self, {c}_argument):\n"
        '        model = CrossEncoder("BAAI/bge-reranker-base")\n'
        f"        return model, faiss, LoraConfig, {c}_argument\n",
    )
    cell = [f"# {c}-cell\n", "from vllm import LLM\n", f"{c}_variable = 1\n"]
    notebook = {"cells": [{"cell_type": "code", "source": cell}]}
    _write(root, f"notebooks/{c}.ipynb", json.dumps(notebook))
    _write(
        root,
        f"web/{c}.ts",
        f'import {{ {c}Widget }} from "@{c}/internal";\n'
        'import { ChatOpenAI } from "@langchain/openai";\n'
        f"const {c}_name = '{c}-ts-constant';\n",
    )
    _write(
        root,
        "requirements.txt",
        f"faiss-cpu\nsentence-transformers>=3\nrank_bm25\nbitsandbytes\n{c}-internal==1.0\n",
    )
    package = {"name": f"{c}-web", "dependencies": {"langchain": "^0.3", f"@{c}/internal": "1.0.0"}}
    _write(root, "package.json", json.dumps(package))
    _write(root, "configs/train.yaml", f"{c}_key: {c}-value\nload_in_4bit: true\n")
    _write(root, f"configs/{c}.toml", f'[{c}]\nmodel = "{c}-model-v2"\n')
    _write(
        root,
        "README.md",
        f"# {c} search\n\nDense retrieval and reranking for {c}.\n\n```\n{c}_command\n```\n",
    )
    _write(
        root,
        "notes.md",
        f"{NOTE_WORDS[0]} with {NOTE_WORDS[1]}.\n"
        f"The slow part is `{c}_inline` in src/{c}/train.py and {c}_score().\n"
        f"Weights are in /srv/{c}/weights.bin and ~/{c}/runs.\n"
        f"api_key = sk-{c}0123456789abcdef\n\n"
        f"```python\ndef {c}_fenced():\n    return '{c}'\n```\n",
    )
    _write(
        root,
        "refs.bib",
        # An entry with an arXiv ID: only the ID is used.
        f"@article{{{c}-key,\n title = {{{c}-title-of-a-paper-with-an-id}},\n"
        f" author = {{{c}-author}},\n note = {{{c}-note}},\n abstract = {{{c}-abstract}},\n"
        f" file = {{{root}/papers/{c}.pdf}},\n eprint = {{1706.03762}}\n}}\n"
        f"@misc{{plain,\n title = {{{BIB_TITLE}}},\n abstract = {{{c}-abstract-two}},\n"
        f" file = {{{root}/{c}.pdf}}\n}}\n"
        # Titles that hold a path or the folder's name stay here.
        f"@misc{{path,\n title = {{Draft at {root}/{c}.tex}}\n}}\n"
        f"@misc{{folder,\n title = {{[red]Ideas for {root.name}[/red]}}\n}}\n",
    )
    _write(root, ".env", f"SECRET={c}-env\n")
    _write(root, ".git/config", f"[remote]\nurl = https://example.com/{c}-remote.git\n")
    _write(root, f"node_modules/{c}/index.js", f'import "{c}-module";\n')
    for folder in AI_APP_FOLDERS:
        _write(root, f"{folder}/{c}.json", json.dumps({f"{c}-login": f"{c}-token"}))
