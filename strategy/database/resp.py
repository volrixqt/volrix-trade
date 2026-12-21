from __future__ import annotations

import socket
import threading
from typing import Any
from urllib.parse import unquote, urlsplit

DEFAULT_PORT = 6379
CRLF = b"\r\n"


class RedisError(OSError):
    pass


class ResponseError(RedisError):
    pass


class ConnectionLost(RedisError):
    pass


def _encode(value: Any) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, str):
        return value.encode()
    if isinstance(value, bool):
        raise TypeError("Redis values can't be booleans.")
    if isinstance(value, int):
        return str(value).encode()
    if isinstance(value, float):
        return repr(value).encode()
    if isinstance(value, bytearray | memoryview):
        return bytes(value)
    raise TypeError(f"Redis can't store a {type(value).__name__}.")


def pack(args: tuple) -> bytes:
    parts = [b"*%d\r\n" % len(args)]
    for arg in args:
        data = _encode(arg)
        parts.append(b"$%d\r\n%s\r\n" % (len(data), data))
    return b"".join(parts)


def _ok(reply: Any) -> bool | None:
    return True if reply in (b"OK", "OK") else None


def _pairs(reply: Any) -> dict:
    items = reply or []
    return dict(zip(items[::2], items[1::2], strict=True))


def _limit(start: int | None, num: int | None) -> tuple:
    if start is None and num is None:
        return ()
    if start is None or num is None:
        raise ValueError("Give both start and num.")
    return (b"LIMIT", start, num)


class Commands:
    def _run(self, args: tuple, shape: Any = None) -> Any:
        raise NotImplementedError

    def ping(self) -> Any:
        return self._run(("PING",), lambda reply: reply in (b"PONG", "PONG"))

    def get(self, name: Any) -> Any:
        return self._run(("GET", name))

    def set(self, name: Any, value: Any, ex: int | None = None) -> Any:
        args = ("SET", name, value) if ex is None else ("SET", name, value, "EX", int(ex))
        return self._run(args, _ok)

    def delete(self, *names: Any) -> Any:
        return self._run(("DEL", *names))

    def exists(self, *names: Any) -> Any:
        return self._run(("EXISTS", *names))

    def expire(self, name: Any, seconds: int) -> Any:
        return self._run(("EXPIRE", name, int(seconds)), bool)

    def hget(self, name: Any, key: Any) -> Any:
        return self._run(("HGET", name, key))

    def hgetall(self, name: Any) -> Any:
        return self._run(("HGETALL", name), _pairs)

    def sadd(self, name: Any, *values: Any) -> Any:
        return self._run(("SADD", name, *values))

    def smismember(self, name: Any, values: Any) -> Any:
        return self._run(("SMISMEMBER", name, *values))

    def zrange(self, name: Any, start: int, end: int) -> Any:
        return self._run(("ZRANGE", name, start, end))

    def zrangebyscore(self, name: Any, min: Any, max: Any, start: int | None = None, num: int | None = None) -> Any:
        return self._run(("ZRANGEBYSCORE", name, min, max, *_limit(start, num)))

    def zrevrangebyscore(
        self, name: Any, max: Any, min: Any, start: int | None = None, num: int | None = None
    ) -> Any:
        return self._run(("ZREVRANGEBYSCORE", name, max, min, *_limit(start, num)))


class Redis(Commands):
    def __init__(
        self,
        host: str = "localhost",
        port: int = DEFAULT_PORT,
        db: int = 0,
        username: str | None = None,
        password: str | None = None,
        socket_timeout: float | None = 5.0,
        socket_connect_timeout: float | None = 5.0,
        tls: bool = False,
    ) -> None:
        self.host = host
        self.port = port
        self.db = db
        self.tls = tls
        self.timeout = socket_timeout
        self.connect_timeout = socket_connect_timeout
        self._login = (username, password)
        self._lock = threading.RLock()
        self._socket: socket.socket | None = None
        self._buffer = bytearray()

    def __repr__(self) -> str:
        return f"<Redis {self.host}:{self.port}/{self.db}>"

    @classmethod
    def from_url(
        cls,
        url: str,
        socket_timeout: float | None = 5.0,
        socket_connect_timeout: float | None = 5.0,
        login: tuple[str | None, str | None] | None = None,
    ) -> Redis:
        parts = urlsplit(url)
        if parts.scheme not in ("redis", "rediss"):
            raise ValueError("A Redis URL starts with redis:// or rediss://.")
        path = parts.path.strip("/")
        username, password = login or (
            unquote(parts.username) if parts.username else None,
            unquote(parts.password) if parts.password else None,
        )
        return cls(
            host=parts.hostname or "localhost",
            port=parts.port or DEFAULT_PORT,
            db=int(path) if path else 0,
            username=username,
            password=password,
            socket_timeout=socket_timeout,
            socket_connect_timeout=socket_connect_timeout,
            tls=parts.scheme == "rediss",
        )

    def pipeline(self, transaction: bool = False) -> Pipeline:
        if transaction:
            raise ValueError("This Redis client sends pipelines without MULTI.")
        return Pipeline(self)

    def close(self) -> None:
        with self._lock:
            self._drop()

    def _drop(self) -> None:
        if self._socket is not None:
            try:
                self._socket.close()
            except OSError:
                pass
        self._socket = None
        self._buffer.clear()

    def _connect(self) -> None:
        raw = socket.create_connection((self.host, self.port), self.connect_timeout)
        try:
            raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            if self.tls:
                import ssl

                raw = ssl.create_default_context().wrap_socket(raw, server_hostname=self.host)
            raw.settimeout(self.timeout)
        except BaseException:
            raw.close()
            raise
        self._socket = raw
        self._buffer.clear()
        username, password = self._login
        setup = []
        if password:
            setup.append(("AUTH", username, password) if username else ("AUTH", password))
        if self.db:
            setup.append(("SELECT", self.db))
        for reply in self._exchange(setup) if setup else ():
            if isinstance(reply, ResponseError):
                self._drop()
                raise reply

    def _exchange(self, commands: list[tuple]) -> list[Any]:
        self._socket.sendall(b"".join(pack(args) for args in commands))
        return [self._reply() for _ in commands]

    def _send(self, commands: list[tuple]) -> list[Any]:
        with self._lock:
            for attempt in (0, 1):
                try:
                    if self._socket is None:
                        self._connect()
                    return self._exchange(commands)
                except ResponseError:
                    raise
                except (OSError, ValueError) as exc:
                    self._drop()
                    if attempt:
                        if isinstance(exc, RedisError):
                            raise
                        raise ConnectionLost(f"Redis at {self.host}:{self.port} didn't answer ({exc}).") from exc
        raise ConnectionLost(f"Redis at {self.host}:{self.port} didn't answer.")

    def _run(self, args: tuple, shape: Any = None) -> Any:
        reply = self._send([args])[0]
        if isinstance(reply, ResponseError):
            raise reply
        return shape(reply) if shape is not None else reply

    def _line(self) -> bytes:
        while True:
            end = self._buffer.find(CRLF)
            if end >= 0:
                with memoryview(self._buffer) as view:
                    line = view[:end].tobytes()
                del self._buffer[: end + 2]
                return line
            self._fill()

    def _fill(self) -> None:
        chunk = self._socket.recv(65536)
        if not chunk:
            raise ConnectionLost(f"Redis at {self.host}:{self.port} closed the connection.")
        self._buffer += chunk

    def _bulk(self, size: int) -> bytes:
        while len(self._buffer) < size + 2:
            self._fill()
        with memoryview(self._buffer) as view:
            data = view[:size].tobytes()
        del self._buffer[: size + 2]
        return data

    def _reply(self) -> Any:
        line = self._line()
        kind, rest = line[:1], line[1:]
        if kind == b"+":
            return rest
        if kind == b"-":
            return ResponseError(rest.decode(errors="replace"))
        if kind == b":":
            return int(rest)
        if kind == b"$":
            size = int(rest)
            return None if size < 0 else self._bulk(size)
        if kind == b"*":
            size = int(rest)
            return None if size < 0 else [self._reply() for _ in range(size)]
        raise ValueError(f"Redis sent an unknown reply type {kind!r}.")


class Pipeline(Commands):
    def __init__(self, client: Redis) -> None:
        self.client = client
        self.commands: list[tuple[tuple, Any]] = []

    def _run(self, args: tuple, shape: Any = None) -> Pipeline:
        self.commands.append((args, shape))
        return self

    def __len__(self) -> int:
        return len(self.commands)

    def reset(self) -> None:
        self.commands = []

    def execute(self) -> list[Any]:
        commands, self.commands = self.commands, []
        if not commands:
            return []
        replies = self.client._send([args for args, _ in commands])
        for reply in replies:
            if isinstance(reply, ResponseError):
                raise reply
        return [shape(reply) if shape is not None else reply for reply, (_, shape) in zip(replies, commands, strict=True)]
