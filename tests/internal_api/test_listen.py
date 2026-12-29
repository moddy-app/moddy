"""The internal API must answer on IPv4 and on IPv6 (Railway's private network)."""

import socket

import pytest

from internal_api.listen import listening_socket


def _connect(host: str, port: int) -> None:
    socket.create_connection((host, port), timeout=2).close()


@pytest.mark.skipif(not socket.has_dualstack_ipv6(), reason="no IPv6 on this host")
def test_one_socket_accepts_ipv4_and_ipv6():
    sock = listening_socket(0)
    try:
        port = sock.getsockname()[1]
        _connect("127.0.0.1", port)
        _connect("::1", port)
    finally:
        sock.close()


def test_ipv4_only_host_still_listens(monkeypatch):
    monkeypatch.setattr(socket, "has_dualstack_ipv6", lambda: False)
    sock = listening_socket(0)
    try:
        assert sock.family == socket.AF_INET
        _connect("127.0.0.1", sock.getsockname()[1])
    finally:
        sock.close()
