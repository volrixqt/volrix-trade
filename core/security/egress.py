from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import sys

log = logging.getLogger("volrix.egress")

HOSTS_ENV = "EGRESS_HOSTS"
PORT_ENV = "EGRESS_PORT"
DEFAULT_HOSTS = ("api.volrix.ai",)
DEFAULT_PORT = 443
UPSTREAM_PORT = 443
HELLO_TIMEOUT = 10.0
CONNECT_TIMEOUT = 10.0
IDLE_TIMEOUT = 120.0
MAX_RECORD = 16384
MAX_CONNECTIONS = 64
CHUNK = 65536
HANDSHAKE = 22
CLIENT_HELLO = 1
SERVER_NAME = 0
HOST_NAME = 0


class NotAllowed(Exception):
    pass


def allowed_hosts() -> frozenset[str]:
    raw = os.environ.get(HOSTS_ENV)
    names = raw.split(",") if raw is not None else DEFAULT_HOSTS
    return frozenset(name.strip().lower().rstrip(".") for name in names if name.strip())


def listen_port() -> int:
    try:
        return int(os.environ.get(PORT_ENV) or DEFAULT_PORT)
    except ValueError:
        return DEFAULT_PORT


class Cursor:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.at = 0

    def take(self, size: int) -> bytes:
        if size < 0 or self.at + size > len(self.data):
            raise NotAllowed("The TLS hello is cut short.")
        part = self.data[self.at : self.at + size]
        self.at += size
        return part

    def number(self, size: int) -> int:
        return int.from_bytes(self.take(size), "big")

    def block(self, size: int) -> Cursor:
        return Cursor(self.take(self.number(size)))

    def left(self) -> int:
        return len(self.data) - self.at


def server_name(hello: bytes) -> str:
    message = Cursor(hello)
    if message.number(1) != CLIENT_HELLO:
        raise NotAllowed("The connection doesn't start with a TLS hello.")
    body = message.block(3)
    body.take(2 + 32)
    body.block(1)
    body.block(2)
    body.block(1)
    if body.left() == 0:
        raise NotAllowed("The TLS hello names no server.")
    extensions = body.block(2)
    while extensions.left():
        kind = extensions.number(2)
        extension = extensions.block(2)
        if kind != SERVER_NAME:
            continue
        names = extension.block(2)
        while names.left():
            name_kind = names.number(1)
            name = names.block(2)
            if name_kind == HOST_NAME:
                try:
                    return name.data.decode("ascii").lower().rstrip(".")
                except UnicodeDecodeError:
                    raise NotAllowed("The TLS hello names an unreadable server.") from None
    raise NotAllowed("The TLS hello names no server.")


async def read_hello(reader: asyncio.StreamReader) -> tuple[bytes, bytes]:
    raw = b""
    hello = b""
    while True:
        header = await reader.readexactly(5)
        size = int.from_bytes(header[3:5], "big")
        if header[0] != HANDSHAKE or size == 0 or size > MAX_RECORD:
            raise NotAllowed("The connection doesn't start with a TLS hello.")
        body = await reader.readexactly(size)
        raw += header + body
        hello += body
        if len(hello) >= 4 and len(hello) >= 4 + int.from_bytes(hello[1:4], "big"):
            return raw, hello
        if len(hello) > 4 * MAX_RECORD:
            raise NotAllowed("The TLS hello is too long.")


async def upstream(host: str) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    return await asyncio.open_connection(host, UPSTREAM_PORT)


async def pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            data = await asyncio.wait_for(reader.read(CHUNK), IDLE_TIMEOUT)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (TimeoutError, OSError):
        pass
    finally:
        with contextlib.suppress(OSError):
            if writer.can_write_eof():
                writer.write_eof()


async def close(writer: asyncio.StreamWriter | None) -> None:
    if writer is None:
        return
    writer.close()
    with contextlib.suppress(Exception):
        await writer.wait_closed()


class Gateway:
    def __init__(self, hosts: frozenset[str] | None = None, connect=upstream) -> None:
        self.hosts = allowed_hosts() if hosts is None else hosts
        self.connect = connect
        self.slots = asyncio.Semaphore(MAX_CONNECTIONS)
        self.refused: set[str] = set()
        self.passed = 0

    def refuse(self, reason: str) -> None:
        if reason not in self.refused and len(self.refused) < 100:
            self.refused.add(reason)
            log.warning("Refused a connection: %s", reason)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        remote: asyncio.StreamWriter | None = None
        if self.slots.locked():
            self.refuse("too many connections at once")
            await close(writer)
            return
        async with self.slots:
            try:
                raw, hello = await asyncio.wait_for(read_hello(reader), HELLO_TIMEOUT)
                host = server_name(hello)
                if host not in self.hosts:
                    raise NotAllowed(f"{host} isn't one of {', '.join(sorted(self.hosts)) or 'no hosts'}")
                remote_reader, remote = await asyncio.wait_for(self.connect(host), CONNECT_TIMEOUT)
                remote.write(raw)
                await remote.drain()
                self.passed += 1
                await asyncio.gather(pump(reader, remote), pump(remote_reader, writer))
            except NotAllowed as exc:
                self.refuse(str(exc))
            except (TimeoutError, asyncio.IncompleteReadError, OSError) as exc:
                self.refuse(f"{type(exc).__name__} before the connection was passed on")
            finally:
                await close(remote)
                await close(writer)


async def serve(stop: asyncio.Event, host: str = "0.0.0.0", port: int | None = None) -> None:
    gateway = Gateway()
    if not gateway.hosts:
        raise SystemExit(f"{HOSTS_ENV} is empty; the gateway has no host to pass connections to.")
    server = await asyncio.start_server(gateway.handle, host, listen_port() if port is None else port)
    log.info("Passing TLS connections on to %s only", ", ".join(sorted(gateway.hosts)))
    async with server:
        await stop.wait()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    async def run() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        await serve(stop)

    asyncio.run(run())
    return 0


if __name__ == "__main__":
    sys.exit(main())
