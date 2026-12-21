from __future__ import annotations

import gzip
import json
import shutil
import struct
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from itertools import groupby
from pathlib import Path
from typing import Any

import zstandard

from core.marketdata.codec import HEADER, KIND_TICKS, TICK, VERSION, CodecError, _unpack_tick, decode_ticks
from core.marketdata.ticks import Tick

FRAME = struct.Struct("<I")
SUFFIX = ".ticks.zst"
LEVEL = 1
KIND_BATCH = 16
KIND_EVENT = 17
SEQUENCED = 2
SEQUENCE = struct.Struct("<q")
BATCH = struct.Struct("<qIIB")


@dataclass
class ArchivedBatch:
    connection: str
    account: int
    epoch: int
    hub_ms: int
    ticks: list[Tick] = field(default_factory=list)


@dataclass
class ArchivedEvent:
    name: str
    hub_ms: int
    data: dict[str, Any] = field(default_factory=dict)


def batch_record(
    connection: str,
    account: int,
    epoch: int,
    hub_ms: int,
    records: list[bytes],
    ticks: list[Tick] | None = None,
) -> bytes:
    name = connection.encode()[:255]
    extra = b""
    if ticks is not None and any(t.seq is not None for t in ticks):
        if len(ticks) != len(records):
            raise CodecError("Sequence count differs from tick count")
        extra = b"".join(SEQUENCE.pack(t.seq if t.seq is not None else -1) for t in ticks)
    return (
        HEADER.pack(SEQUENCED if extra else VERSION, KIND_BATCH, len(records))
        + BATCH.pack(hub_ms, epoch & 0xFFFFFFFF, account & 0xFFFFFFFF, len(name))
        + name
        + b"".join(records)
        + extra
    )


def event_record(name: str, hub_ms: int, **data: Any) -> bytes:
    body = json.dumps({"event": name, "hub_ms": hub_ms, **data}, separators=(",", ":")).encode()
    return HEADER.pack(VERSION, KIND_EVENT, 0) + body


def decode_record(payload: bytes) -> ArchivedBatch | ArchivedEvent | list[Tick]:
    if len(payload) < HEADER.size:
        raise CodecError("Record too short")
    version, kind, count = HEADER.unpack_from(payload)
    if kind == KIND_TICKS:
        return decode_ticks(payload)
    if kind == KIND_BATCH:
        if version not in (VERSION, SEQUENCED) or len(payload) < HEADER.size + BATCH.size:
            raise CodecError("Invalid batch header")
        hub_ms, epoch, account, size = BATCH.unpack_from(payload, HEADER.size)
        start = HEADER.size + BATCH.size
        name = payload[start : start + size].decode()
        body = memoryview(payload)[start + size :]
        length = count * TICK.size
        if len(body) != length + (count * SEQUENCE.size if version == SEQUENCED else 0):
            raise CodecError("Batch record length doesn't match its tick count")
        ticks = [_unpack_tick(v) for v in TICK.iter_unpack(body[:length])]
        if version == SEQUENCED:
            for tick, (seq,) in zip(ticks, SEQUENCE.iter_unpack(body[length:]), strict=True):
                tick.seq = None if seq == -1 else seq
        return ArchivedBatch(name, account, epoch, hub_ms, ticks)
    if kind == KIND_EVENT:
        data = json.loads(bytes(payload[HEADER.size :]))
        return ArchivedEvent(str(data.pop("event")), int(data.pop("hub_ms")), data)
    raise CodecError(f"Unknown archive record kind {kind}")


def day_dir(root: Path, day: date) -> Path:
    return root / day.isoformat()


class TickFile:
    def __init__(self, root: Path | str, name: str = "ticks") -> None:
        self.root = Path(root)
        self.name = name
        self.day: date | None = None
        self.handle = None
        self.compressor = zstandard.ZstdCompressor(level=LEVEL)
        self.bytes_in = 0
        self.bytes_out = 0

    def path(self, day: date) -> Path:
        return day_dir(self.root, day) / f"{self.name}{SUFFIX}"

    def _open(self, day: date) -> None:
        if self.day == day and self.handle is not None:
            return
        self.close()
        folder = day_dir(self.root, day)
        folder.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.path(day), "ab")
        self.day = day

    def write(self, day: date, payloads: list[bytes]) -> None:
        if not payloads:
            return
        self._open(day)
        raw = b"".join(FRAME.pack(len(p)) + p for p in payloads)
        packed = self.compressor.compress(raw)
        self.handle.write(packed)
        self.handle.flush()
        self.bytes_in += len(raw)
        self.bytes_out += len(packed)

    def close(self) -> None:
        if self.handle is not None:
            self.handle.close()
        self.handle = None
        self.day = None


def prune(root: Path | str, keep_days: int, today: date) -> list[str]:
    root = Path(root)
    if not root.is_dir():
        return []
    oldest = today - timedelta(days=max(0, keep_days))
    removed = []
    for folder in sorted(root.iterdir()):
        try:
            day = date.fromisoformat(folder.name)
        except ValueError:
            continue
        if day < oldest and folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)
            removed.append(folder.name)
    return removed


MAGIC = b"\x28\xb5\x2f\xfd"
CHUNK = 1 << 20


def _resync(handle, start: int) -> bytes:
    handle.seek(start + 1)
    tail = b""
    while more := handle.read(CHUNK):
        data = tail + more
        index = data.find(MAGIC)
        if index >= 0:
            return data[index:]
        tail = data[1 - len(MAGIC) :]
    return b""


def _blocks(handle) -> Iterator[bytes]:
    decoder = zstandard.ZstdDecompressor()
    pending = handle.read(16384)
    while pending:
        start = handle.tell() - len(pending)
        frame = decoder.decompressobj()
        parts = []
        try:
            while pending:
                parts.append(frame.decompress(pending))
                if frame.eof:
                    break
                pending = handle.read(CHUNK)
        except zstandard.ZstdError:
            pending = _resync(handle, start)
            continue
        if not frame.eof:
            pending = _resync(handle, start)
            continue
        yield b"".join(parts)
        pending = frame.unused_data or handle.read(16384)


def read_payloads(path: Path | str) -> Iterator[bytes]:
    with open(path, "rb") as handle:
        for block in _blocks(handle):
            view = memoryview(block)
            at = 0
            while at + FRAME.size <= len(view):
                (size,) = FRAME.unpack_from(view, at)
                at += FRAME.size
                if at + size > len(view):
                    break
                yield bytes(view[at : at + size])
                at += size


def _jsonl(path: Path) -> Iterator[Tick]:
    with gzip.open(path, "rt") as handle:
        for line in handle:
            if line.strip():
                yield Tick.from_dict(json.loads(line))


def read_ticks(path: Path | str) -> Iterator[Tick]:
    path = Path(path)
    if path.name.endswith(".jsonl.gz"):
        yield from _jsonl(path)
        return
    for payload in read_payloads(path):
        found = decode_record(payload)
        if isinstance(found, ArchivedBatch):
            yield from found.ticks
        elif isinstance(found, list):
            yield from found


def frames_of(ticks) -> Iterator[ArchivedBatch]:
    for (recv, source), group in groupby(ticks, key=lambda t: (t.recv_ts, t.source)):
        yield ArchivedBatch(source, 0, 0, recv, list(group))


def read_records(path: Path | str) -> Iterator[ArchivedBatch | ArchivedEvent]:
    path = Path(path)
    if path.name.endswith(".jsonl.gz"):
        yield from frames_of(_jsonl(path))
        return
    current: ArchivedBatch | None = None
    for payload in read_payloads(path):
        found = decode_record(payload)
        if isinstance(found, list):
            for tick in found:
                if current is not None and (tick.recv_ts, tick.source) == (
                    current.hub_ms,
                    current.connection,
                ):
                    current.ticks.append(tick)
                    continue
                if current is not None:
                    yield current
                current = ArchivedBatch(tick.source, 0, 0, tick.recv_ts, [tick])
            continue
        if current is not None:
            yield current
            current = None
        yield found
    if current is not None:
        yield current
