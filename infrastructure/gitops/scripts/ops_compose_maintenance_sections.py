"""Bounded section framing inside an authenticated maintenance archive.

Consumers must use disposable restore targets: section integrity is established
only after each trailer and the entire archive has already been authenticated.
"""

import hashlib
import struct

MAGIC = b"GOVBIZ-COMPOSE-SECTIONS-1\n"
NAMES = ("metadata", "mysql", "results", "evidence", "prefect")
CHUNK = 64 * 1024
MAX_BYTES = 512 * 1024 * 1024


def pack_sections(sections):
    if not isinstance(sections, (list, tuple)) or tuple(name for name, _ in sections) != NAMES:
        raise ValueError("Expected all maintenance sections in their fixed order")
    yield MAGIC
    total = 0
    for name, chunks in sections:
        encoded = name.encode("ascii")
        yield struct.pack(">B", len(encoded)) + encoded
        digest = hashlib.sha256()
        size = 0
        for chunk in chunks:
            if not isinstance(chunk, bytes) or not 0 < len(chunk) <= CHUNK:
                raise ValueError("Invalid archive section chunk")
            size += len(chunk)
            total += len(chunk)
            if total > MAX_BYTES:
                raise ValueError("Archive sections exceed the maximum size")
            digest.update(chunk)
            yield struct.pack(">I", len(chunk)) + chunk
        yield struct.pack(">IQ", 0, size) + digest.digest()


def _read_exact(source, size):
    value = bytearray()
    while len(value) < size:
        part = source.read(size - len(value))
        if not isinstance(part, bytes) or not part:
            raise ValueError("Incomplete archive section stream")
        value.extend(part)
    return bytes(value)


def unpack_sections(source, consume):
    """Pass verified-length chunks to consume(name, chunk); consume(name, None) ends section."""
    if _read_exact(source, len(MAGIC)) != MAGIC:
        raise ValueError("Unsupported archive section version")
    total = 0
    summary = {}
    for expected in NAMES:
        length = struct.unpack(">B", _read_exact(source, 1))[0]
        if length != len(expected) or _read_exact(source, length) != expected.encode("ascii"):
            raise ValueError("Archive section order differs")
        digest = hashlib.sha256()
        size = 0
        while True:
            length = struct.unpack(">I", _read_exact(source, 4))[0]
            if length == 0:
                break
            if length > CHUNK or total + length > MAX_BYTES:
                raise ValueError("Archive section exceeds size limit")
            data = _read_exact(source, length)
            size += length
            total += length
            digest.update(data)
            consume(expected, data)
        recorded_size = struct.unpack(">Q", _read_exact(source, 8))[0]
        recorded_hash = _read_exact(source, 32)
        if recorded_size != size or recorded_hash != digest.digest():
            raise ValueError("Archive section integrity differs")
        consume(expected, None)
        summary[expected] = {"bytes": size, "sha256": digest.hexdigest()}
    if source.read(1):
        raise ValueError("Unexpected trailing archive section bytes")
    return summary
