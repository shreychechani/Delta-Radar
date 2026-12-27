"""Matching vectors from a pinned local model. No telemetry, nothing leaves the machine.

fastembed can't pin a model version, so we fetch the files ourselves, check each one and
hand it the folder.
"""

import hashlib
import os
import shutil
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx2
import numpy as np

from delta_radar.sources import base
from delta_radar.store import default_db_path

MODEL_ID = "bge-small-en-v1.5-onnx-Q@aa8f8b06"  # stored in embeddings.model
DIMENSIONS = 384

_URL = (
    "https://huggingface.co/qdrant/bge-small-en-v1.5-onnx-Q/resolve/"
    "aa8f8b060edb00e03bfdd08813a2949946c8ba55/"
)
_NAME = "BAAI/bge-small-en-v1.5"

# name, bytes, SHA-256
FILES: tuple[tuple[str, int, str], ...] = (
    (
        "model_optimized.onnx",
        66_465_124,
        "51f1bd0addd6e859e42c2c8021a5e5461385bb676a649f4b269aa445449f2431",
    ),
    (
        "tokenizer.json",
        711_396,
        "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
    ),
    (
        "tokenizer_config.json",
        1_242,
        "0b29c7bfc889e53b36d9dd3e686dd4300f6525110eaa98c76a5dafceb2029f53",
    ),
    (
        "special_tokens_map.json",
        695,
        "5d5b662e421ea9fac075174bb0688ee0d9431699900b90662acd44b2a350503a",
    ),
    ("config.json", 706, "13582bcf2effc85b7bf3d3f5532e686bc1c9ce86bb009d10f0ec33cbe92299dd"),
)

_QUIET = ("ORT_DISABLE_TELEMETRY", "HF_HUB_DISABLE_TELEMETRY", "HF_HUB_OFFLINE")

_BAD_CHECKSUM = (
    "The downloaded matching model did not match its checksum, so it was deleted. "
    "Run the command again."
)


class EmbedError(Exception):
    """Printed in the terminal. It may hold a path: never return it from an MCP tool."""

    warnings: tuple[str, ...] = ()
    """What a refresh had to say before the model failed."""


def model_dir() -> Path:
    return default_db_path().parent / "models" / MODEL_ID.replace("@", "-")


def model_ready(folder: Path | None = None) -> bool:
    """All files there, with the right sizes. Checksums are checked at download."""
    folder = folder or model_dir()
    try:
        return all(
            (folder / name).is_file() and (folder / name).stat().st_size == size
            for name, size, _ in FILES
        )
    except OSError:
        return False


def _fetch(client: httpx2.Client, folder: Path, name: str, size: int, sha256: str) -> None:
    digest, got = hashlib.sha256(), 0
    with client.stream("GET", _URL + name, follow_redirects=True) as response:
        if response.status_code != 200:
            raise EmbedError(_download_failed(f"HTTP {response.status_code}"))
        with (folder / name).open("wb") as file:
            for chunk in response.iter_bytes(65_536):
                got += len(chunk)
                if got > size:
                    raise EmbedError(_BAD_CHECKSUM)
                digest.update(chunk)
                file.write(chunk)
    if got != size or digest.hexdigest() != sha256:
        raise EmbedError(_BAD_CHECKSUM)


def _download_failed(reason: str) -> str:
    return (
        f"The matching model could not be downloaded ({reason}). "
        "Check your connection and run the command again."
    )


def _move_into_place(staging: Path, folder: Path) -> None:
    """Rename staging to folder, replacing a broken copy. A good one is another process's."""
    try:
        staging.rename(folder)
        return
    except OSError:
        if model_ready(folder):
            return
    if folder.is_symlink() or folder.is_file():
        folder.unlink()  # the link itself, never what it points to
    else:
        shutil.rmtree(folder)
    try:
        staging.rename(folder)
    except OSError:
        if not model_ready(folder):
            raise


def _download_into(client: httpx2.Client, folder: Path) -> None:
    folder.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".download-", dir=folder.parent))
    try:
        for name, size, sha256 in FILES:
            _fetch(client, staging, name, size, sha256)
        _move_into_place(staging, folder)
    finally:
        shutil.rmtree(staging, ignore_errors=True)  # gone already after a rename


def download_model(*, http_client: httpx2.Client | None = None) -> Path:
    """Fetch the pinned files once. The folder appears complete and checked, or not at all."""
    folder = model_dir()
    if model_ready(folder):
        return folder
    # Raise outside the except block: a library error must not stay attached.
    try:
        if http_client is None:
            # Hugging Face redirects to its file servers; the checksum is what we trust.
            with base.make_client(follow_redirects=True) as client:
                _download_into(client, folder)
        else:
            _download_into(http_client, folder)
    except EmbedError:
        raise
    except Exception as error:
        problem = type(error).__name__
    else:
        return folder
    raise EmbedError(_download_failed(problem))


def paper_text(title: str, abstract: str) -> str:
    return f"{title}\n{abstract}"


def to_blob(vector: np.ndarray) -> bytes:
    """Little-endian float32, 1,536 bytes."""
    if vector.shape != (DIMENSIONS,) or vector.dtype.kind != "f":
        raise EmbedError("A matching vector has the wrong shape or type.")
    return vector.astype("<f4").tobytes()


def from_blob(blob: bytes) -> np.ndarray:
    if len(blob) != DIMENSIONS * 4:
        raise EmbedError("A stored matching vector is damaged.")
    return np.frombuffer(blob, dtype="<f4").astype(np.float32)


def _load_text_embedding() -> Any:
    """The only import of the model libraries. The order matters: telemetry off first."""
    for name in _QUIET:  # read by the libraries when they are imported
        os.environ[name] = "1"
    import onnxruntime

    onnxruntime.disable_telemetry_events()  # Windows
    from fastembed import TextEmbedding

    return TextEmbedding


class Embedder:
    def __init__(self, folder: Path | None = None) -> None:
        self._folder = folder or model_dir()
        try:
            self._model = _load_text_embedding()(
                _NAME,
                cache_dir=str(self._folder.parent),
                providers=["CPUExecutionProvider"],
                specific_model_path=str(self._folder),
            )
        except Exception as error:
            problem = type(error).__name__
        else:
            return
        raise self._load_failed(problem)

    def _load_failed(self, problem: str) -> EmbedError:
        return EmbedError(
            f"The matching model could not be loaded ({problem}). "
            f"Delete {self._folder} and run the command again."
        )

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        """Shape (n, 384), float32, every row of length 1."""
        if not texts:
            return np.empty((0, DIMENSIONS), dtype=np.float32)
        try:
            rows = np.asarray(list(self._model.embed(list(texts), batch_size=64)), np.float32)
        except Exception as error:
            problem = type(error).__name__
        else:
            if rows.shape == (len(texts), DIMENSIONS) and np.isfinite(rows).all():
                lengths = np.linalg.norm(rows, axis=1, keepdims=True)
                if (lengths > 0).all():
                    return rows / lengths
            raise EmbedError(
                f"The matching model gave an unusable answer. "
                f"Delete {self._folder} and run the command again."
            )
        raise self._load_failed(problem)
