"""Take code, file paths, code names and secrets out of text before a model sees it.

redact() only deletes, apart from writing an arXiv link as "arXiv:<ID>", and when in
doubt it deletes.

Known limits. These can get through:

- A code name that is one plain lower-case word, one capitalised word or words joined
  by hyphens looks like English and stays. So does a camel-case name whose only capital
  follows a digit. Callers pass the profile name and folder name as ``private`` for that
  reason.
- A private name is found with any or no separators between its words, but not with a
  word left out or added, and one shorter than 4 characters is not looked for. A private
  name that is itself a technique word (a folder called "reranking") also stays, because
  it identifies nothing.
- A password on the line after its label, or after a label not in _LABEL, is only a
  word.
- A file name whose dotted parts are all 1 or 2 characters long ("os.py", "db.js") reads
  like "e.g." and stays. So does a path or a secret after its first space ("Program
  Files", "password is hunter2").
- A short password or token with no known beginning is only a word.
- A ``` mentioned mid-sentence, then a block, then more fences that balance out can
  leave the first block's plain words.
- Code without any mark of code (prose-like YAML, SQL, shell commands without "$") is
  judged word by word.
"""

import re
import unicodedata
from collections import deque
from collections.abc import Collection
from itertools import pairwise

from delta_radar.sources.arxiv import seed_id
from delta_radar.taxonomy.loader import load_taxonomy

PUBLIC_NAMES: frozenset[str] = frozenset(
    [
        "arXiv",
        "bioRxiv",
        "medRxiv",
        "ChatGPT",
        "DeepMind",
        "DeepSeek",
        "GitHub",
        "GitLab",
        "HuggingFace",
        "JavaScript",
        "TypeScript",
        "NumPy",
        "OpenAI",
        "PhD",
        "PyPI",
        "PyTorch",
        "SciPy",
        "TensorFlow",
        "YouTube",
        "LangChain",
        "LlamaIndex",
        "MATLAB",
        "NeurIPS",
        "OpenReview",
        "BERTopic",
        "RoBERTa",
        "DeBERTa",
        "ImageNet",
        "LLaMA",
        "InternLM",
        "ChatGLM",
        "MiniMax",
        "QwQ",
        "AlphaGo",
        "AlphaZero",
        "MLflow",
    ]
)
"""Well-known names that look like code."""

_MAX_PASSES = 10  # real text settles in two or three

# Stands where a fenced or key block was, until inline code has been paired. _clean
# removes any that were in the text.
_GAP = "\0"
_FENCE = re.compile(r"`{3,}|~{3,}")
_BLANK_LINES = re.compile(r"(\n\s*\n)")
_SEPARATOR = r"[\s_.\-\u2010-\u2015]"
# Where a name falls into words: at separators and at camel-case humps.
_WORD_BREAK = re.compile(rf"{_SEPARATOR}+|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
# What follows one of these on its line is taken to be the secret itself.
_LABEL = re.compile(
    r"""(?<![A-Za-z0-9])(?:
        (?:password|passwd|passphrase|passcode|pass|pwd
            |(?:api|secret|access|private)[ _\-\u2010-\u2015]?key|secret|token|bearer)["'`*]*\ *[:=]
      | bearer\ +(?=\S)
    )""",
    re.VERBOSE | re.IGNORECASE,
)
# Quote and list marks that may stand before a line of code.
_MARKS = re.compile(r"(?:\s*(?:>|[-*+\u2022]|\d{1,3}\.))*")
_TICKS = re.compile(r"`+")
_LIST_ITEM = re.compile(r"\s*(?:[-*+\u2022]|\d{1,3}\.)(?:\s|$)")
_CODE_LINE = re.compile(
    r"""\s*(?:
        (?:async\s+)?def\s+\w+\s*\(
      | class\s+\w+\s*[(:]
      | from\s+[\w.]+\s+import\b
      | import\s+[\w.]+(?:\s+as\s+\w+)?(?:\s*,\s*[\w.]+(?:\s+as\s+\w+)?)*\s*(?:\#.*)?$
      | (?:async\s+)?for\s+\(?\w+(?:\s*,\s*\w+)*\)?\s+in\s.*:\s*(?:\#.*)?$
      | (?:const|let|var)\s+\w+\s*=
      | >>> | \$\  | \#include\b
      | [\w.\[\]]+\s*=\s*\S
      | File\ " | Traceback\ )""",
    re.VERBOSE,
)

_LEADING = "([{<\"'"
_TRAILING = ")]}>\"'.,;:!?"
_SLASHED = frozenset(
    ["and/or", "w/o", "i/o", "n/a", "input/output", "read/write", "cpu/gpu", "train/test"]
)
_CODE_MARK = re.compile(r"[_()\[\]{}=$`]|::|->")
# Not only at the start: "key:sk-..." and quoted keys count too.
_KEY = re.compile(
    r"(?<![A-Za-z0-9])"
    r"(?:sk-|gsk_|AIza|ghp_|gho_|github_pat_|hf_|glpat-|AKIA|eyJ|xox[a-z]-)"
)
_LONG_RUN = re.compile(r"[A-Za-z0-9+]{20,}")
_HEX_RUN = re.compile(r"[0-9A-Fa-f-]{12,}")
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?!\d)")
_ACRONYM = re.compile(r"[a-z]{1,2}[A-Z]{2,5}s?")  # mRNA, kNN


def _clean(text: str) -> str:
    """NFKC, one kind of line break and space, and no invisible characters."""
    text = "\n".join(unicodedata.normalize("NFKC", text).splitlines())
    kept = []
    for char in text.replace("\t", "    "):
        category = unicodedata.category(char)
        if char == "\n" or category not in ("Cc", "Cf", "Cs"):
            kept.append(" " if category == "Zs" else char)
    return "".join(kept)


def _words(name: str) -> list[str]:
    return [word for word in _WORD_BREAK.split(name) if word]


def _private_pattern(private: Collection[str]) -> re.Pattern[str] | None:
    if not private:
        return None
    public = {"".join(_words(term)).casefold() for term in load_taxonomy().public_terms}
    names = []
    for name in private:
        cleaned = _clean(name).strip()
        words = _words(cleaned)
        joined = "".join(words).casefold()
        if len(cleaned) >= 4 and words and joined not in public:
            names.append((len(joined), f"{_SEPARATOR}*".join(map(re.escape, words))))
    if not names:
        return None
    longest_first = "|".join(pattern for _, pattern in sorted(names, reverse=True))
    return re.compile(rf"(?<![^\W_])(?:{longest_first})s?(?![^\W_])", re.IGNORECASE)


def holds_private(text: str, private: Collection[str]) -> bool:
    """Whether text holds one of these names, found the way redact() finds them."""
    pattern = _private_pattern(private)
    return pattern is not None and pattern.search(_clean(text)) is not None


def _drop_org_blocks(text: str) -> str:
    """Blank out #+begin_src blocks; one without an end runs to the end of the text."""
    inside = False
    lines = []
    for line in text.split("\n"):
        mark = line.lstrip(" >-").lower()
        inside = inside or mark.startswith("#+begin_src")
        lines.append("" if inside else line)
        inside = inside and not mark.startswith("#+end_src")
    return "\n".join(lines)


def _drop_fenced(text: str) -> str:
    """Blank out ``` and ~~~ blocks; one without an end runs to the end of the text.

    A fence inside a sentence may only be a mention of one, which would swap what is
    inside and outside. So if a block is still open at the end, everything from the
    first such fence goes.
    """
    fence = ""  # the run that opened the block we are in
    lines: list[str] = []
    cut: tuple[int, str] | None = None  # the text as it was at that first fence
    for line in text.split("\n"):
        if fence:
            # A later line closes the block only if it holds nothing but the fence.
            alone = line.lstrip(" >").rstrip()
            if len(alone) >= len(fence) and not alone.strip(fence[0]):
                fence = ""
            lines.append("")
            continue
        kept, start = [], 0
        for run in _FENCE.finditer(line):
            if not fence:
                fence = run[0]
                kept.append(line[start : run.start()])
                if cut is None and line[: run.start()].strip(" >"):
                    cut = len(lines), f"{_GAP}\n{_GAP}".join(kept) + _GAP
            elif run[0].startswith(fence):
                fence, start = "", run.end()
        if not fence:
            kept.append(line[start:])
        lines.append(f"{_GAP}\n{_GAP}".join(kept) + (_GAP if fence else ""))
    if fence and cut is not None:
        lines[cut[0] :] = [cut[1]]
    return "\n".join(lines)


def _drop_keys(text: str) -> str:
    """Delete -----BEGIN ...----- blocks; one without an end runs to the end of the text."""
    kept, start = [], 0
    while (begin := text.find("-----BEGIN", start)) >= 0:
        kept += [text[start:begin], _GAP]
        end = text.find("-----END", begin)
        if end < 0:
            return "".join(kept)
        line_end = text.find("\n", end)
        line_end = len(text) if line_end < 0 else line_end
        dashes = text.find("-----", end + len("-----END"), line_end)
        start = line_end if dashes < 0 else dashes + 5
    kept.append(text[start:])
    return "".join(kept)


def _cut_secret(line: str) -> str:
    """The line up to and including a word such as "password:"."""
    found = _LABEL.search(line)
    if found is None:
        return line
    # A line of code goes whole; cutting it first could hide that it is one.
    return "" if _is_code_line(line) else line[: found.end()]


def _is_word(char: str) -> bool:
    return char.isalnum() or char == "_"


def _paragraph(text: str, public: frozenset[str]) -> str:
    """Pair the backticks of one paragraph.

    A backtick is left where code was deleted, and beside a kept term that touches a
    word, so that nothing is glued to its neighbour; its token is deleted later.
    """
    runs = list(_TICKS.finditer(text))
    closers: dict[str, deque[int]] = {}
    for index, run in enumerate(runs):
        closers.setdefault(run[0], deque()).append(index)
    kept, done = [], 0
    for index, run in enumerate(runs):
        if run.start() < done:
            continue
        same = closers[run[0]]
        while same and same[0] <= index:
            same.popleft()
        if not same:
            # Which runs belong together is a guess now: drop from the first to the last.
            return f"{text[: runs[0].start()]}`{text[runs[-1].end() :]}"
        closer = runs[same[0]]
        content = text[run.end() : closer.start()].strip()
        if content in public:
            before = "`" if _is_word(text[run.start() - 1 : run.start()]) else ""
            after = "`" if _is_word(text[closer.end() : closer.end() + 1]) else ""
            content = f"{before}{content}{after}"
        else:
            content = "`"
        kept += [text[done : run.start()], content]
        done = closer.end()
    kept.append(text[done:])
    return "".join(kept)


def _inline_code(text: str, public: frozenset[str]) -> str:
    """Keep what is between backticks only if it is a public term."""
    return "".join(_paragraph(part, public) for part in _BLANK_LINES.split(text))


def _is_code_line(line: str) -> bool:
    if line.startswith("    ") and not _LIST_ITEM.match(line):
        return True
    if line.rstrip().endswith((";", "{", "}")) or _CODE_LINE.match(line) is not None:
        return True
    marks = _MARKS.match(line)
    return marks is not None and _CODE_LINE.match(line, marks.end()) is not None


def _is_secret(inner: str) -> bool:
    if _KEY.search(inner) or _IPV4.search(inner):
        return True
    for pattern in (_LONG_RUN, _HEX_RUN):
        for run in pattern.findall(inner):
            if any(c.isalpha() for c in run) and any(c.isdigit() for c in run):
                return True
    return False


def _is_dotted_name(inner: str) -> bool:
    if inner.startswith(".") and inner[1:2].isalpha():
        return True
    parts = inner.split(".")
    return any(part[:1].isalpha() for part in parts[1:]) and any(len(part) > 2 for part in parts)


def _has_hump(part: str) -> bool:
    """GraphStore, myLoader, HTTPServer."""
    if any(a.islower() and b.isupper() for a, b in pairwise(part)):
        return True
    return any(
        part[i : i + 2].isalpha()
        and part[i : i + 2].isupper()
        and part[i + 2 : i + 4].isalpha()
        and part[i + 2 : i + 4].islower()
        for i in range(len(part) - 3)
    )


def _judge(token: str, public: frozenset[str]) -> str | None:
    """The token as it may be kept, or None to delete it."""
    head = len(token) - len(token.lstrip(_LEADING))
    inner = token[head:].rstrip(_TRAILING)
    if not inner or inner in public:
        return token
    if len(inner) <= 200 and (paper := seed_id(inner)):
        return f"{token[:head]}arXiv:{paper}{token[head + len(inner) :]}"
    if "://" in inner or "@" in inner or inner.startswith(("www.", "--")):
        return None
    if ("/" in inner or "\\" in inner) and inner.casefold() not in _SLASHED:
        return None
    if _CODE_MARK.search(inner) or _is_secret(inner) or _is_dotted_name(inner):
        return None
    for part in inner.split("-"):
        if part not in public and not _ACRONYM.fullmatch(part) and _has_hump(part):
            return None
    return token


def _one_pass(text: str, private: re.Pattern[str] | None) -> str:
    public = load_taxonomy().public_terms
    text = _drop_keys(_drop_fenced(_drop_org_blocks(_clean(text))))
    # Before inline code is paired, or "`password:`" would go and leave the password.
    text = "\n".join(map(_cut_secret, text.split("\n")))
    text = _inline_code(text, public).replace(_GAP, "`")
    # Lines are judged before private names come out, or "def name(" would pass. A
    # backtick left above must not hide the start of a line of code.
    text = "\n".join(
        "" if _is_code_line(line) or _is_code_line(line.replace("`", "")) else line
        for line in text.split("\n")
    )
    masked = text
    if private is not None:
        # NUL marks a private character: _clean has removed any that were in the text.
        masked = private.sub(lambda found: re.sub(r"\S", "\0", found[0]), text)

    public |= PUBLIC_NAMES
    lines = []
    for line, marks in zip(text.split("\n"), masked.split("\n"), strict=True):
        words = []
        for found in re.finditer(r"\S+", marks):
            word = _judge(line[found.start() : found.end()], public)
            # A token that would go anyway goes whole: cutting the name out of
            # "name.py" or "lab/name" must not leave the rest behind.
            if word is not None and "\0" in found[0]:
                rest = found[0].replace("\0", "")
                word = _judge(rest, public) if rest else None
            if word is not None:
                words.append(word)
        lines.append(" ".join(words))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip("\n")


def redact(text: str, *, private: Collection[str] = ()) -> str:
    """The text without code, paths, code names, secrets or the private names."""
    pattern = _private_pattern(private)
    for _ in range(_MAX_PASSES):
        cleaned = _one_pass(text, pattern)
        if cleaned == text:
            return text
        text = cleaned
    return ""  # built to defeat the passes: keep nothing
