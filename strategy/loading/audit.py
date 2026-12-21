from __future__ import annotations

import _socket
import builtins
import importlib.util
import ipaddress
import os
import socket
import sys
import sysconfig
import threading
import types
from collections.abc import Iterable
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from core.strategies import saved_values

DENIED_EVENTS = frozenset(
    {
        "os.system",
        "os.exec",
        "os.posix_spawn",
        "os.spawn",
        "os.fork",
        "os.forkpty",
        "os.startfile",
        "os.chroot",
        "subprocess.Popen",
        "pty.spawn",
        "sqlite3.connect",
        "sqlite3.connect/handle",
        "sqlite3.enable_load_extension",
        "sqlite3.load_extension",
        "gc.get_objects",
        "gc.get_referrers",
        "gc.get_referents",
        "webbrowser.open",
        "setopencodehook",
        "sys.remote_exec",
        "sys.addaudithook",
        "sys.settrace",
        "sys.setprofile",
        "sys._current_frames",
        "sys._current_exceptions",
        "sys.monitoring.register_callback",
        "os.add_dll_directory",
        "socket.sethostname",
        "os.killpg",
    }
)
FILE_CHANGES = frozenset(
    {
        "os.remove",
        "os.rename",
        "os.rmdir",
        "os.mkdir",
        "os.chmod",
        "os.chown",
        "os.link",
        "os.symlink",
        "os.truncate",
        "os.utime",
        "os.chflags",
        "os.lchflags",
        "os.mkfifo",
        "os.mknod",
        "os.setxattr",
        "os.removexattr",
        "shutil.rmtree",
        "shutil.move",
        "shutil.copyfile",
        "shutil.copytree",
        "shutil.chown",
        "shutil.make_archive",
        "shutil.unpack_archive",
        "tempfile.mkstemp",
        "tempfile.mkdtemp",
    }
)
LISTINGS = frozenset({"os.listdir", "os.scandir", "glob.glob", "os.walk"})
LOOKUPS = frozenset({"socket.getaddrinfo", "socket.gethostbyname"})
RELAYED_EVENTS = frozenset({"exec", "compile"})
OWN_FRAME_EVENTS = frozenset(
    {
        "object.__getattr__",
        "object.__setattr__",
        "object.__delattr__",
        "code.__new__",
        "function.__new__",
        "sys._getframe",
        "sys._getframemodulename",
        "marshal.loads",
        "marshal.load",
        "mmap.__new__",
    }
)
TRUSTED_LIBRARIES = ("numba", "llvmlite")
CODE_MAKERS = (os.path.join("collections", "__init__.py"), "dataclasses.py", "enum.py", "ast.py")
DATA_LIBRARIES = ("numpy", "pandas", "polars")
USER_FILES = ("<strategy>",)
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
ETC_FILES = (
    "/etc/localtime",
    "/etc/timezone",
    "/etc/hosts",
    "/etc/resolv.conf",
    "/etc/nsswitch.conf",
    "/etc/gai.conf",
    "/etc/os-release",
    "/etc/mime.types",
    "/etc/host.conf",
)
SYSTEM_READS = ("/etc/ssl", "/usr/lib/ssl", "/usr/share/zoneinfo", "/usr/share/ca-certificates", "/dev/null", "/dev/urandom")
DATA_PARTS = ("instruments", "candles", "greeks", "delta")
MAX_LINKS = 40
MAX_FRAMES = 120
MAX_EVENTS = 4096
PICKLES = saved_values.ALLOWED
USER_MODULE = saved_values.USER_MODULE

read_link = os.readlink
current_folder = os.getcwd
path_text = os.fspath
resolve_host = _socket.getaddrinfo
frame_above = sys._getframe
thread_id = threading.get_ident
packed_address = socket.inet_pton
loaded_modules = sys.modules
INTERNET = (socket.AF_INET, socket.AF_INET6)


class SandboxViolation(PermissionError):
    pass


def real(path: str) -> str:
    return os.path.realpath(path)


def under(path: str, roots: Iterable[str]) -> bool:
    for root in roots:
        if path == root or path.startswith(root.rstrip("/") + "/"):
            return True
    return False


def hosts_of(urls: Iterable[str | None]) -> set[tuple[str, int | None]]:
    found: set[tuple[str, int | None]] = set()
    for url in urls:
        if not url:
            continue
        parts = urlsplit(url if "://" in url else f"tcp://{url}")
        if parts.hostname:
            found.add((parts.hostname.lower(), parts.port))
    return found


def frozen_paths(items: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(real(str(item)) for item in items))


@dataclass(frozen=True)
class Policy:
    data_dir: str
    code_dirs: Iterable[str]
    hosts: Iterable[str]
    read_dirs: Iterable[str] = ()
    write_dirs: Iterable[str] = ()
    pid: int = field(default_factory=os.getpid)
    cache_dirs: Iterable[str] = ()
    user_files: Iterable[str] = USER_FILES

    def __post_init__(self) -> None:
        change = object.__setattr__
        change(self, "data_dir", real(str(self.data_dir)))
        for name in ("code_dirs", "read_dirs", "write_dirs", "cache_dirs"):
            change(self, name, frozen_paths(getattr(self, name)))
        change(self, "hosts", frozenset(str(host).lower() for host in self.hosts))
        change(self, "user_files", frozenset(str(name) for name in self.user_files))
        change(self, "pid", int(self.pid))


def both_forms(paths: Iterable[str]) -> tuple[str, ...]:
    found: dict[str, None] = {}
    for path in paths:
        if path:
            found[path] = None
            found[real(path)] = None
    return tuple(found)


def site_dirs() -> tuple[str, ...]:
    paths = sysconfig.get_paths()
    return both_forms(paths.get(key, "") for key in ("purelib", "platlib"))


def stdlib_dirs() -> tuple[str, ...]:
    paths = sysconfig.get_paths()
    return both_forms(paths.get(key, "") for key in ("stdlib", "platstdlib"))


def package_dirs(names: Iterable[str]) -> tuple[str, ...]:
    found: list[str] = []
    for name in names:
        try:
            spec = importlib.util.find_spec(name)
        except (ImportError, ValueError):
            spec = None
        found.extend(spec.submodule_search_locations or () if spec is not None else ())
    return both_forms(found)


def settings(policy: Policy) -> dict[str, Any]:
    found = {item.name: getattr(policy, item.name) for item in fields(policy)}
    found["data_reads"] = tuple(os.path.join(policy.data_dir, part) for part in DATA_PARTS)
    found["history_dir"] = os.path.join(policy.data_dir, "history")
    found["site_dirs"] = site_dirs()
    found["stdlib_dirs"] = stdlib_dirs()
    found["trusted_dirs"] = package_dirs(TRUSTED_LIBRARIES)
    found["relay_dirs"] = package_dirs(DATA_LIBRARIES)
    found["code_makers"] = frozenset(
        os.path.join(folder, name) for folder in found["stdlib_dirs"] for name in CODE_MAKERS
    )
    return found


def build(config: dict) -> Any:
    data_dir = config["data_dir"]
    data_reads = config["data_reads"]
    history_dir = config["history_dir"]
    code_dirs = config["code_dirs"]
    read_dirs = config["read_dirs"]
    write_dirs = config["write_dirs"]
    cache_dirs = config["cache_dirs"]
    hosts = config["hosts"]
    own_pid = config["pid"]
    user_files = config["user_files"]
    site = config["site_dirs"]
    stdlib = config["stdlib_dirs"]
    trusted_dirs = config["trusted_dirs"]
    relay_dirs = config["relay_dirs"]
    code_makers = config["code_makers"]
    addresses: set[str] = set()
    resolving: set[int] = set()
    looking: set[int] = set()
    handlers: dict[str, Any] = {}

    def below(path, roots):
        for root in roots:
            if path == root or path.startswith(root.rstrip("/") + "/"):
                return True
        return False

    def exact(value):
        if type(value) is str:
            return value
        if isinstance(value, str):
            return str.__str__(value)
        if isinstance(value, bytes | bytearray):
            return bytes.decode(bytes(value), "utf-8", "surrogateescape")
        return None

    def is_address(value):
        for family in INTERNET:
            try:
                packed_address(family, value)
            except (OSError, ValueError, TypeError):
                continue
            return True
        return False

    def frames(limit=MAX_FRAMES):
        me = thread_id()
        looking.add(me)
        try:
            frame = frame_above(1)
            names = []
            while frame is not None and len(names) < limit:
                name = frame.f_code.co_filename
                if name != OWN_FILE:
                    names.append(name)
                frame = frame.f_back
            return names
        finally:
            looking.discard(me)

    def in_stdlib(name):
        if name.startswith("<frozen "):
            return True
        return below(name, stdlib) and not below(name, site)

    def from_library(names):
        for name in names:
            if in_stdlib(name):
                continue
            return below(name, trusted_dirs)
        return False

    def for_strategy(names):
        for name in names:
            if below(name, relay_dirs):
                continue
            return name in user_files
        return False

    def by_strategy():
        names = frames(1)
        return bool(names) and names[0] in user_files

    def resolved(path):
        if not path.startswith("/"):
            path = current_folder() + "/" + path
        pending = path.split("/")
        pending.reverse()
        done = ""
        links = 0
        while pending:
            part = pending.pop()
            if part == "" or part == ".":
                continue
            if part == "..":
                done = done[: done.rfind("/")] if "/" in done else ""
                continue
            candidate = done + "/" + part
            try:
                target = read_link(candidate)
            except (OSError, ValueError):
                done = candidate
                continue
            links += 1
            if links > MAX_LINKS:
                raise SandboxViolation(f"A strategy can't open {path}.")
            if target.startswith("/"):
                done = ""
            more = target.split("/")
            more.reverse()
            pending.extend(more)
        return done or "/"

    def path_of(value):
        if value is None or isinstance(value, int):
            return None
        found = exact(value)
        if found is not None:
            return found
        maker = getattr(type(value), "__fspath__", None)
        code = getattr(maker, "__code__", None)
        if code is not None and code.co_filename in user_files:
            raise SandboxViolation("A strategy can't open files.")
        found = exact(path_text(value))
        if found is None:
            raise SandboxViolation("A strategy can't open files.")
        return found

    def proc_allowed(path):
        parts = path.split("/")
        if len(parts) < 3:
            return True
        owner = parts[2]
        return owner in ("self", "thread-self") or owner == str(own_pid) or not owner.isdigit()

    def data_secret(path):
        if not below(path, (data_dir,)):
            return False
        name = path.rsplit("/", 1)[-1]
        return ".db" in name or name.startswith("volrix-before-") or below(path, (history_dir,))

    def readable(path):
        if path.startswith("/proc/"):
            return proc_allowed(path)
        if below(path, (data_dir,)):
            return not data_secret(path) and (below(path, data_reads) or path == data_dir)
        if below(path, code_dirs):
            return True
        if below(path, read_dirs) or below(path, write_dirs):
            return True
        if path in ETC_FILES or below(path, SYSTEM_READS):
            return True
        return path.startswith("/sys/fs/cgroup") or path.startswith("/sys/devices/system/cpu")

    def writable(path, names):
        if path == "/dev/null":
            return True
        if below(path, cache_dirs):
            return from_library(names)
        return below(path, write_dirs) and not below(path, (data_dir,))

    def absolute(path):
        if not path.startswith("/"):
            path = current_folder() + "/" + path
        kept = []
        for part in path.split("/"):
            if part == "" or part == ".":
                continue
            if part == "..":
                if kept:
                    kept.pop()
                continue
            kept.append(part)
        return "/" + "/".join(kept)

    def on_open(event, args):
        path = path_of(args[0] if args else None)
        if path is None:
            return
        mode = exact(args[1]) if len(args) > 1 else None
        flags = args[2] if len(args) > 2 else None
        names = frames()
        own = for_strategy(names)
        target = resolved(path)
        writing = mode is not None and ("w" in mode or "a" in mode or "x" in mode or "+" in mode)
        if type(flags) is int and flags & WRITE_FLAGS:
            writing = True
        if writing:
            if own or not writable(target, names):
                raise SandboxViolation(f"A strategy can't write {path}.")
            return
        plain = absolute(path)
        system = plain in ETC_FILES or below(plain, SYSTEM_READS)
        outside = not below(target, (data_dir,)) and not below(plain, (data_dir,)) and not target.startswith("/proc/")
        if own:
            if system and outside:
                return
            raise SandboxViolation(f"A strategy can't open files ({path}).")
        if readable(target):
            return
        if (system or below(plain, code_dirs)) and outside:
            return
        raise SandboxViolation(f"A strategy can't read {path}.")

    def on_listing(event, args):
        path = path_of(args[0] if args else None)
        if path is None:
            return
        target = resolved(path)
        if target.startswith("/proc/") and not proc_allowed(target):
            raise SandboxViolation(f"A strategy can't list {path}.")

    def on_change(event, args):
        names = None
        for item in args:
            if item is None or isinstance(item, int | float | tuple | list | dict):
                continue
            try:
                path = path_of(item)
            except TypeError:
                continue
            if path is None:
                continue
            if names is None:
                names = frames()
            if for_strategy(names) or not writable(resolved(path), names):
                raise SandboxViolation(f"A strategy can't change files ({event} {path}).")

    def remember(host, port):
        me = thread_id()
        if me in resolving:
            return
        resolving.add(me)
        try:
            for info in resolve_host(host, port or None):
                found = exact(info[4][0])
                if found is not None:
                    addresses.add(found)
        except OSError:
            pass
        finally:
            resolving.discard(me)

    def on_lookup(event, args):
        if thread_id() in resolving:
            return
        host = exact(args[0]) if args else None
        name = (host or "").lower()
        if name in hosts:
            remember(name, args[1] if len(args) > 1 else None)
            return
        if name in addresses:
            return
        raise SandboxViolation(f"A strategy can't look up {host}.")

    def on_connect(event, args):
        family = getattr(args[0], "family", None) if args else None
        if family not in INTERNET:
            raise SandboxViolation("A strategy can only open network connections to Volrix services.")
        address = args[1] if len(args) > 1 else None
        host = exact(address[0] if type(address) is tuple and address else address)
        if host is not None and host.lower() in addresses:
            return
        raise SandboxViolation(f"A strategy can't connect to {host}.")

    def on_kill(event, args):
        target = args[0] if args else None
        if type(target) is not int or target != own_pid:
            raise SandboxViolation("A strategy can't signal other processes.")

    def on_denied(event, args):
        raise SandboxViolation(f"A strategy can't do this ({event}).")

    def own_pickle(module, name):
        if module != USER_MODULE or not name.isidentifier():
            return False
        holder = loaded_modules.get(USER_MODULE)
        value = getattr(holder, "__dict__", {}).get(name)
        if not isinstance(value, type) and type(value) is not FUNCTION:
            return False
        return getattr(value, "__module__", None) == USER_MODULE

    def on_pickle(event, args):
        module = exact(args[0]) if args else None
        name = exact(args[1]) if len(args) > 1 else None
        if module is not None and name is not None:
            if (module, name) in PICKLES or own_pickle(module, name):
                return
        if from_library(frames()):
            return
        raise SandboxViolation(f"A strategy can't unpickle {module}.{name}.")

    def on_ctypes(event, args):
        if not from_library(frames()):
            raise SandboxViolation(f"A strategy can't do this ({event}).")

    def on_relayed(event, args):
        names = frames()
        if not names or names[0].startswith("<frozen importlib"):
            return
        for name in names:
            if below(name, relay_dirs) or in_stdlib(name):
                continue
            if name in user_files and names[0] not in code_makers:
                raise SandboxViolation(f"A strategy can't do this ({event}).")
            return

    def on_own_frame(event, args):
        if by_strategy():
            raise SandboxViolation(f"A strategy can't do this ({event}).")

    def handler_for(event):
        if event == "open":
            return on_open
        if event in LISTINGS:
            return on_listing
        if event in LOOKUPS:
            return on_lookup
        if event == "socket.connect":
            return on_connect
        if event == "os.kill":
            return on_kill
        if event in DENIED_EVENTS:
            return on_denied
        if event in FILE_CHANGES:
            return on_change
        if event == "pickle.find_class":
            return on_pickle
        if event.startswith("ctypes."):
            return on_ctypes
        if event in RELAYED_EVENTS:
            return on_relayed
        if event in OWN_FRAME_EVENTS:
            return on_own_frame
        return False

    for host in hosts:
        if is_address(host):
            addresses.add(host)

    def hook(event, args):
        if looking and thread_id() in looking:
            return
        handler = handlers.get(event)
        if handler is None:
            if type(event) is not str:
                return
            handler = handler_for(event)
            if len(handlers) < MAX_EVENTS:
                handlers[event] = handler
        if handler:
            handler(event, args)

    return hook


FUNCTION = types.FunctionType
OWN_FILE = build.__code__.co_filename


def sealed() -> dict[str, Any]:
    scope: dict[str, Any] = {"__builtins__": dict(vars(builtins)), "__name__": __name__}
    for name, value in globals().items():
        if isinstance(value, types.ModuleType) or name.startswith("__"):
            continue
        if isinstance(value, types.FunctionType) and value.__code__.co_filename == OWN_FILE:
            copy = types.FunctionType(value.__code__, scope, value.__name__, value.__defaults__, value.__closure__)
            copy.__kwdefaults__ = value.__kwdefaults__
            scope[name] = copy
        elif not isinstance(value, types.FunctionType):
            scope[name] = value
    return scope


def pickle_allowed(module: Any, name: Any) -> bool:
    return saved_values.allowed(module, name)


def is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def outbound_urls() -> list[str]:
    urls: list[str] = []
    for module, names in (("strategy.sdk.market.results", ("CALENDAR_URL",)),):
        try:
            loaded = __import__(module, fromlist=["_"])
        except Exception:
            continue
        for name in names:
            value = getattr(loaded, name, None)
            if isinstance(value, str):
                urls.append(value)
    return urls


def service_urls() -> list[str | None]:
    from core.marketdata.store import redis_url
    from core.messaging.messaging import nats_url

    return [nats_url(), redis_url()]


def code_dirs() -> list[str]:
    paths = {sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix}
    for key in ("stdlib", "platstdlib", "purelib", "platlib"):
        value = sysconfig.get_paths().get(key)
        if value:
            paths.add(value)
    paths.update(item for item in sys.path if item and os.path.isdir(item))
    paths.add(str(Path(__file__).resolve().parents[2]))
    return sorted(paths)


def default_policy(data_dir: str | None = None) -> Policy:
    hosts = {host for host, _port in hosts_of([*service_urls(), *outbound_urls()])}
    temp = os.environ.get("TMPDIR") or "/tmp"
    cache = os.environ.get("NUMBA_CACHE_DIR") or "/tmp/numba"
    return Policy(
        data_dir=data_dir or os.environ.get("DATA_DIR", "data"),
        code_dirs=code_dirs(),
        hosts=hosts,
        write_dirs=[temp, "/tmp", cache],
        cache_dirs=[cache],
    )


installed: list[bool] = []


def install(policy: Policy | None = None) -> Policy | None:
    if installed:
        return None
    chosen = policy or default_policy()
    sys.addaudithook(sealed()["build"](settings(chosen)))
    installed.append(True)
    return chosen
