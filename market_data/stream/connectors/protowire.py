from __future__ import annotations

import struct
from collections.abc import Iterator

VARINT = 0
FIXED64 = 1
BYTES = 2
FIXED32 = 5

DOUBLE = struct.Struct("<d")
FLOAT = struct.Struct("<f")
SIGN = 1 << 63
WRAP = 1 << 64


class WireError(ValueError):
    pass


def varint(data, offset: int) -> tuple[int, int]:
    try:
        byte = data[offset]
        if byte < 0x80:
            return byte, offset + 1
        result = byte & 0x7F
        byte = data[offset + 1]
        if byte < 0x80:
            return result | byte << 7, offset + 2
        result |= (byte & 0x7F) << 7
        byte = data[offset + 2]
        if byte < 0x80:
            return result | byte << 14, offset + 3
        result |= (byte & 0x7F) << 14
        byte = data[offset + 3]
        if byte < 0x80:
            return result | byte << 21, offset + 4
        result |= (byte & 0x7F) << 21
        shift = 28
        offset += 4
        while True:
            byte = data[offset]
            offset += 1
            result |= (byte & 0x7F) << shift
            if byte < 0x80:
                return result, offset
            shift += 7
            if shift > 63:
                raise WireError("varint too long")
    except IndexError:
        raise WireError("truncated varint") from None


def signed(value: int) -> int:
    return value - WRAP if value >= SIGN else value


Field = tuple[int, int, object]


def fields(data, start: int = 0, end: int | None = None) -> Iterator[Field]:
    end = len(data) if end is None else end
    offset = start
    while offset < end:
        try:
            tag = data[offset]
        except IndexError:
            raise WireError("truncated varint") from None
        if tag < 0x80:
            offset += 1
        else:
            tag, offset = varint(data, offset)
        number, wire = tag >> 3, tag & 7
        if wire == VARINT:
            value, offset = varint(data, offset)
        elif wire == FIXED64:
            if offset + 8 > end:
                raise WireError("truncated fixed64")
            value = data[offset : offset + 8]
            offset += 8
        elif wire == BYTES:
            size, offset = varint(data, offset)
            if offset + size > end:
                raise WireError("truncated length-delimited field")
            value = data[offset : offset + size]
            offset += size
        elif wire == FIXED32:
            if offset + 4 > end:
                raise WireError("truncated fixed32")
            value = data[offset : offset + 4]
            offset += 4
        else:
            raise WireError(f"unsupported wire type {wire}")
        yield number, wire, value


def double(value) -> float:
    return DOUBLE.unpack(value)[0]


def put_varint(value: int) -> bytes:
    if value < 0:
        value += WRAP
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def put(number: int, value) -> bytes:
    if isinstance(value, bool) or isinstance(value, int):
        return put_varint(number << 3 | VARINT) + put_varint(int(value))
    if isinstance(value, float):
        return put_varint(number << 3 | FIXED64) + DOUBLE.pack(value)
    if isinstance(value, str):
        value = value.encode()
    return put_varint(number << 3 | BYTES) + put_varint(len(value)) + bytes(value)
