"""The internal API must answer on IPv4 and on IPv6 (Railway's private network)."""

import socket

import pytest

from internal_api.listen import listening_socket, listening_sockets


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


def _free_port() -> int:
    sock = listening_socket(0)
    port = sock.getsockname()[1]
    sock.close()
    return port


def test_listens_on_the_public_and_the_backend_port():
    ports = [_free_port(), _free_port()]
    sockets = listening_sockets(*ports)
    try:
        for port in ports:
            _connect("127.0.0.1", port)
    finally:
        for sock in sockets:
            sock.close()


def test_one_socket_when_both_ports_are_the_same():
    sockets = listening_sockets(0, 0)
    try:
        assert len(sockets) == 1
    finally:
        sockets[0].close()


def test_a_busy_backend_port_does_not_stop_the_api():
    taken = listening_socket(0)
    sockets = []
    try:
        sockets = listening_sockets(_free_port(), taken.getsockname()[1])
        assert len(sockets) == 1
    finally:
        taken.close()
        for sock in sockets:
            sock.close()
