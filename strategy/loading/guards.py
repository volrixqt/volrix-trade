from __future__ import annotations

import ast
import builtins
import operator
import sys
import types
from collections.abc import Callable
from typing import Any

from core.strategies import code_rules

GETATTR = "__volrix_getattr__"
STORE = "__volrix_store__"
VALUE = "__volrix_value__"
CLASS = "__volrix_class__"
TEMPORARY = "__volrix_m{}__"
USER_MODULE = "volrix_user_strategy"
MATCH_SELF = 1 << 22
CACHE_LIMIT = 20000

REMOVED_BUILTINS = code_rules.BLOCKED_NAMES | {"__import__", "__loader__", "__spec__", "dir", "aiter", "anext"}

VALUE_MODULES = frozenset(
    {
        "os",
        "posix",
        "nt",
        "sys",
        "subprocess",
        "_posixsubprocess",
        "socket",
        "_socket",
        "ctypes",
        "_ctypes",
        "importlib",
        "_imp",
        "marshal",
        "pickle",
        "_pickle",
        "gc",
        "signal",
        "_signal",
        "shutil",
        "pathlib",
        "tempfile",
        "inspect",
        "io",
        "_io",
        "multiprocessing",
        "_multiprocessing",
        "threading",
        "_thread",
        "asyncio",
        "nats",
        "redis",
        "httpx",
        "urllib",
        "http",
        "sqlite3",
        "_sqlite3",
        "mmap",
        "resource",
        "runpy",
        "code",
        "codeop",
        "pty",
        "select",
        "selectors",
        "ssl",
        "_ssl",
        "zipimport",
        "pkgutil",
        "site",
        "weakref",
        "_weakref",
        "_weakrefset",
        "copyreg",
        "_string",
        "string",
        "logging",
        "atexit",
        "faulthandler",
        "tracemalloc",
        "sysconfig",
        "webbrowser",
        "glob",
        "fnmatch",
        "dbm",
        "shelve",
        "zipfile",
        "tarfile",
        "typing",
        "dataclasses",
        "traceback",
        "linecache",
        "codecs",
        "concurrent",
        "queue",
        "pyarrow",
        "fsspec",
        "numba",
        "llvmlite",
        "cloudpickle",
        "requests",
        "websockets",
    }
)
VALUE_HOMES = frozenset({"builtins", "datetime", "math"})
LIBRARY_IMPORTS = frozenset(
    {"numpy", "pandas", "polars", "_strptime", "encodings", "zoneinfo", "tzdata", "dateutil", "pytz", "calendar"}
)
VALUE_ROOTS = frozenset({"numpy", "pandas", "polars"})
SDK_HOME = "strategy.sdk"
DATA_VIEWS = frozenset({("strategy.sdk.market.npdata", "NPYView"), ("strategy.sdk.market.npdata", "NPYData")})
COLUMN_FRAMES = frozenset({("pandas.core.frame", "DataFrame")})

UNSAFE_CALLABLES = frozenset(
    id(item)
    for item in (
        builtins.getattr,
        builtins.setattr,
        builtins.delattr,
        builtins.hasattr,
        builtins.eval,
        builtins.exec,
        builtins.compile,
        builtins.open,
        builtins.__import__,
        builtins.__build_class__,
        builtins.globals,
        builtins.locals,
        builtins.vars,
        builtins.breakpoint,
        builtins.input,
        builtins.memoryview,
        builtins.dir,
        operator.attrgetter,
        operator.methodcaller,
        type.__getattribute__,
        object.__getattribute__,
        object.__setattr__,
        object.__delattr__,
        object.__subclasses__ if hasattr(object, "__subclasses__") else None,
    )
    if item is not None
)
INSPECTED_TYPES = (
    types.ModuleType,
    type,
    types.FunctionType,
    types.BuiltinFunctionType,
    types.WrapperDescriptorType,
    types.MethodDescriptorType,
    types.ClassMethodDescriptorType,
    types.MethodWrapperType,
)
REFUSED_TYPES = (types.FrameType, types.CodeType, types.TracebackType)
HOMED_TYPES = (type, types.FunctionType, types.BuiltinFunctionType)
COMPILED_FUNCTIONS = frozenset({"cython_function_or_method", "fused_cython_function"})
FORMAT_NAMES = ("format", "format_map")
STR_FORMATS = {id(str.format): "format", id(str.format_map): "format_map"}
SAFE, INSPECT, REFUSE = 1, 2, 3
PLAIN, SDK, FOREIGN, OTHER = 1, 2, 3, 4
PUBLIC, PRIVATE, MANGLED, SPECIAL = 1, 2, 3, 4


class StrategyAccessError(AttributeError):
    pass


def refused(name: Any, problem: str | None = None) -> StrategyAccessError:
    return StrategyAccessError(problem or f"`{name}` isn't available to strategy code")


def class_home(cls: type) -> str:
    try:
        name = type.__getattribute__(cls, "__module__")
    except Exception:
        return ""
    return name if type(name) is str else ""


def class_bases(cls: type) -> tuple[type, ...]:
    try:
        return type.__getattribute__(cls, "__mro__")
    except Exception:
        return ()


def module_name(value: Any) -> str:
    if isinstance(value, type):
        return class_home(value)
    try:
        name = getattr(value, "__module__", None)
    except Exception:
        name = None
    return name if type(name) is str else ""


def value_module_blocked(name: str) -> bool:
    if not name:
        return False
    root = name.split(".", 1)[0]
    return root in VALUE_MODULES or name in VALUE_MODULES


class TypeProxy(type):
    def __instancecheck__(cls, obj: Any) -> bool:
        return isinstance(obj, type)

    def __subclasscheck__(cls, sub: Any) -> bool:
        return issubclass(sub, type)

    def __call__(cls, *args: Any, **kwargs: Any) -> Any:
        if len(args) == 1 and not kwargs:
            found = type(args[0])
            return cls if issubclass(found, type) else found
        raise TypeError("type() can't create classes in strategy code; write a class statement instead")

    def __getattribute__(cls, name: str) -> Any:
        return getattr(type, name)

    def __eq__(cls, other: Any) -> bool:
        return other is type or other is cls

    def __hash__(cls) -> int:
        return hash(type)

    def __repr__(cls) -> str:
        return repr(type)


TYPE = TypeProxy("type", (), {})


class Boxed:
    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value


class Guard:
    def __init__(
        self,
        extra_private: frozenset[str] = frozenset(),
        family: tuple[type, ...] = (),
        exports: tuple[Any, ...] = (),
    ) -> None:
        self.extra_private = frozenset(extra_private)
        self.private = code_rules.sdk_private_names() | self.extra_private
        self.family = tuple(base for cls in family if isinstance(cls, type) for base in class_bases(cls))
        self.family_ids = frozenset(id(cls) for cls in self.family if cls is not object)
        self.homes = frozenset(class_home(cls) for cls in self.family if cls is not object) - {"builtins", ""}
        self.exports = tuple(exports)
        self.export_ids = frozenset(id(item) for item in self.exports)
        self.public: dict[str, bool] = {}
        self.entries: dict[str, tuple[int, str | None]] = {}
        self.owners: dict[type, int] = {}
        self.verdicts: dict[type, int] = {}
        self.views: dict[type, int] = {}

    def entry(self, name: str) -> tuple[int, str | None]:
        found = self.entries.get(name)
        if found is not None:
            return found
        if code_rules.is_mangled(name):
            found = (MANGLED, None)
        elif name.startswith("_") and not code_rules.is_dunder(name):
            found = (PRIVATE, code_rules.attribute_problem(name, self.extra_private))
        else:
            problem = code_rules.attribute_problem(name, self.extra_private)
            special = problem is not None or name in FORMAT_NAMES or code_rules.is_dunder(name)
            found = (SPECIAL if special else PUBLIC, problem)
        if len(self.entries) < CACHE_LIMIT:
            self.entries[name] = found
            if found[0] == PUBLIC:
                self.public[name] = True
        return found

    def owner(self, obj: Any) -> int:
        cls = obj if isinstance(obj, type) else type(obj)
        found = self.owners.get(cls)
        if found is None:
            found = self.inspect_class(cls)
            if len(self.owners) < CACHE_LIMIT:
                self.owners[cls] = found
        if found == OTHER and cls is types.FunctionType and module_name(obj) == USER_MODULE:
            return PLAIN
        return found

    def inspect_class(self, cls: type) -> int:
        user = sdk = foreign = False
        for base in class_bases(cls):
            home = class_home(base)
            if home == USER_MODULE:
                user = True
            elif base is object or home == "builtins":
                continue
            elif home == SDK_HOME or home.startswith(SDK_HOME + ".") or id(base) in self.family_ids:
                sdk = True
            else:
                foreign = True
        if not user:
            return OTHER
        if foreign:
            return FOREIGN
        return SDK if sdk else PLAIN

    def defined_by_user(self, obj: Any, name: str) -> bool:
        cls = obj if isinstance(obj, type) else type(obj)
        for base in class_bases(cls):
            if name in type.__getattribute__(base, "__dict__"):
                return class_home(base) == USER_MODULE
        return False

    def view_kind(self, cls: type) -> int:
        found = self.views.get(cls)
        if found is None:
            bases = [(class_home(base), type.__getattribute__(base, "__name__")) for base in class_bases(cls)]
            found = 1 if any(b in DATA_VIEWS for b in bases) else 2 if any(b in COLUMN_FRAMES for b in bases) else 0
            if len(self.views) < CACHE_LIMIT:
                self.views[cls] = found
        return found

    def data_view(self, obj: Any, name: str) -> bool:
        if isinstance(obj, type):
            return False
        found = self.view_kind(type(obj))
        if found == 2:
            try:
                return name in obj.columns
            except Exception:
                return False
        return found == 1

    def own_value(self, obj: Any, name: str) -> bool:
        try:
            values = object.__getattribute__(obj, "__dict__")
        except Exception:
            return False
        if type(values) is not dict or name not in values:
            return False
        value = values[name]
        if isinstance(value, types.ModuleType):
            return False
        if callable(value):
            return module_name(value) == USER_MODULE
        return True

    def user_special(self, obj: Any, name: str, storing: bool) -> bool:
        if not storing and name in code_rules.DATA_COLUMNS and self.data_view(obj, name):
            return True
        if not code_rules.user_io_name(name):
            return False
        owner = self.owner(obj)
        if owner not in (PLAIN, SDK, FOREIGN):
            return False
        if self.defined_by_user(obj, name):
            return True
        if owner == FOREIGN:
            return False
        if storing:
            return True
        return not isinstance(obj, type) and self.own_value(obj, name)

    def name_problem(self, obj: Any, name: Any, storing: bool = False) -> str | None:
        if type(name) is not str:
            return "attribute names must be strings"
        kind, problem = self.entry(name)
        if kind == PUBLIC:
            return None
        if kind == SPECIAL:
            if problem is not None and self.user_special(obj, name, storing):
                return None
            return problem
        owner = self.owner(obj)
        if owner == PLAIN:
            return None
        if owner == SDK:
            return None if kind == MANGLED else problem
        if owner == FOREIGN and self.defined_by_user(obj, name):
            return None if kind == MANGLED else problem
        if kind == MANGLED:
            return f"`{name}` isn't available to strategy code"
        if owner == FOREIGN:
            return f"`{name}` is internal to a class this one extends and isn't available to strategy code"
        return problem or f"`{name}` is internal to {type(obj).__name__} and isn't available to strategy code"

    def verdict(self, cls: type) -> int:
        home = class_home(cls)
        if issubclass(cls, INSPECTED_TYPES) or cls.__name__ in COMPILED_FUNCTIONS:
            found = INSPECT
        elif issubclass(cls, REFUSED_TYPES):
            found = REFUSE
        elif issubclass(cls, BaseException):
            found = SAFE
        elif value_module_blocked(home) or code_rules.in_blocked_submodule(home):
            found = REFUSE
        else:
            found = SAFE
        if len(self.verdicts) < CACHE_LIMIT:
            self.verdicts[cls] = found
        return found

    def home_allowed(self, home: str) -> bool:
        if not home:
            return False
        if home in VALUE_HOMES or home == USER_MODULE or home in self.homes:
            return True
        if home == SDK_HOME or home.startswith(SDK_HOME + "."):
            return True
        if home.split(".", 1)[0] in VALUE_ROOTS:
            return not code_rules.in_blocked_submodule(home)
        return False

    def check_value(self, name: str, value: Any) -> Any:
        cls = type(value)
        verdict = self.verdicts.get(cls) or self.verdict(cls)
        if verdict == SAFE:
            return value
        if verdict == REFUSE:
            raise refused(name)
        if isinstance(value, types.ModuleType):
            module = value.__name__
            if not code_rules.module_allowed(module):
                raise refused(name, f"`{name}` is the module {module}, which strategy code can't use")
            return value
        if id(value) in UNSAFE_CALLABLES:
            raise refused(name)
        if id(value) in self.export_ids:
            return value
        if isinstance(value, type) and issubclass(value, type):
            if value is type:
                return TYPE
            raise refused(name, f"`{name}` is a metaclass, which strategy code can't use")
        if isinstance(value, HOMED_TYPES) or cls.__name__ in COMPILED_FUNCTIONS:
            if cls is types.BuiltinFunctionType:
                owner = value.__self__
                if owner is not None and not isinstance(owner, types.ModuleType):
                    return value
            home = module_name(value)
            if not self.home_allowed(home):
                source = home or "outside the libraries a strategy may use"
                raise refused(name, f"`{name}` comes from {source}, which strategy code can't use")
        return value

    def formatted(self, name: str, value: Any) -> Any:
        if id(value) in STR_FORMATS:
            return self.formatter(None, STR_FORMATS[id(value)])
        if type(value) is types.BuiltinFunctionType and isinstance(value.__self__, str):
            return self.formatter(value.__self__, name)
        return value

    def getattr(self, obj: Any, name: Any, *default: Any) -> Any:
        if type(name) is not str:
            raise refused(name, "attribute names must be strings")
        if name not in self.public:
            problem = self.name_problem(obj, name)
            if problem:
                raise refused(name, problem)
        try:
            value = getattr(obj, name)
        except AttributeError:
            if default:
                return default[0]
            raise
        if self.verdicts.get(type(value)) == SAFE:
            return value
        value = self.check_value(name, value)
        if name in FORMAT_NAMES:
            return self.formatted(name, value)
        return value

    def hasattr(self, obj: Any, name: Any) -> bool:
        try:
            self.getattr(obj, name)
        except AttributeError:
            return False
        return True

    def check_store(self, obj: Any, name: Any, verb: str) -> None:
        if type(name) is not str:
            raise refused(name, "attribute names must be strings")
        if name not in self.public:
            problem = self.name_problem(obj, name, storing=True)
            if problem:
                raise refused(name, problem)
            if code_rules.is_dunder(name) and (self.owner(obj) == OTHER or name not in code_rules.DUNDER_METHODS):
                raise refused(name)
        if isinstance(obj, types.ModuleType | type) and self.owner(obj) == OTHER:
            raise refused(name, f"strategy code can't {verb} `{name}` on {getattr(obj, '__name__', obj)!s}")

    def store(self, obj: Any, name: Any) -> Any:
        self.check_store(obj, name, "change")
        return obj

    def setattr(self, obj: Any, name: Any, value: Any) -> None:
        self.check_store(obj, name, "change")
        setattr(obj, name, value)

    def delattr(self, obj: Any, name: Any) -> None:
        self.check_store(obj, name, "delete")
        delattr(obj, name)

    def dir(self, *args: Any) -> list[str]:
        return [name for name in dir(*args) if not name.startswith("_")]

    def match_class(self, subject: Any, cls: Any, count: int, names: tuple[str, ...]) -> tuple | None:
        if not isinstance(cls, type):
            raise TypeError("called match pattern must be a class")
        if not isinstance(subject, cls):
            return None
        wanted: list[str | None] = []
        if count:
            listed = getattr(cls, "__match_args__", None)
            if listed is None:
                if count > 1 or not type.__getattribute__(cls, "__flags__") & MATCH_SELF:
                    raise TypeError(f"{cls.__name__}() accepts 0 positional sub-patterns ({count} given)")
                wanted.append(None)
            else:
                if type(listed) is not tuple:
                    raise TypeError(f"{cls.__name__}.__match_args__ must be a tuple (got {type(listed).__name__})")
                if count > len(listed):
                    raise TypeError(
                        f"{cls.__name__}() accepts {len(listed)} positional sub-patterns ({count} given)"
                    )
                wanted.extend(listed[:count])
        wanted.extend(names)
        seen: set[str] = set()
        found = []
        for name in wanted:
            if name is None:
                found.append(subject)
                continue
            if type(name) is not str:
                raise TypeError("__match_args__ elements must be strings")
            if name in seen:
                raise TypeError(f"{cls.__name__}() got multiple sub-patterns for attribute {name!r}")
            seen.add(name)
            try:
                found.append(self.getattr(subject, name))
            except StrategyAccessError:
                raise
            except AttributeError:
                return None
        return tuple(found)

    def formatter(self, bound: str | None, name: str) -> Callable[..., str]:
        extra = self.extra_private

        def checked(text: Any) -> None:
            if not isinstance(text, str):
                raise TypeError(f"str.{name} needs a string")
            problem = code_rules.format_problem(str.__str__(text), extra)
            if problem:
                raise refused(name, problem[0].upper() + problem[1:])

        if name == "format":

            def format(*args: Any, **kwargs: Any) -> str:
                if bound is None:
                    if not args:
                        raise TypeError("str.format needs a string")
                    checked(args[0])
                    return str.format(*args, **kwargs)
                checked(bound)
                return str.format(bound, *args, **kwargs)

            return format

        def format_map(*args: Any) -> str:
            if bound is None:
                if not args:
                    raise TypeError("str.format_map needs a string")
                checked(args[0])
                return str.format_map(*args)
            checked(bound)
            return str.format_map(bound, *args)

        return format_map

    def importer(self, allowed: Callable[[str], bool] = code_rules.module_allowed) -> Callable[..., Any]:
        real = builtins.__import__

        def guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
            if type(name) is not str:
                raise ImportError("module names must be strings")
            if level:
                raise ImportError("relative imports aren't allowed in strategy code")
            if type(fromlist) is list and not fromlist:
                loaded = sys.modules.get(name)
                if loaded is not None:
                    return loaded
                if name.split(".", 1)[0] in LIBRARY_IMPORTS:
                    return real(name, None, None, (), 0)
                raise ImportError(f"importing {name!r} isn't allowed in strategy code")
            if not allowed(name):
                raise ImportError(f"importing {name!r} isn't allowed in strategy code")
            module = real(name, None, None, fromlist, 0)
            for item in fromlist or ():
                if type(item) is not str:
                    raise ImportError("imported names must be strings")
                if item == "*":
                    raise ImportError("`import *` isn't allowed in strategy code")
                problem = code_rules.attribute_problem(item, self.extra_private)
                if problem is None and item in code_rules.BLOCKED_NAMES:
                    problem = f"`{item}` isn't available to strategy code"
                if problem is None and item.startswith("_") and not code_rules.is_dunder(item):
                    problem = f"`{item}` is internal to {name} and isn't available to strategy code"
                if problem:
                    raise ImportError(problem)
                try:
                    value = getattr(module, item)
                except AttributeError:
                    continue
                try:
                    self.check_value(item, value)
                except AttributeError as exc:
                    raise ImportError(str(exc)) from None
            return module

        return guarded_import

    def class_builder(self) -> Callable[..., Any]:
        real = builtins.__build_class__

        def build_class(func, name, /, *bases, **keywords):
            if keywords:
                raise TypeError("class keywords such as `metaclass=` aren't available to strategy code")
            for base in bases:
                if base is TYPE or (isinstance(base, type) and issubclass(base, type)):
                    raise TypeError("metaclasses aren't available to strategy code")
            return real(func, name, *bases)

        return build_class

    def builtins(self) -> dict[str, Any]:
        namespace = {name: value for name, value in vars(builtins).items() if name not in REMOVED_BUILTINS}
        namespace.update(
            {
                "getattr": self.getattr,
                "setattr": self.setattr,
                "delattr": self.delattr,
                "hasattr": self.hasattr,
                "dir": self.dir,
                "type": TYPE,
                "__import__": self.importer(),
                "__build_class__": self.class_builder(),
                GETATTR: self.getattr,
                STORE: self.store,
                VALUE: Boxed,
                CLASS: self.match_class,
            }
        )
        return namespace


class AttributeRewriter(ast.NodeTransformer):
    def __init__(self) -> None:
        self.classes: list[str] = []
        self.temporaries = 0

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.AST:
        node.decorator_list = [self.visit(item) for item in node.decorator_list]
        node.bases = [self.visit(item) for item in node.bases]
        node.keywords = [self.visit(item) for item in node.keywords]
        self.classes.append(node.name)
        node.body = [self.visit(item) for item in node.body]
        self.classes.pop()
        return node

    def mangled(self, name: str) -> str:
        if not code_rules.is_mangled(name) or not self.classes:
            return name
        owner = self.classes[-1].lstrip("_")
        return f"_{owner}{name}" if owner else name

    def call(self, function: str, *args: ast.expr) -> ast.Call:
        return ast.Call(func=ast.Name(id=function, ctx=ast.Load()), args=list(args), keywords=[])

    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        node.value = self.visit(node.value)
        name = ast.Constant(value=self.mangled(node.attr))
        if isinstance(node.ctx, ast.Load):
            return ast.copy_location(self.call(GETATTR, node.value, name), node)
        node.value = ast.copy_location(self.call(STORE, node.value, name), node.value)
        return node

    def temporary(self) -> str:
        self.temporaries += 1
        return TEMPORARY.format(self.temporaries)

    def boxed(self, node: ast.expr) -> ast.expr:
        if not isinstance(node, ast.Attribute):
            return node
        return ast.copy_location(
            ast.Attribute(value=self.call(VALUE, self.visit(node)), attr="value", ctx=ast.Load()), node
        )

    def visit_match_case(self, node: ast.match_case) -> ast.AST:
        conditions: list[ast.expr] = []
        node.pattern = self.pattern(node.pattern, conditions)
        if node.guard is not None:
            conditions.append(self.visit(node.guard))
        if len(conditions) > 1:
            node.guard = ast.BoolOp(op=ast.And(), values=conditions)
        else:
            node.guard = conditions[0] if conditions else None
        node.body = [self.visit(item) for item in node.body]
        return node

    def pattern(self, node: ast.pattern, conditions: list[ast.expr]) -> ast.pattern:
        if isinstance(node, ast.MatchValue):
            node.value = self.boxed(node.value)
            return node
        if isinstance(node, ast.MatchSingleton | ast.MatchStar):
            return node
        if isinstance(node, ast.MatchSequence):
            node.patterns = [self.pattern(item, conditions) for item in node.patterns]
            return node
        if isinstance(node, ast.MatchMapping):
            node.keys = [self.boxed(key) for key in node.keys]
            node.patterns = [self.pattern(item, conditions) for item in node.patterns]
            return node
        if isinstance(node, ast.MatchAs):
            if node.pattern is not None:
                node.pattern = self.pattern(node.pattern, conditions)
            return node
        if isinstance(node, ast.MatchOr) and not code_rules.holds_guarded_class(node):
            node.patterns = [self.pattern(item, conditions) for item in node.patterns]
            return node
        if isinstance(node, ast.MatchClass) and not code_rules.class_needs_guard(node):
            return node
        if isinstance(node, ast.MatchOr | ast.MatchClass):
            name = self.temporary()
            condition = self.condition(node, lambda: ast.Name(id=name, ctx=ast.Load()))
            if condition is not None:
                conditions.append(condition)
            return ast.copy_location(ast.MatchAs(pattern=None, name=name), node)
        raise SyntaxError(f"this `case` pattern ({type(node).__name__}) isn't available to strategy code")

    def condition(self, node: ast.pattern, value: Callable[[], ast.expr]) -> ast.expr | None:
        if isinstance(node, ast.MatchValue):
            return ast.Compare(left=value(), ops=[ast.Eq()], comparators=[self.visit(node.value)])
        if isinstance(node, ast.MatchSingleton):
            return ast.Compare(left=value(), ops=[ast.Is()], comparators=[ast.Constant(value=node.value)])
        if isinstance(node, ast.MatchAs):
            parts = []
            if node.pattern is not None:
                inner = self.condition(node.pattern, value)
                if inner is not None:
                    parts.append(inner)
            if node.name is not None:
                bound = ast.NamedExpr(target=ast.Name(id=node.name, ctx=ast.Store()), value=value())
                parts.append(ast.Compare(left=bound, ops=[ast.Is()], comparators=[ast.Name(id=node.name, ctx=ast.Load())]))
            return self.joined(ast.And(), parts)
        if isinstance(node, ast.MatchOr):
            parts = [self.condition(item, value) or ast.Constant(value=True) for item in node.patterns]
            return self.joined(ast.Or(), parts)
        if isinstance(node, ast.MatchClass):
            name = self.temporary()
            found = self.call(
                CLASS,
                value(),
                self.visit(node.cls),
                ast.Constant(value=len(node.patterns)),
                ast.Constant(value=tuple(node.kwd_attrs)),
            )
            bound = ast.NamedExpr(target=ast.Name(id=name, ctx=ast.Store()), value=found)
            parts = [ast.Compare(left=bound, ops=[ast.IsNot()], comparators=[ast.Constant(value=None)])]
            for index, item in enumerate([*node.patterns, *node.kwd_patterns]):
                part = self.condition(item, lambda index=index: self.item(name, index))
                if part is not None:
                    parts.append(part)
            return self.joined(ast.And(), parts)
        raise SyntaxError(f"this `case` pattern ({type(node).__name__}) isn't available to strategy code")

    def item(self, name: str, index: int) -> ast.expr:
        return ast.Subscript(value=ast.Name(id=name, ctx=ast.Load()), slice=ast.Constant(value=index), ctx=ast.Load())

    def joined(self, op: ast.boolop, parts: list[ast.expr]) -> ast.expr | None:
        if not parts:
            return None
        return parts[0] if len(parts) == 1 else ast.BoolOp(op=op, values=parts)


def rewrite(tree: ast.Module) -> ast.Module:
    tree = AttributeRewriter().visit(tree)
    return ast.fix_missing_locations(tree)


def compile_guarded(code: str, filename: str) -> types.CodeType:
    tree = ast.parse(code, filename)
    return compile(rewrite(tree), filename, "exec")


def namespace(guard: Guard) -> dict[str, Any]:
    return {"__builtins__": guard.builtins()}


def live_private_names() -> frozenset[str]:
    sdk = sys.modules.get("strategy.sdk")
    base = getattr(sdk, "Strategy", None)
    if not isinstance(base, type):
        return frozenset()
    family: dict[int, type] = {}
    for module_name_, module in list(sys.modules.items()):
        if not module_name_.startswith("strategy.sdk") or module is None:
            continue
        for value in list(vars(module).values()):
            if isinstance(value, type) and issubclass(value, base):
                for member in value.__mro__:
                    if str(getattr(member, "__module__", "")).startswith("strategy.sdk"):
                        family[id(member)] = member
    names = {
        name
        for cls in family.values()
        for name in dir(cls)
        if name.startswith("_") and not code_rules.is_dunder(name)
    }
    return frozenset(names) - code_rules.INTERFACE_PRIVATE


PANDAS_EVAL = "pandas.core.computation.eval"


def refuse_pandas_eval(*args: Any, **kwargs: Any) -> Any:
    raise PermissionError("pandas eval and query run Python expressions and aren't available in strategies")


def patch_pandas_eval(module: types.ModuleType) -> None:
    module.eval = refuse_pandas_eval
    for name in ("pandas.core.computation.api", "pandas"):
        found = sys.modules.get(name)
        if found is not None and hasattr(found, "eval"):
            found.eval = refuse_pandas_eval


class PandasEvalBlocker:
    def find_spec(self, name: str, path: Any = None, target: Any = None) -> Any:
        if name != PANDAS_EVAL:
            return None
        import importlib.machinery

        spec = importlib.machinery.PathFinder.find_spec(name, path)
        if spec is None or spec.loader is None:
            return spec
        original = spec.loader.exec_module

        def exec_module(module: types.ModuleType) -> None:
            original(module)
            patch_pandas_eval(module)

        spec.loader.exec_module = exec_module
        return spec


def block_pandas_eval() -> None:
    loaded = sys.modules.get(PANDAS_EVAL)
    if loaded is not None:
        patch_pandas_eval(loaded)
        return
    if not any(isinstance(finder, PandasEvalBlocker) for finder in sys.meta_path):
        sys.meta_path.insert(0, PandasEvalBlocker())
