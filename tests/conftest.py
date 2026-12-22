"""Test safety net: no real network, no real home folder, no real model keys."""

import ipaddress
import os
import socket
from pathlib import Path
from typing import Any

import pytest

MODEL_KEY_VARS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY")


@pytest.fixture(autouse=True)
def _isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    for name in MODEL_KEY_VARS:
        monkeypatch.delenv(name, raising=False)


def _blocked(*args: object, **kwargs: object) -> None:
    raise RuntimeError("network is blocked in tests")


def _is_loopback(host: object) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if host is None or host == "localhost":
        return True
    try:
        return ipaddress.ip_address(str(host)).is_loopback
    except ValueError:
        return False


_real_getaddrinfo = socket.getaddrinfo


def _loopback_getaddrinfo(host: object, *args: Any, **kwargs: Any) -> Any:
    if not _is_loopback(host):
        _blocked()
    return _real_getaddrinfo(host, *args, **kwargs)  # pyright: ignore[reportArgumentType]


@pytest.fixture(autouse=True)
def _no_network(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.node.get_closest_marker("network") is None:
        for method in ("connect", "connect_ex", "sendto"):
            monkeypatch.setattr(socket.socket, method, _blocked)
        monkeypatch.setattr(socket, "getaddrinfo", _loopback_getaddrinfo)


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    if os.environ.get("DELTA_LIVE_TESTS") == "1":
        return
    skip = pytest.mark.skip(reason="real network; set DELTA_LIVE_TESTS=1")
    for item in items:
        if item.get_closest_marker("network") is not None:
            item.add_marker(skip)
