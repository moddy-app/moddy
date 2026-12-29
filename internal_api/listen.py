"""
Listening socket of the internal API.

Railway's private network (``*.railway.internal``) resolves to IPv6 only in
environments created before 16 October 2025, while the public domain and the
health check arrive over IPv4: the server has to accept both.

``host=`` cannot express that: asyncio sets ``IPV6_V6ONLY`` on the socket it
creates for ``::``, which drops IPv4. So the socket is built here and handed
to uvicorn.
"""

import logging
import socket

logger = logging.getLogger("moddy.internal_api.listen")


def listening_socket(port: int) -> socket.socket:
    """One socket for IPv4 and IPv6 on ``port``; IPv4 only when the host has no IPv6."""
    if socket.has_dualstack_ipv6():
        try:
            return socket.create_server(("::", port), family=socket.AF_INET6, dualstack_ipv6=True)
        except OSError as exc:
            logger.warning("No dual-stack socket on port %s (%s): IPv4 only", port, exc)
    return socket.create_server(("0.0.0.0", port))
