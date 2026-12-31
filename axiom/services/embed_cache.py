"""On-disk cache of document embeddings, shared by the CLI and the server."""

from __future__ import annotations

import hashlib
import logging
import os
import struct
import tempfile
import zlib
from collections.abc import Sequence
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

# magic, dimension, CRC32 of the float32 payload
_HEADER = struct.Struct("<4sII")
_MAGIC = b"AXE1"


def _decode(raw: bytes) -> list[float] | None:
    """The vector of one entry, or None for anything truncated, altered or not finite."""
    if len(raw) <= _HEADER.size:
        return None
    magic, dim, crc = _HEADER.unpack_from(raw)
    body = raw[_HEADER.size :]
    if magic != _MAGIC or len(body) != 4 * dim or zlib.crc32(body) != crc:
        return None
    vector = np.frombuffer(body, dtype="<f4")
    return vector.tolist() if np.isfinite(vector).all() else None


def _path(root: Path, tag: str, text: str) -> Path:
    """Entry for one exact input in one vector space (``tag`` = provider, model, prefix)."""
    digest = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
    key = hashlib.sha256(f"{tag}\0{digest}".encode()).hexdigest()
    return root / key[:2] / key


def load(root: Path, tag: str, texts: Sequence[str]) -> list[list[float] | None]:
    """The stored vector for each text, None where there is none (or the entry is damaged)."""
    out: list[list[float] | None] = []
    for text in texts:
        path = _path(root, tag, text)
        try:
            vector = _decode(path.read_bytes())
            if vector is not None:
                os.utime(path)  # recently used entries survive pruning, even on noatime mounts
        except OSError:
            vector = None
        out.append(vector)
    return out


def store(root: Path, tag: str, items: Sequence[tuple[str, list[float]]]) -> int:
    """Write (text, vector) entries atomically; returns the bytes written."""
    written = 0
    for text, vector in items:
        path = _path(root, tag, text)
        tmp = ""
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
            with os.fdopen(fd, "wb") as fh:
                body = np.asarray(vector, dtype="<f4").tobytes()
                written += fh.write(_HEADER.pack(_MAGIC, len(vector), zlib.crc32(body)) + body)
            os.replace(tmp, path)  # readers never see a partial entry
        except OSError as exc:
            logger.warning("Embedding cache write failed: %s", exc)
            if tmp:
                Path(tmp).unlink(missing_ok=True)
            break
    return written
