"""API/CLI <-> eBPF tracer handshake: both sides prove they hold the token, never sending it.

client: ``<cnonce>``  ->  tracer: ``<snonce> <proof("tracer", cnonce, snonce)>``
client: ``<proof("client", cnonce, snonce, command)> <command>``  ->  tracer: one JSON line
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import secrets
from typing import Any

MAX_LINE = 512  # longest handshake line
MAX_REPLY_BYTES = 16 * 1024 * 1024


class TracerAuthError(ValueError):
    """The other end did not prove it holds the token, or sent an unusable reply."""


def proof(token: str, *parts: bytes) -> bytes:
    """Hex HMAC-SHA256 of the NUL-joined parts; the first part names the prover's role."""
    return hmac.new(token.encode(), b"\0".join(parts), hashlib.sha256).hexdigest().encode()


async def _exchange(host: str, port: int, token: str, command: bytes, limit: int) -> Any:
    reader, writer = await asyncio.open_connection(host, port, limit=limit)
    try:
        cnonce = secrets.token_hex(32).encode()
        writer.write(cnonce + b"\n")
        await writer.drain()
        hello = (await reader.readline()).split()
        if len(hello) != 2 or not hmac.compare_digest(
            hello[1], proof(token, b"tracer", cnonce, hello[0])
        ):
            raise TracerAuthError("the listener did not prove it holds the tracer token")
        mac = proof(token, b"client", cnonce, hello[0], command)
        writer.write(mac + b" " + command + b"\n")
        await writer.drain()
        return json.loads(await reader.readline())
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass


async def request(
    host: str,
    port: int,
    token: str,
    command: str,
    timeout: float = 2.0,  # noqa: ASYNC109 - bounds the whole exchange
    limit: int = MAX_REPLY_BYTES,
) -> dict[str, Any]:
    """Authenticate the tracer, then send ``command``; its reply dict.

    Raises OSError/TimeoutError if unreachable, ValueError (incl. TracerAuthError) otherwise.
    """
    if not token:
        raise TracerAuthError("no tracer token")
    reply = await asyncio.wait_for(
        _exchange(host, port, token, command.encode(), limit), timeout=timeout
    )
    if not isinstance(reply, dict):
        raise TracerAuthError("unexpected reply from the tracer")
    return reply
