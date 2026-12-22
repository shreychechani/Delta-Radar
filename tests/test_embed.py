"""The embedding model: pinned download, checksums, no telemetry, vectors."""

import ast
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path
from typing import Any

import httpx2
import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

from delta_radar import embed
from delta_radar.sources import base

SRC = Path(__file__).resolve().parents[1] / "src"
LIBRARIES = ("onnxruntime", "fastembed", "huggingface_hub")
TELEMETRY_VARS = ("ORT_DISABLE_TELEMETRY", "HF_HUB_DISABLE_TELEMETRY", "HF_HUB_OFFLINE")

FAKE = {
    "model_optimized.onnx": b"onnx" * 500_000,  # more than one chunk
    "tokenizer.json": b'{"t": 1}',
    "tokenizer_config.json": b'{"c": 2}',
    "special_tokens_map.json": b'{"s": 3}',
    "config.json": b"{}",
}
CHECKSUM = (
    "The downloaded matching model did not match its checksum, so it was deleted. "
    "Run the command again."
)


def _failed(reason: str) -> str:
    return (
        f"The matching model could not be downloaded ({reason}). "
        "Check your connection and run the command again."
    )


def _table(files: dict[str, bytes]) -> tuple[tuple[str, int, str], ...]:
    return tuple((n, len(b), hashlib.sha256(b).hexdigest()) for n, b in files.items())


@pytest.fixture
def fake_files(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(embed, "FILES", _table(FAKE))


Handler = Callable[[httpx2.Request], httpx2.Response]


def _client(handler: Handler, seen: list[httpx2.Request] | None = None) -> httpx2.Client:
    def record(request: httpx2.Request) -> httpx2.Response:
        if seen is not None:
            seen.append(request)
        return handler(request)

    return httpx2.Client(transport=httpx2.MockTransport(record))


def _serve(files: dict[str, bytes]) -> Handler:
    return lambda request: httpx2.Response(200, content=files[request.url.path.split("/")[-1]])


def _fill(folder: Path, files: dict[str, bytes] = FAKE) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (folder / name).write_bytes(content)


def _nothing_left() -> bool:
    parent = embed.model_dir().parent
    return not parent.exists() or list(parent.iterdir()) == []


def test_file_table_is_the_pinned_one() -> None:
    assert [(name, size) for name, size, _ in embed.FILES] == [
        ("model_optimized.onnx", 66_465_124),
        ("tokenizer.json", 711_396),
        ("tokenizer_config.json", 1_242),
        ("special_tokens_map.json", 695),
        ("config.json", 706),
    ]
    assert embed.FILES[0][2] == "51f1bd0addd6e859e42c2c8021a5e5461385bb676a649f4b269aa445449f2431"
    assert all(len(sha) == 64 for _, _, sha in embed.FILES)
    assert embed.MODEL_ID == "bge-small-en-v1.5-onnx-Q@aa8f8b06"
    assert embed.DIMENSIONS == 384
    assert embed.model_dir() == (
        Path.home() / ".cache/delta/models/bge-small-en-v1.5-onnx-Q-aa8f8b06"
    )


@pytest.mark.usefixtures("fake_files")
def test_good_download() -> None:
    seen: list[httpx2.Request] = []
    assert not embed.model_ready()
    folder = embed.download_model(http_client=_client(_serve(FAKE), seen))
    assert folder == embed.model_dir()
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == FAKE
    assert embed.model_ready()
    assert embed.model_ready(folder)
    assert list(folder.parent.iterdir()) == [folder]
    commit = "aa8f8b060edb00e03bfdd08813a2949946c8ba55"
    assert [str(r.url) for r in seen] == [
        f"https://huggingface.co/qdrant/bge-small-en-v1.5-onnx-Q/resolve/{commit}/{name}"
        for name in FAKE
    ]


@pytest.mark.usefixtures("fake_files")
def test_default_client_follows_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "huggingface.co":
            location = f"https://files.example/{request.url.path.split('/')[-1]}"
            return httpx2.Response(302, headers={"Location": location})
        return _serve(FAKE)(request)

    asked: list[bool] = []

    def make_client(*, follow_redirects: bool = False) -> httpx2.Client:
        asked.append(follow_redirects)
        return httpx2.Client(
            transport=httpx2.MockTransport(handler), follow_redirects=follow_redirects
        )

    monkeypatch.setattr(base, "make_client", make_client)
    embed.download_model()
    assert asked == [True]
    assert embed.model_ready()


@pytest.mark.usefixtures("fake_files")
def test_existing_good_folder_sends_no_request() -> None:
    _fill(embed.model_dir())
    seen: list[httpx2.Request] = []
    assert embed.download_model(http_client=_client(_serve(FAKE), seen)) == embed.model_dir()
    assert seen == []


@pytest.mark.usefixtures("fake_files")
def test_broken_folder_is_replaced() -> None:
    _fill(embed.model_dir(), {**FAKE, "config.json": b"cut"})
    assert not embed.model_ready()
    embed.download_model(http_client=_client(_serve(FAKE)))
    assert embed.model_ready()


@pytest.mark.usefixtures("fake_files")
def test_another_process_finishing_first_keeps_its_copy() -> None:
    theirs = {name: b"x" * len(content) for name, content in FAKE.items()}

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("config.json"):
            _fill(embed.model_dir(), theirs)
        return _serve(FAKE)(request)

    folder = embed.download_model(http_client=_client(handler))
    assert (folder / "config.json").read_bytes() == theirs["config.json"]
    assert list(folder.parent.iterdir()) == [folder]


@pytest.mark.usefixtures("fake_files")
def test_good_copy_appearing_during_repair_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    _fill(embed.model_dir(), {**FAKE, "config.json": b"broken"})
    real_rename, calls = Path.rename, []

    def rename(self: Path, target: Path) -> Path:
        calls.append(self)
        if len(calls) == 1:
            return real_rename(self, target)  # fails: the broken folder is in the way
        _fill(target)  # another process got there between our delete and our rename
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", rename)
    folder = embed.download_model(http_client=_client(_serve(FAKE)))
    assert len(calls) == 2
    assert embed.model_ready(folder)
    assert list(folder.parent.iterdir()) == [folder]


@pytest.mark.usefixtures("fake_files")
def test_plain_file_at_the_model_path_is_replaced() -> None:
    folder = embed.model_dir()
    folder.parent.mkdir(parents=True)
    folder.write_text("not a folder")
    embed.download_model(http_client=_client(_serve(FAKE)))
    assert embed.model_ready()
    assert list(folder.parent.iterdir()) == [folder]


@pytest.mark.usefixtures("fake_files")
@pytest.mark.parametrize("target", ["folder", "file", "nothing"])
def test_symlink_at_the_model_path_is_replaced_not_followed(target: str, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    if target == "folder":
        _fill(elsewhere, {"keep.txt": b"mine"})
    elif target == "file":
        elsewhere.write_bytes(b"mine")
    folder = embed.model_dir()
    folder.parent.mkdir(parents=True)
    folder.symlink_to(elsewhere)
    embed.download_model(http_client=_client(_serve(FAKE)))
    assert embed.model_ready()
    assert not folder.is_symlink()
    if target == "folder":
        assert [(p.name, p.read_bytes()) for p in elsewhere.iterdir()] == [("keep.txt", b"mine")]
    elif target == "file":
        assert elsewhere.read_bytes() == b"mine"
    else:
        assert not elsewhere.exists()


@pytest.mark.usefixtures("fake_files")
@pytest.mark.parametrize(
    "served",
    [b"[]", b"{}" + b"more", b"{"],
    ids=["wrong hash", "too long", "cut off"],
)
def test_wrong_content_is_deleted(served: bytes) -> None:
    client = _client(_serve({**FAKE, "config.json": served}))
    with pytest.raises(embed.EmbedError) as caught:
        embed.download_model(http_client=client)
    assert str(caught.value) == CHECKSUM
    assert _nothing_left()


@pytest.mark.usefixtures("fake_files")
def test_too_long_file_stops_the_stream_early() -> None:
    sent: list[int] = []

    def endless() -> Any:
        for number in range(1_000):
            sent.append(number)
            yield b"x" * 65_536

    client = _client(lambda request: httpx2.Response(200, content=endless()))
    with pytest.raises(embed.EmbedError, match="checksum"):
        embed.download_model(http_client=client)
    assert len(sent) < 100


def _raise(error: Exception) -> Handler:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise error

    return handler


@pytest.mark.usefixtures("fake_files")
@pytest.mark.parametrize(
    ("handler", "reason"),
    [
        (lambda request: httpx2.Response(404), "HTTP 404"),
        (lambda request: httpx2.Response(302), "HTTP 302"),
        (_raise(httpx2.ConnectError("secret /path")), "ConnectError"),
        (_raise(httpx2.InvalidURL("bad")), "InvalidURL"),
        (
            lambda request: httpx2.Response(
                200, headers={"Content-Encoding": "gzip"}, content=iter([b"not gzip"])
            ),
            "DecodingError",
        ),
    ],
    ids=["404", "redirect without address", "transport", "bad url", "bad encoding"],
)
def test_failed_download(handler: Handler, reason: str) -> None:
    with pytest.raises(embed.EmbedError) as caught:
        embed.download_model(http_client=_client(handler))
    assert str(caught.value) == _failed(reason)
    assert caught.value.__context__ is None
    assert _nothing_left()


@pytest.mark.usefixtures("fake_files")
def test_unwritable_cache_is_an_embed_error() -> None:
    (Path.home() / ".cache").write_text("a file, not a folder")
    with pytest.raises(embed.EmbedError, match="could not be downloaded"):
        embed.download_model(http_client=_client(_serve(FAKE)))


@pytest.mark.usefixtures("fake_files")
def test_interrupt_leaves_no_partial_folder() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith("config.json"):
            raise KeyboardInterrupt
        return _serve(FAKE)(request)

    with pytest.raises(KeyboardInterrupt):
        embed.download_model(http_client=_client(handler))
    assert _nothing_left()


def test_paper_text() -> None:
    assert embed.paper_text("A title", "An abstract.") == "A title\nAn abstract."


@given(st.lists(st.floats(width=32, allow_nan=False), min_size=384, max_size=384))
def test_blob_round_trip(values: list[float]) -> None:
    vector = np.array(values, dtype=np.float32)
    blob = embed.to_blob(vector)
    assert len(blob) == 1_536
    assert blob == vector.astype("<f4").tobytes()
    back = embed.from_blob(blob)
    assert back.dtype == np.float32
    np.testing.assert_array_equal(back, vector)


@given(st.binary(max_size=3_100).filter(lambda b: len(b) != 1_536))
def test_blob_of_the_wrong_length(blob: bytes) -> None:
    with pytest.raises(embed.EmbedError):
        embed.from_blob(blob)


@pytest.mark.parametrize("vector", [np.zeros(3), np.zeros((1, 384)), np.array(["a"] * 384)])
def test_vector_of_the_wrong_kind(vector: np.ndarray) -> None:
    with pytest.raises(embed.EmbedError):
        embed.to_blob(vector)


def _fake_model(monkeypatch: pytest.MonkeyPatch, answer: Callable[[list[str]], Any]) -> None:
    class Model:
        def __init__(self, name: str, **kwargs: object) -> None:
            pass

        def embed(self, texts: list[str], batch_size: int) -> Any:
            yield from answer(texts)

    monkeypatch.setattr(embed, "_load_text_embedding", lambda: Model)


def test_embed_returns_unit_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_model(monkeypatch, lambda texts: [np.full(384, 2.0) for _ in texts])
    rows = embed.Embedder().embed(["a", "b"])
    assert rows.shape == (2, 384)
    assert rows.dtype == np.float32
    np.testing.assert_allclose(np.linalg.norm(rows, axis=1), 1.0, rtol=1e-6)
    assert embed.Embedder().embed([]).shape == (0, 384)


@pytest.mark.parametrize(
    "rows",
    [
        [np.ones(383)],
        [np.ones(384), np.ones(384)],  # one text, two rows
        [],
        [np.full(384, np.nan)],
        [np.full(384, np.inf)],
        [np.zeros(384)],
    ],
)
def test_unusable_answer(monkeypatch: pytest.MonkeyPatch, rows: list[np.ndarray]) -> None:
    _fake_model(monkeypatch, lambda texts: rows)
    with pytest.raises(embed.EmbedError, match="unusable answer"):
        embed.Embedder().embed(["a"])


def _boom(*args: object) -> Any:
    raise ValueError("library text /secret")


def test_load_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(embed, "_load_text_embedding", _boom)
    with pytest.raises(embed.EmbedError) as caught:
        embed.Embedder(tmp_path / "m")
    assert str(caught.value) == (
        "The matching model could not be loaded (ValueError). "
        f"Delete {tmp_path / 'm'} and run the command again."
    )
    assert caught.value.__context__ is None


def test_failure_while_embedding(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_model(monkeypatch, _boom)
    with pytest.raises(embed.EmbedError, match=r"could not be loaded \(ValueError\)") as caught:
        embed.Embedder().embed(["a"])
    assert caught.value.__context__ is None


FAKE_ONNXRUNTIME = f"""
import os, record
record.LOG["onnxruntime"] = {{n: os.environ.get(n) for n in {TELEMETRY_VARS!r}}}
def disable_telemetry_events():
    record.LOG["disabled"] = True
"""
FAKE_FASTEMBED = f"""
import os, record
record.LOG["fastembed"] = {{n: os.environ.get(n) for n in {TELEMETRY_VARS!r}}}
record.LOG["disabled_before_fastembed"] = record.LOG.get("disabled", False)
class TextEmbedding:
    def __init__(self, model_name, **kwargs):
        record.LOG["args"] = [model_name, kwargs]
"""
SCRIPT = f"""
import json, sys
import delta_radar.embed as embed
early = [name for name in {LIBRARIES!r} if name in sys.modules]
embed.Embedder()
import record
print(json.dumps({{**record.LOG, "early": early}}))
"""


def test_telemetry_is_off_before_any_library_loads(tmp_path: Path) -> None:
    fakes = tmp_path / "fakes"
    for package, code in (("onnxruntime", FAKE_ONNXRUNTIME), ("fastembed", FAKE_FASTEMBED)):
        (fakes / package).mkdir(parents=True)
        (fakes / package / "__init__.py").write_text(code)
    (fakes / "record.py").write_text("LOG = {}\n")
    env = {k: v for k, v in os.environ.items() if k not in TELEMETRY_VARS}
    env["PYTHONPATH"] = os.pathsep.join([str(fakes), str(SRC)])
    done = subprocess.run([sys.executable, "-c", SCRIPT], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    log = json.loads(done.stdout)
    on = dict.fromkeys(TELEMETRY_VARS, "1")
    assert log["early"] == []
    assert log["onnxruntime"] == on
    assert log["fastembed"] == on
    assert log["disabled_before_fastembed"] is True
    folder = tmp_path / ".cache/delta/models/bge-small-en-v1.5-onnx-Q-aa8f8b06"
    assert log["args"] == [
        "BAAI/bge-small-en-v1.5",
        {
            "cache_dir": str(folder.parent),
            "providers": ["CPUExecutionProvider"],
            "specific_model_path": str(folder),
        },
    ]


def _imported(tree: ast.AST) -> set[str]:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            names.add((node.module or "").split(".")[0])
    return names


def test_only_embed_imports_the_model_libraries() -> None:
    for path in SRC.rglob("*.py"):
        found = _imported(ast.parse(path.read_text())) & set(LIBRARIES)
        assert not found or path == SRC / "delta_radar/embed.py", path


def test_onnxruntime_is_below_1_29() -> None:
    major, minor = version("onnxruntime").split(".")[:2]
    assert (int(major), int(minor)) < (1, 29)


@pytest.mark.network
@pytest.mark.slow
def test_real_model() -> None:
    folder = embed.download_model()
    rows = embed.Embedder(folder).embed(
        [
            "Reranking retrieved passages with cross-encoders improves search precision.",
            "We train a listwise reranker that reorders candidate documents for retrieval.",
            "Protein folding pathways are resolved with molecular dynamics simulations.",
        ]
    )
    close, far = float(rows[0] @ rows[1]), float(max(rows[0] @ rows[2], rows[1] @ rows[2]))
    size = sum(path.stat().st_size for path in folder.iterdir())
    print(f"\nfolder={folder}\nbytes={size} shape={rows.shape} close={close:.4f} far={far:.4f}")
    assert close > far
