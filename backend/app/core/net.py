"""Outbound network checks shared by every component that calls URLs.

The Browser agent (URLs chosen by a model) and REST tools (URLs built from
operator configuration and model arguments) both refuse hosts that resolve
to non-public addresses: loopback, private ranges, link-local (including
cloud metadata endpoints) and other reserved ranges.

Known gap: the address is checked before the HTTP client connects, so DNS
rebinding between the check and the connection is not prevented. Allowlists
of hosts remain the main control.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable

Resolver = Callable[[str], Awaitable[list[str]]]


class UnsafeHostError(ValueError):
    """The host cannot be resolved, or resolves to a non-public address."""


async def system_resolver(host: str) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return sorted({info[4][0] for info in infos})


async def ensure_public_host(host: str, resolver: Resolver = system_resolver) -> None:
    """Raise :class:`UnsafeHostError` unless every address of ``host`` is public."""
    try:
        addresses = await resolver(host)
    except OSError as exc:
        raise UnsafeHostError(f"cannot resolve {host!r}") from exc
    if not addresses:
        raise UnsafeHostError(f"cannot resolve {host!r}")
    for address in addresses:
        if not ipaddress.ip_address(address.split("%")[0]).is_global:
            raise UnsafeHostError(f"host {host!r} resolves to a non-public address")
