"""
Is the Mac offline? Answers True only when it's certain (no network, or names can't be looked up).
A slow or odd network counts as online, so a request that could still succeed is never given up on.
"""
from __future__ import annotations

import asyncio
import errno
import os
import socket

HOSTS = ("api.anthropic.com", "api.groq.com")       # the ones BLINK talks to anyway; nothing is sent
NO_NETWORK = {errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN, errno.EADDRNOTAVAIL}


async def _unreachable(host: str) -> bool:
    """True if this host certainly can't be reached from here."""
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return True
    for family, kind, proto, _, addr in infos:
        with socket.socket(family, kind, proto) as s:
            s.setblocking(False)
            try:
                await loop.sock_connect(s, addr)
                return False
            except OSError as e:
                if e.errno not in NO_NETWORK:
                    return False                    # refused, reset...: there is a network
    return True


async def is_offline(timeout: float = 1.0) -> bool:
    if any(os.environ.get(k) for k in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy")):
        return False                                # behind a proxy a direct check proves nothing
    checks = asyncio.gather(*(_unreachable(h) for h in HOSTS))
    try:
        return all(await asyncio.wait_for(checks, timeout))
    except (TimeoutError, OSError):
        return False
