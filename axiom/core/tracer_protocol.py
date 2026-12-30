"""API/CLI <-> eBPF tracer handshake: both sides prove they hold the token, never sending it.

Nonces are 64 lower-case hex digits.

client: ``<cnonce>``  ->  tracer: ``<snonce> <proof("tracer", cnonce, snonce)>``
client: ``<proof("client", cnonce, snonce, command)> <command>``  ->  tracer: one JSON line
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
import secrets
from typing import Any

MAX_LINE = 512  # longest handshake line
MAX_REPLY_BYTES = 16 * 1024 * 1024


_NONCE = re.compile(rb"[0-9a-f]{64}")


class TracerAuthError(ValueError):
    """The other end did not prove it holds the token, or sent an unusable reply."""


def proof(token: str, *parts: bytes) -> bytes:
    """Hex HMAC-SHA256 of the NUL-joined parts; the first part names the prover's role."""
    return hmac.new(token.encode(), b"\0".join(parts), hashlib.sha256).hexdigest().encode()


def is_nonce(value: bytes) -> bool:
    """Fixed format, so no peer can put a NUL into the NUL-joined MAC input."""
    return _NONCE.fullmatch(value) is not None


async def _read_reply(reader: asyncio.StreamReader, limit: int) -> bytes:
    """One reply line of at most ``limit`` bytes (the stream's own limit is MAX_LINE)."""
    data = bytearray()
    while chunk := await reader.read(65536):
        data += chunk
        if len(data) > limit:
            raise TracerAuthError("reply from the tracer is too long")
        if chunk.endswith(b"\n"):
            return bytes(data)
    raise ConnectionResetError("the tracer closed the connection before replying")


async def _exchange(host: str, port: int, token: str, command: bytes, limit: int) -> bytes:
    reader, writer = await asyncio.open_connection(host, port, limit=MAX_LINE)
    try:
        cnonce = secrets.token_hex(32).encode()
        writer.write(cnonce + b"\n")
        await writer.drain()
        line = await reader.readline()  # ValueError beyond MAX_LINE
        if not line:
            raise ConnectionResetError("the listener closed the connection without answering")
        hello = line.split()
        if (
            len(hello) != 2
            or not is_nonce(hello[0])
            or not hmac.compare_digest(hello[1], proof(token, b"tracer", cnonce, hello[0]))
        ):
            raise TracerAuthError("the listener did not prove it holds the tracer token")
        mac = proof(token, b"client", cnonce, hello[0], command)
        writer.write(mac + b" " + command + b"\n")
        await writer.drain()
        return await _read_reply(reader, limit)
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass


def decode_reply(data: bytes) -> dict[str, Any]:
    """Parse a reply line. CPU-bound for ``events``: keep it off the event loop."""
    reply = json.loads(data)
    if not isinstance(reply, dict):
        raise TracerAuthError("unexpected reply from the tracer")
    return reply


async def request(
    host: str,
    port: int,
    token: str,
    command: str,
    timeout: float = 2.0,  # noqa: ASYNC109 - bounds the whole exchange
    limit: int = MAX_REPLY_BYTES,
) -> bytes:
    """Authenticate the tracer, then send ``command``; its raw reply line (see ``decode_reply``).

    Raises OSError/TimeoutError if unreachable or cut off, ValueError (incl. TracerAuthError)
    otherwise.
    """
    if not token:
        raise TracerAuthError("no tracer token")
    return await asyncio.wait_for(
        _exchange(host, port, token, command.encode(), limit), timeout=timeout
    )
