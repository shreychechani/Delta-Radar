"""The guards in conftest.py: no real network, no real home folder, no real keys."""

import os
import socket
from pathlib import Path

import pytest

pytest_plugins = ["pytester"]

INNER_TEST = """
import socket

import pytest


@pytest.mark.network
def test_live():
    assert socket.socket.connect.__name__ == "connect"
"""


KEYS_TEST = """
import os


def test_keys_are_absent():
    keys = ["ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY"]

    assert [key for key in keys if key in os.environ] == []
"""


def make_inner(pytester: pytest.Pytester, test_source: str = INNER_TEST) -> None:
    pytester.makeconftest(Path(__file__).with_name("conftest.py").read_text(encoding="utf-8"))
    pytester.makeini("[pytest]\nmarkers =\n    network: real network\n")
    pytester.makepyfile(test_source)


def test_socket_connect_raises_in_a_normal_test():
    with socket.socket() as sock, pytest.raises(RuntimeError, match="network is blocked in tests"):
        sock.connect(("127.0.0.1", 9))


def test_socket_connect_ex_raises_in_a_normal_test():
    with socket.socket() as sock, pytest.raises(RuntimeError, match="network is blocked in tests"):
        sock.connect_ex(("127.0.0.1", 9))


def test_socket_sendto_raises_in_a_normal_test():
    with (
        socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock,
        pytest.raises(RuntimeError, match="network is blocked in tests"),
    ):
        sock.sendto(b"x", ("127.0.0.1", 9))


def test_dns_lookup_raises_but_loopback_lookup_works():
    with pytest.raises(RuntimeError, match="network is blocked in tests"):
        socket.getaddrinfo("example.invalid", 443)

    for host in (None, "localhost", "127.0.0.1", "::1"):
        assert socket.getaddrinfo(host, 80)


def test_home_is_a_temporary_folder(tmp_path: Path):
    assert Path.home() == tmp_path
    assert os.environ["USERPROFILE"] == str(tmp_path)


def test_model_keys_are_removed(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch):
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.setenv(name, "DRADARCANARY")
    make_inner(pytester, KEYS_TEST)

    pytester.runpytest("--strict-markers").assert_outcomes(passed=1)


@pytest.mark.parametrize("value", [None, "0", "true"])
def test_network_tests_are_skipped_by_default(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, value: str | None
):
    if value is None:
        monkeypatch.delenv("DELTA_LIVE_TESTS", raising=False)
    else:
        monkeypatch.setenv("DELTA_LIVE_TESTS", value)

    make_inner(pytester)

    pytester.runpytest("--strict-markers").assert_outcomes(skipped=1)


def test_network_tests_run_unblocked_when_enabled(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("DELTA_LIVE_TESTS", "1")
    make_inner(pytester)

    # A new process, so this test's own socket block does not carry into the inner run.
    pytester.runpytest_subprocess("--strict-markers").assert_outcomes(passed=1)
