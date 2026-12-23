"""Reading YAML from files that may be hostile.

Every value stays text: PyYAML's normal loader reads the arXiv ID 2410.12340 as a number
and turns it into 2410.1234, a different paper. Tags are ignored, aliases and repeated
keys are refused, and errors never hold text from the file.
"""

from collections.abc import Hashable
from typing import Any

import yaml

_MAX_BYTES = 64 * 1024


class YamlError(Exception):
    """The file can't be used. The message is a line number and a fixed reason."""


class _Refused(yaml.MarkedYAMLError):
    """Valid YAML that we don't accept. Its problem is one of our fixed reasons."""


class _Loader(yaml.BaseLoader):
    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.AliasEvent):
            mark = self.peek_event().start_mark
            raise _Refused(problem="aliases are not supported", problem_mark=mark)
        return super().compose_node(parent, index)

    def construct_mapping(self, node: Any, deep: bool = False) -> dict[Any, Any]:
        seen = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=True)
            if not isinstance(key, Hashable):
                break  # refused by the parent class
            if key in seen:
                mark = key_node.start_mark
                raise _Refused(problem="this key appears twice", problem_mark=mark)
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def load_yaml(text: str) -> object:
    """The one document in text, built from dicts, lists and strings. None if it is empty."""
    if len(text.encode("utf-8", "surrogatepass")) > _MAX_BYTES:
        raise YamlError("is too large")
    reason, mark = "is not valid YAML", None
    try:
        loader = _Loader(text)  # already reads: refuses unprintable characters
        try:
            return loader.get_single_data()
        finally:
            loader.dispose()
    except _Refused as error:
        reason, mark = str(error.problem), error.problem_mark
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
    except (RecursionError, ValueError, OverflowError):  # OverflowError: "\UFFFFFFFF"
        pass
    # Outside the except blocks, so the library's error, which quotes the file, isn't attached.
    raise YamlError(reason if mark is None else f"line {mark.line + 1}: {reason}")
