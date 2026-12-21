from __future__ import annotations

import ast
import datetime
import importlib
import importlib.abc
import importlib.machinery
import linecache
import math
import sys
import traceback
import types
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from core.strategies import aliases
from core.strategies.strategy_code import check, multi_header
from strategy.loading import guards, tables

USER_MODULE = guards.USER_MODULE
USER_FILENAME = "<strategy>"
PLAIN_SHIMS = ("volrix", "volrix.strategy")
RUN_POSITIONAL = (
    "strategy",
    "symbol",
    "duration",
    "intraday",
    "timeframe",
    "sl_on_high_low",
    "trading_days",
    "trading_days_by",
    "file_suffix",
)
MULTI_RUN_POSITIONAL = ("strategy", "symbols", *RUN_POSITIONAL[2:])
INDIAN_INDICATORS = "strategy.sdk.technicals.indicators:Indicators"
DELTA_INDICATORS = "strategy.sdk.delta.delta_strategy:DeltaIndicators"
RUN_PARAMS = frozenset(
    {
        "symbol",
        "symbols",
        "timeframe",
        "intraday",
        "sl_on_high_low",
        "wt_on_pos",
        "trading_days",
        "trading_days_by",
    }
)


class LoadError(Exception):
    def __init__(self, reason: str, details: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.details = details


@dataclass
class LoadedStrategy:
    cls: type
    class_name: str
    run_events: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    module: types.ModuleType | None = None

    @property
    def run_defaults(self) -> dict[str, Any]:
        if not self.run_events:
            return {}
        recorded = self.run_events[-1]
        defaults = {name: value for name, value in recorded.items() if name in RUN_PARAMS}
        symbols = defaults.get("symbols")
        if isinstance(symbols, list | tuple) and symbols:
            defaults["symbols"] = [str(item).strip().upper() for item in symbols]
            defaults.setdefault("symbol", defaults["symbols"][0])
        else:
            defaults.pop("symbols", None)
        return defaults


class LazyModule(types.ModuleType):
    def __getattr__(self, name: str) -> Any:
        return getattr(importlib.import_module(self.__name__), name)

    def __dir__(self) -> list[str]:
        return dir(importlib.import_module(self.__name__))


LAZY_PANDAS = LazyModule("pandas")
LAZY_POLARS = LazyModule("polars")


class DataHolder:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.args = args
        self.kwargs = kwargs


def multi_class(sdk: Any) -> type:
    return getattr(sdk, "MultiStrategy", None) or sdk.Strategy


def runner_class(calls: list[dict[str, Any]], positional: tuple[str, ...] = RUN_POSITIONAL) -> type:
    class Runner:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            recorded = dict(zip(positional, args, strict=False))
            recorded.update({aliases.run_keyword(name) or name: value for name, value in kwargs.items()})
            self.kwargs = recorded
            calls.append(recorded)

        def run(self, *args: Any, **kwargs: Any) -> None:
            return None

        def __getattr__(self, name: str) -> Any:
            if aliases.digest(name) in aliases.RUN_METHODS:
                return self.run
            raise AttributeError(name)

    return Runner


def delta_exports(name: str) -> dict[str, Any]:
    root, _, child = name.partition(".")
    names = aliases.DELTA_CHILDREN.get(aliases.digest(child)) if child else None
    if not names or aliases.digest(root) not in aliases.DELTA_ROOTS:
        return {}
    contracts = importlib.import_module("strategy.sdk.delta.delta_contracts")
    exported = {item: getattr(contracts, item) for item in names}
    if aliases.digest(child) == aliases.CONTRACTS_CHILD:
        exported.update(tables.DELTA_CONTRACTS)
    return exported


def helper_kind(name: str) -> str | None:
    root, _, child = name.partition(".")
    if not child:
        return None
    root_key, child_key = aliases.digest(root), aliases.digest(child)
    if root_key in aliases.DELTA_ROOTS:
        return "delta" if child_key in aliases.DELTA_MODULES else None
    kind = aliases.INDIAN_ROOTS.get(root_key)
    if kind is None or child_key not in aliases.INDIAN_CHILDREN.get(root_key, ()):
        return None
    return kind


def own_exports(name: str) -> dict[str, Any]:
    kind = helper_kind(name)
    if kind is None or aliases.digest(name.partition(".")[2]) != aliases.MAPS_CHILD:
        return {}
    return dict(tables.INDIAN_MAPS.get(kind, {}))


def lazy_exports(name: str) -> dict[str, str]:
    kind = helper_kind(name)
    if kind is None:
        return {}
    child = aliases.digest(name.partition(".")[2])
    if child == aliases.INDICATORS_CHILD:
        return {aliases.INDICATORS_CLASS: DELTA_INDICATORS if kind == "delta" else INDIAN_INDICATORS}
    if child == aliases.MAPS_CHILD:
        return {aliases.digest(key): target for key, target in tables.INDIAN_LAZY_MAPS.get(kind, {}).items()}
    return {}


def resolve_target(target: str) -> Any:
    module, _, attribute = target.partition(":")
    return getattr(importlib.import_module(module), attribute)


class Shims(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def __init__(self) -> None:
        self.exported: dict[str, Any] = {}
        self.dynamic: dict[str, Any] = {}
        self.multi_runner: type | None = None
        self.created: set[str] = set()

    def serves(self, fullname: str) -> bool:
        if fullname in PLAIN_SHIMS:
            return True
        root, _, child = fullname.partition(".")
        if not child:
            return aliases.is_root(root)
        if aliases.digest(root) not in aliases.ROOTS:
            return False
        key = aliases.digest(child)
        return (
            key in aliases.CHILDREN
            or (aliases.digest(root) in aliases.DELTA_ROOTS and key in aliases.DELTA_CHILDREN)
            or helper_kind(fullname) is not None
        )

    def find_spec(
        self, fullname: str, path: Any = None, target: Any = None
    ) -> importlib.machinery.ModuleSpec | None:
        if not self.serves(fullname):
            return None
        return importlib.machinery.ModuleSpec(fullname, self, is_package=True)

    def create_module(self, spec: importlib.machinery.ModuleSpec) -> None:
        return None

    def exec_module(self, module: types.ModuleType) -> None:
        name = module.__name__
        dynamic = dict(self.dynamic)
        child = name.partition(".")[2]
        if child and aliases.digest(child) == aliases.MULTI_CHILD:
            dynamic[aliases.RUNNER] = self.multi_runner
        if helper_kind(name) is not None:
            dynamic = {}
            module.__dict__.update(own_exports(name))
        else:
            module.__dict__.update(self.exported)
            module.__dict__.update(delta_exports(name))
        lazy = lazy_exports(name)

        def lookup(attr: str) -> Any:
            key = aliases.digest(attr)
            if key in dynamic:
                return dynamic[key]
            if key in lazy:
                return resolve_target(lazy[key])
            if self.serves(f"{name}.{attr}"):
                return importlib.import_module(f"{name}.{attr}")
            raise AttributeError(f"module {name!r} has no attribute {attr!r}")

        module.__dict__["__getattr__"] = lookup
        self.created.add(name)

    def reset(self, sdk: Any, calls: list[dict[str, Any]]) -> None:
        for name in self.created:
            sys.modules.pop(name, None)
        self.created.clear()
        self.exported = {
            "Strategy": sdk.Strategy,
            "LegHandler": sdk.LegHandler,
            "MultiStrategy": multi_class(sdk),
        }
        self.dynamic = {aliases.RUNNER: runner_class(calls), aliases.DATA_HOLDER: DataHolder}
        self.multi_runner = runner_class(calls, MULTI_RUN_POSITIONAL)
        if self not in sys.meta_path:
            sys.meta_path.insert(0, self)


SHIMS = Shims()


def shim_names() -> list[str]:
    return sorted(SHIMS.created)


def install_shims(sdk: Any, calls: list[dict[str, Any]]) -> Shims:
    SHIMS.reset(sdk, calls)
    return SHIMS


def provided_names(sdk: Any, code: str, calls: list[dict[str, Any]]) -> dict[str, Any]:
    multi = multi_header(code)
    names = {
        "Strategy": multi_class(sdk) if multi else sdk.Strategy,
        "MultiStrategy": multi_class(sdk),
        "datetime": datetime,
        "math": math,
        "maths": math,
        "np": np,
        "numpy": np,
        "pd": LAZY_PANDAS,
        "pandas": LAZY_PANDAS,
        "pl": LAZY_POLARS,
        "polars": LAZY_POLARS,
    }
    runner = SHIMS.multi_runner if multi else SHIMS.dynamic.get(aliases.RUNNER)
    for name in named_in(code):
        if aliases.is_runner(name):
            names[name] = runner
    return names


def sdk_family(sdk: Any) -> tuple[type, ...]:
    found = [getattr(sdk, name, None) for name in ("Strategy", "MultiStrategy", "LegHandler")]
    return tuple(cls for cls in found if isinstance(cls, type))


def shim_exports() -> tuple[Any, ...]:
    return tuple(item for item in (*SHIMS.dynamic.values(), SHIMS.multi_runner) if item is not None)


def named_in(code: str) -> set[str]:
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return set()
    return {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}


def _remember_source(code: str) -> None:
    linecache.cache[USER_FILENAME] = (len(code), None, code.splitlines(True), USER_FILENAME)


def _short(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()
    return text[0] if text else type(exc).__name__


def load(code: str, class_name: str | None = None, sdk: Any = None) -> LoadedStrategy:
    if sdk is None:
        sdk = importlib.import_module("strategy.sdk")
    extra = guards.live_private_names()
    checked = check(code, class_name, extra)
    if not checked.ok:
        raise LoadError(checked.errors[0], "\n".join(checked.errors))
    calls: list[dict[str, Any]] = []
    install_shims(sdk, calls)
    _remember_source(code)
    try:
        compiled = guards.compile_guarded(code, USER_FILENAME)
    except SyntaxError as exc:
        raise LoadError(f"Line {exc.lineno}: {exc.msg}", traceback.format_exc()) from None
    module = types.ModuleType(USER_MODULE)
    module.__file__ = USER_FILENAME
    module.__dict__.update(provided_names(sdk, code, calls))
    module.__dict__.update(guards.namespace(guards.Guard(extra, sdk_family(sdk), shim_exports())))
    sys.modules[USER_MODULE] = module
    try:
        exec(compiled, module.__dict__)
    except ImportError as exc:
        raise LoadError(f"An import failed: {_short(exc)}", traceback.format_exc()) from None
    except (Exception, SystemExit) as exc:
        raise LoadError(
            f"The code raised {type(exc).__name__} while loading: {_short(exc)}", traceback.format_exc()
        ) from None
    cls = module.__dict__.get(checked.class_name)
    if not isinstance(cls, type) or not issubclass(cls, sdk.Strategy):
        raise LoadError(f"{checked.class_name} doesn't extend the live Strategy class.")
    return LoadedStrategy(
        cls=cls,
        class_name=checked.class_name,
        run_events=calls,
        warnings=list(checked.warnings),
        module=module,
    )
