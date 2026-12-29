"""
Listening socket of the internal API.

Railway's private network (``*.railway.internal``) resolves to IPv6 only in
environments created before 16 October 2025, while the public domain and the
health check arrive over IPv4: the server has to accept both.

``host=`` cannot express that: asyncio sets ``IPV6_V6ONLY`` on the socket it
creates for ``::``, which drops IPv4. So the socket is built here and handed
to uvicorn.

The port matters too: the backend calls the bot on 3000, while Railway gives a
service with a public domain its own ``PORT`` (8080 in production). The API
listens on both.
"""

import errno
import logging
import socket

logger = logging.getLogger("moddy.internal_api.listen")

# Windows reports its own code for a busy port.
_PORT_BUSY = {errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", errno.EADDRINUSE)}


def listening_sockets(port: int, private_port: int) -> list[socket.socket]:
    """Sockets for ``port`` (the public one) and ``private_port`` (the backend's).

    Failing on ``port`` raises; failing on the second one only costs the backend
    link, so it is logged and the API still starts.
    """
    sockets = [listening_socket(port)]
    if private_port != port:
        try:
            sockets.append(listening_socket(private_port))
        except OSError as exc:
            logger.warning("Cannot listen on port %s too, the backend may not reach the bot: %s",
                           private_port, exc)
    return sockets


def listening_socket(port: int) -> socket.socket:
    """One socket for IPv4 and IPv6 on ``port``; IPv4 only when the host has no IPv6."""
    if socket.has_dualstack_ipv6():
        try:
            return socket.create_server(("::", port), family=socket.AF_INET6, dualstack_ipv6=True)
        except OSError as exc:
            # A busy port is not a missing IPv6: Windows would let IPv4 share it.
            if exc.errno in _PORT_BUSY:
                raise
            logger.warning("No dual-stack socket on port %s (%s): IPv4 only", port, exc)
    return socket.create_server(("0.0.0.0", port))
