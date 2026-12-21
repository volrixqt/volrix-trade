from __future__ import annotations

import _string
import ast
import json
import string
from collections.abc import Iterable, Iterator
from functools import cache
from pathlib import Path

from core.strategies import aliases

SDK_NAMES_FILE = Path(__file__).with_name("sdk_private_names.json")

INTERFACE_PRIVATE = frozenset({"_triggers", "_continueVars", "_Legs", "_data", "_run", "_activeSymbol"})

DUNDER_ATTRIBUTES = frozenset(
    {
        "__init__",
        "__name__",
        "__qualname__",
        "__doc__",
        "__len__",
        "__str__",
        "__repr__",
        "__eq__",
        "__ne__",
        "__lt__",
        "__le__",
        "__gt__",
        "__ge__",
        "__hash__",
        "__iter__",
        "__next__",
        "__getitem__",
        "__contains__",
        "__bool__",
        "__float__",
        "__int__",
        "__enter__",
        "__exit__",
    }
)
DUNDER_NAMES = frozenset({"__name__", "__doc__"})
DUNDER_METHODS = frozenset(
    {
        "__init__",
        "__repr__",
        "__str__",
        "__len__",
        "__iter__",
        "__next__",
        "__getitem__",
        "__contains__",
        "__bool__",
        "__eq__",
        "__ne__",
        "__lt__",
        "__le__",
        "__gt__",
        "__ge__",
        "__hash__",
        "__call__",
        "__enter__",
        "__exit__",
    }
)
RESERVED_PREFIX = "__volrix"

FRAME_ATTRIBUTES = frozenset(
    {
        "f_globals",
        "f_locals",
        "f_back",
        "f_builtins",
        "f_code",
        "f_trace",
        "f_lasti",
        "f_lineno",
        "f_trace_lines",
        "f_trace_opcodes",
        "f_generator",
        "gi_frame",
        "gi_code",
        "gi_yieldfrom",
        "gi_running",
        "gi_suspended",
        "cr_frame",
        "cr_code",
        "cr_await",
        "cr_origin",
        "cr_running",
        "cr_suspended",
        "ag_frame",
        "ag_code",
        "ag_await",
        "ag_running",
        "tb_frame",
        "tb_next",
        "tb_lasti",
        "tb_lineno",
        "func_globals",
        "func_code",
        "func_closure",
        "func_defaults",
        "func_dict",
        "im_func",
        "im_self",
        "im_class",
        "co_code",
        "co_consts",
        "co_names",
        "co_varnames",
        "co_freevars",
        "co_cellvars",
        "co_filename",
        "co_name",
        "co_qualname",
        "co_firstlineno",
        "co_lnotab",
        "co_linetable",
        "co_exceptiontable",
        "co_flags",
        "co_argcount",
        "co_posonlyargcount",
        "co_kwonlyargcount",
        "co_nlocals",
        "co_stacksize",
        "co_positions",
        "co_lines",
    }
)

IO_ATTRIBUTES = frozenset(
    {
        "open",
        "read",
        "write",
        "readline",
        "readlines",
        "writelines",
        "unlink",
        "rmdir",
        "mkdir",
        "makedirs",
        "rename",
        "chmod",
        "symlink_to",
        "hardlink_to",
        "write_text",
        "write_bytes",
        "read_text",
        "read_bytes",
        "fromfile",
        "tofile",
        "memmap",
        "open_memmap",
        "genfromtxt",
        "loadtxt",
        "savetxt",
        "savez",
        "savez_compressed",
        "fromregex",
        "load",
        "loads",
        "save",
        "dump",
        "eval",
        "query",
        "exec",
        "compile",
        "sql",
        "SQLContext",
        "plugins",
        "register_plugin_function",
        "serialize",
        "deserialize",
        "ctypes",
        "ctypeslib",
        "HDFStore",
        "ExcelWriter",
        "ExcelFile",
        "DataSource",
        "sleep",
        "system",
        "popen",
        "to_csv",
        "to_excel",
        "to_feather",
        "to_hdf",
        "to_json",
        "to_orc",
        "to_parquet",
        "to_pickle",
        "to_sql",
        "to_xml",
        "to_html",
        "to_latex",
        "to_markdown",
        "to_clipboard",
        "to_stata",
        "to_gbq",
        "to_file",
        "as_strided",
        "to_arrow",
        "from_arrow",
        "from_buffers",
        "Catalog",
        "json_normalize",
        "register_plugin",
        "register_dataframe_accessor",
        "register_series_accessor",
        "register_index_accessor",
        "register_extension_dtype",
        "register_extension_type",
        "register_dataframe_namespace",
        "register_series_namespace",
        "register_expr_namespace",
        "register_lazyframe_namespace",
    }
)
IO_PREFIXES = ("read_", "scan_", "write_", "sink_")

MODULE_ATTRIBUTES = frozenset(
    {
        "builtins",
        "ctypes",
        "importlib",
        "io",
        "multiprocessing",
        "os",
        "pathlib",
        "pickle",
        "shutil",
        "socket",
        "subprocess",
        "sys",
        "threading",
        "types",
        "operator",
        "inspect",
        "gc",
        "marshal",
        "posix",
        "nats",
        "redis",
        "httpx",
        "urllib",
        "requests",
        "tempfile",
        "sqlite3",
        "asyncio",
        "runpy",
    }
)
PLUMBING_ATTRIBUTES = frozenset({"transport", "nc", "js"})

BLOCKED_ATTRIBUTES = FRAME_ATTRIBUTES | IO_ATTRIBUTES | MODULE_ATTRIBUTES | PLUMBING_ATTRIBUTES

BLOCKED_NAMES = frozenset(
    {
        "open",
        "eval",
        "exec",
        "compile",
        "input",
        "breakpoint",
        "globals",
        "locals",
        "vars",
        "memoryview",
        "help",
        "exit",
        "quit",
        "copyright",
        "credits",
        "license",
    }
)

DATA_COLUMNS = frozenset(
    {
        "open",
        "high",
        "low",
        "close",
        "volume",
        "oi",
        "datetime",
        "iv",
        "delta",
        "gamma",
        "theta",
        "vega",
        "strike",
    }
)
NEVER_USER_NAMES = BLOCKED_NAMES | MODULE_ATTRIBUTES | FRAME_ATTRIBUTES | PLUMBING_ATTRIBUTES | frozenset(
    {"ctypes", "ctypeslib", "system", "popen"}
)

STD_MODULES = frozenset({"datetime", "math", "numpy", "pandas", "polars"})
PUBLIC_SUBMODULES = frozenset(
    {
        "numpy.linalg",
        "numpy.random",
        "numpy.fft",
        "numpy.ma",
        "numpy.polynomial",
        "numpy.polynomial.chebyshev",
        "numpy.polynomial.hermite",
        "numpy.polynomial.hermite_e",
        "numpy.polynomial.laguerre",
        "numpy.polynomial.legendre",
        "numpy.polynomial.polynomial",
        "numpy.lib",
        "numpy.lib.stride_tricks",
        "numpy.lib.scimath",
        "numpy.lib.mixins",
        "numpy.lib.array_utils",
        "numpy.lib.recfunctions",
        "numpy.char",
        "numpy.strings",
        "numpy.dtypes",
        "numpy.exceptions",
        "numpy.typing",
        "numpy.rec",
        "pandas.api",
        "pandas.api.types",
        "pandas.api.indexers",
        "pandas.api.typing",
        "pandas.errors",
        "pandas.tseries",
        "pandas.tseries.api",
        "pandas.tseries.offsets",
        "pandas.tseries.frequencies",
        "pandas.tseries.holiday",
        "pandas.arrays",
        "polars.selectors",
        "polars.datatypes",
        "polars.exceptions",
    }
)
BLOCKED_SUBMODULES = (
    "numpy.ctypeslib",
    "numpy.f2py",
    "numpy.distutils",
    "numpy.testing",
    "pandas.io",
    "pandas.testing",
    "pandas.compat",
    "pandas.core.computation",
    "pandas.core.interchange",
    "pandas.api.interchange",
    "pandas.api.extensions",
    "polars.io",
    "polars.plugins",
    "polars.sql",
    "polars.catalog",
    "polars.interchange",
    "polars.api",
    "polars._dependencies",
    "polars._plr",
    "pandas.util",
    "numpy._pytesttester",
)
SHIM_ROOT = "volrix"
SDK_MODULE = "strategy.sdk"
POLARS_FORMAT = frozenset({"pl", "polars"})


@cache
def sdk_names() -> dict[str, frozenset[str]]:
    try:
        stored = json.loads(SDK_NAMES_FILE.read_text())
    except (OSError, ValueError):
        stored = {}
    return {
        kind: frozenset(stored.get(kind) or ()) - INTERFACE_PRIVATE for kind in ("strategy", "other")
    }


def sdk_private_names() -> frozenset[str]:
    return sdk_names()["strategy"]


def sdk_other_names() -> frozenset[str]:
    return sdk_names()["other"]


def is_dunder(name: str) -> bool:
    return len(name) > 4 and name.startswith("__") and name.endswith("__")


def is_mangled(name: str) -> bool:
    return name.startswith("__") and not name.endswith("__")


def is_io_name(name: str) -> bool:
    return name in IO_ATTRIBUTES or name.startswith(IO_PREFIXES)


def user_io_name(name: str) -> bool:
    return (
        type(name) is str
        and name.isidentifier()
        and not name.startswith("_")
        and is_io_name(name)
        and name not in NEVER_USER_NAMES
    )


TEST_PARTS = frozenset({"tests", "testing", "conftest"})


def has_private_part(name: str) -> bool:
    return any(part.startswith("_") or part in TEST_PARTS for part in name.split("."))


def in_blocked_submodule(name: str) -> bool:
    return any(name == blocked or name.startswith(blocked + ".") for blocked in BLOCKED_SUBMODULES)


def module_allowed(name: str) -> bool:
    if not name or type(name) is not str or has_private_part(name):
        return False
    if name in STD_MODULES:
        return True
    if name == SDK_MODULE or name == SHIM_ROOT or name.startswith(SHIM_ROOT + "."):
        return True
    if aliases.is_root(name.split(".")[0]):
        return True
    return name in PUBLIC_SUBMODULES


def other_problem(name: str) -> str | None:
    if name in sdk_other_names():
        return f"`{name}` is an internal name of the strategy SDK; strategy code can't use it"
    return None


def binding_problem(name: str) -> str | None:
    if name.startswith(RESERVED_PREFIX) or is_dunder(name) or name in BLOCKED_NAMES:
        return f"`{name}` isn't available to strategy code"
    return None


def keyword_problem(name: str) -> str | None:
    if name.startswith(RESERVED_PREFIX) or is_dunder(name) or name in FRAME_ATTRIBUTES:
        return f"`{name}` isn't available to strategy code"
    return None


def attribute_problem(name: str, extra_private: frozenset[str] = frozenset()) -> str | None:
    if name.startswith(RESERVED_PREFIX):
        return f"`{name}` isn't available to strategy code"
    if is_dunder(name):
        if name in DUNDER_ATTRIBUTES:
            return None
        return f"`{name}` isn't available to strategy code"
    if is_mangled(name):
        return None
    if name.startswith("_"):
        if name in INTERFACE_PRIVATE:
            return None
        if name in sdk_private_names() or name in extra_private:
            return (
                f"`{name}` is an internal name of the strategy SDK; strategy code can't use it. "
                f"If it's your own attribute, rename it (for example `_my{name}`)"
            )
        return None
    if name in FRAME_ATTRIBUTES:
        return f"`{name}` reaches the interpreter's frames or code and isn't available to strategy code"
    if name in MODULE_ATTRIBUTES:
        return f"`{name}` isn't available to strategy code"
    if name in PLUMBING_ATTRIBUTES:
        return f"`{name}` is internal plumbing of the live runner and isn't available to strategy code"
    if is_io_name(name):
        return f"`{name}` reads or writes files, runs code or waits; strategy code can't use it"
    return None


def format_fields(text: str) -> Iterator[str]:
    for _literal, field, spec, _conversion in string.Formatter().parse(text):
        if field is None:
            continue
        if field:
            _first, rest = _string.formatter_field_name_split(field)
            for is_attribute, key in rest:
                if is_attribute:
                    yield str(key)
        if spec:
            yield from format_fields(spec)


def format_problem(text: str, extra_private: frozenset[str] = frozenset()) -> str | None:
    try:
        names = list(format_fields(text))
    except (ValueError, TypeError):
        return None
    for name in names:
        problem = attribute_problem(name, extra_private)
        if problem is None and name.startswith("_") and not is_dunder(name):
            problem = f"`{name}` can't be read in a format string"
        if problem:
            return f"the format string reads `{name}`: {problem}"
    return None


def string_problem(value: str, extra_private: frozenset[str]) -> str | None:
    if is_dunder(value) and value not in DUNDER_ATTRIBUTES and value != "__main__":
        return f'the string "{value}" names `{value}`, which strategy code can\'t use'
    if value in FRAME_ATTRIBUTES or (value.startswith(IO_PREFIXES) and value.isidentifier()):
        return f'the string "{value}" names an attribute strategy code can\'t use'
    return None


def user_defined_names(tree: ast.AST) -> frozenset[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                    names.add(item.name)
                elif isinstance(item, ast.Assign):
                    names.update(target.id for target in item.targets if isinstance(target, ast.Name))
                elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                    names.add(item.target.id)
        elif (
            isinstance(node, ast.Attribute)
            and not isinstance(node.ctx, ast.Load)
            and isinstance(node.value, ast.Name)
            and node.value.id in ("self", "cls")
        ):
            names.add(node.attr)
    return frozenset(name for name in names if user_io_name(name))


def imported_names(tree: ast.AST) -> frozenset[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.asname or alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.update(alias.asname or alias.name for alias in node.names)
    return frozenset(names)


def root_name(node: ast.AST) -> str | None:
    while isinstance(node, ast.Attribute | ast.Subscript | ast.Call):
        node = node.func if isinstance(node, ast.Call) else node.value
    return node.id if isinstance(node, ast.Name) else None


def path_name(node: ast.AST) -> str | None:
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def base_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def sdk_derived_classes(tree: ast.AST) -> set[str]:
    bases = {"Strategy", "MultiStrategy", "LegHandler"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            bases.update(alias.asname for alias in node.names if alias.asname and alias.name in bases)
    classes = [node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
    found: set[str] = set()
    changed = True
    while changed:
        changed = False
        for node in classes:
            if node.name not in found and any(base_name(base) in bases | found for base in node.bases):
                found.add(node.name)
                changed = True
    return found


NODE_FIELDS = {
    line.split()[0]: tuple(line.split()[1:])
    for line in """
Module body type_ignores
FunctionDef name args body decorator_list returns type_comment type_params
ClassDef name bases keywords body decorator_list type_params
Return value
Delete targets
Assign targets value type_comment
AugAssign target op value
AnnAssign target annotation value simple
For target iter body orelse type_comment
While test body orelse
If test body orelse
With items body type_comment
Match subject cases
Raise exc cause
Try body handlers orelse finalbody
Assert test msg
Import names
ImportFrom module names level
Global names
Nonlocal names
Expr value
Pass
Break
Continue
BoolOp op values
NamedExpr target value
BinOp left op right
UnaryOp op operand
Lambda args body
IfExp test body orelse
Dict keys values
Set elts
ListComp elt generators
SetComp elt generators
DictComp key value generators
GeneratorExp elt generators
Yield value
YieldFrom value
Compare left ops comparators
Call func args keywords
FormattedValue value conversion format_spec
JoinedStr values
Constant value kind
Attribute value attr ctx
Subscript value slice ctx
Starred value ctx
Name id ctx
List elts ctx
Tuple elts ctx
Slice lower upper step
Load
Store
Del
And
Or
Add
Sub
Mult
MatMult
Div
Mod
Pow
LShift
RShift
BitOr
BitXor
BitAnd
FloorDiv
Invert
Not
UAdd
USub
Eq
NotEq
Lt
LtE
Gt
GtE
Is
IsNot
In
NotIn
comprehension target iter ifs is_async
ExceptHandler type name body
arguments posonlyargs args vararg kwonlyargs kw_defaults kwarg defaults
arg arg annotation type_comment
keyword arg value
alias name asname
withitem context_expr optional_vars
match_case pattern guard body
MatchValue value
MatchSingleton value
MatchSequence patterns
MatchMapping keys patterns rest
MatchClass cls patterns kwd_attrs kwd_patterns
MatchStar name
MatchAs pattern name
MatchOr patterns
""".strip().splitlines()
}
REFUSED_NODES = {
    "AsyncFunctionDef": "`async def` isn't available to strategy code",
    "AsyncFor": "`async for` isn't available to strategy code",
    "AsyncWith": "`async with` isn't available to strategy code",
    "Await": "`await` isn't available to strategy code",
    "TryStar": "`except*` isn't available to strategy code",
    "TypeAlias": "`type` aliases aren't available to strategy code",
    "TypeVar": "type parameters aren't available to strategy code",
    "ParamSpec": "type parameters aren't available to strategy code",
    "TypeVarTuple": "type parameters aren't available to strategy code",
}
TEXT_FIELDS = {
    "FunctionDef": ("name", "type_comment"),
    "ClassDef": ("name",),
    "Assign": ("type_comment",),
    "For": ("type_comment",),
    "With": ("type_comment",),
    "ImportFrom": ("module",),
    "Global": ("names",),
    "Nonlocal": ("names",),
    "Constant": ("value", "kind"),
    "Attribute": ("attr",),
    "Name": ("id",),
    "ExceptHandler": ("name",),
    "arg": ("arg", "type_comment"),
    "keyword": ("arg",),
    "alias": ("name", "asname"),
    "MatchSingleton": ("value",),
    "MatchMapping": ("rest",),
    "MatchClass": ("kwd_attrs",),
    "MatchStar": ("name",),
    "MatchAs": ("name",),
}
ACCESSORS = frozenset({"getattr", "setattr", "delattr", "hasattr"})
PATTERN_TOO_COMPLEX = (
    "this `case` pattern is too complex for strategy code: a class pattern that reads attributes "
    "can only hold names, values and other class patterns"
)


def dotted(node: ast.AST) -> bool:
    while isinstance(node, ast.Attribute):
        node = node.value
    return isinstance(node, ast.Name)


def plain_number(node: ast.AST) -> bool:
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        node = node.operand
    return isinstance(node, ast.Constant) and isinstance(node.value, int | float | complex)


def value_shape(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant) or plain_number(node):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add | ast.Sub):
        return plain_number(node.left) and plain_number(node.right)
    return isinstance(node, ast.Attribute) and dotted(node)


def class_needs_guard(node: ast.MatchClass) -> bool:
    return bool(node.patterns or node.kwd_patterns or not isinstance(node.cls, ast.Name))


def holds_guarded_class(node: ast.AST) -> bool:
    return any(isinstance(item, ast.MatchClass) and class_needs_guard(item) for item in ast.walk(node))


def expressible(node: ast.AST) -> bool:
    if isinstance(node, ast.MatchValue | ast.MatchSingleton):
        return True
    if isinstance(node, ast.MatchAs):
        return node.pattern is None or expressible(node.pattern)
    if isinstance(node, ast.MatchOr):
        return all(expressible(item) for item in node.patterns)
    if isinstance(node, ast.MatchClass):
        return all(expressible(item) for item in [*node.patterns, *node.kwd_patterns])
    return False


class Checker(ast.NodeVisitor):
    def __init__(
        self,
        extra_private: frozenset[str] = frozenset(),
        derived: set[str] | None = None,
        user_names: frozenset[str] = frozenset(),
        imported: frozenset[str] = frozenset(),
    ) -> None:
        self.extra_private = extra_private
        self.errors: list[tuple[int, str]] = []
        self.derived = derived if derived is not None else set()
        self.user_names = user_names
        self.imported = imported
        self.classes: list[str] = []
        self.scopes: list[str] = []
        self.line = 1

    def in_plain_class(self) -> bool:
        return bool(self.classes) and self.classes[-1] not in self.derived

    def error(self, node: ast.AST, message: str) -> None:
        self.errors.append((getattr(node, "lineno", None) or self.line, message))

    def unavailable(self, node: ast.AST, name: str) -> None:
        self.error(node, f"`{name}` isn't available to strategy code")

    def visit(self, node: ast.AST) -> None:
        kind = type(node).__name__
        self.line = getattr(node, "lineno", None) or self.line
        fields = NODE_FIELDS.get(kind)
        if fields is None or getattr(ast, kind, None) is not type(node):
            self.error(node, REFUSED_NODES.get(kind) or f"this syntax (`{kind}`) isn't available to strategy code")
            return
        if node._fields != fields:
            self.error(node, f"this form of `{kind}` isn't available to strategy code")
            return
        handler = getattr(self, "visit_" + kind, None)
        if handler is None:
            self.generic_visit(node)
        else:
            handler(node)

    def check_bound_name(self, node: ast.AST, name: str) -> None:
        problem = binding_problem(name)
        if problem:
            self.error(node, problem)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if not module_allowed(alias.name):
                self.error(node, f"importing `{alias.name}` isn't allowed in strategy code")
            self.check_bound_name(node, alias.asname or alias.name.split(".")[0])

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = node.module or ""
        if node.level:
            self.error(node, "relative imports aren't allowed in strategy code")
        elif not module_allowed(module):
            self.error(node, f"importing from `{module}` isn't allowed in strategy code")
        for alias in node.names:
            if alias.name == "*":
                self.error(node, f"`from {module} import *` isn't allowed; import the names you use")
                continue
            problem = attribute_problem(alias.name, self.extra_private)
            if problem is None and alias.name in BLOCKED_NAMES:
                problem = f"`{alias.name}` isn't available to strategy code"
            if problem is None and alias.name.startswith("_") and not is_dunder(alias.name):
                problem = f"`{alias.name}` is internal to `{module}` and isn't available to strategy code"
            if problem:
                self.error(node, f"importing {problem}")
            else:
                self.check_bound_name(node, alias.asname or alias.name)

    def visit_Name(self, node: ast.Name) -> None:
        name = node.id
        if name.startswith(RESERVED_PREFIX):
            self.unavailable(node, name)
        elif is_dunder(name):
            if not (isinstance(node.ctx, ast.Load) and name in DUNDER_NAMES):
                self.unavailable(node, name)
        elif name in BLOCKED_NAMES:
            self.unavailable(node, name)

    def visit_arg(self, node: ast.arg) -> None:
        self.check_bound_name(node, node.arg)
        self.generic_visit(node)

    def visit_keyword(self, node: ast.keyword) -> None:
        if node.arg is not None:
            problem = keyword_problem(node.arg)
            if problem:
                self.error(node, problem)
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        method = bool(self.scopes) and self.scopes[-1] == "class"
        if is_dunder(node.name):
            if not (method and node.name in DUNDER_METHODS):
                self.unavailable(node, node.name)
        else:
            self.check_bound_name(node, node.name)
        self.scopes.append("function")
        try:
            self.generic_visit(node)
        finally:
            self.scopes.pop()

    def visit_Lambda(self, node: ast.Lambda) -> None:
        self.scopes.append("function")
        try:
            self.generic_visit(node)
        finally:
            self.scopes.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.check_bound_name(node, node.name)
        if node.keywords:
            self.error(node, "class keywords such as `metaclass=` aren't available to strategy code")
        self.classes.append(node.name)
        self.scopes.append("class")
        try:
            self.check_members(node)
            self.generic_visit(node)
        finally:
            self.scopes.pop()
            self.classes.pop()

    def check_members(self, node: ast.ClassDef) -> None:
        if node.name not in self.derived:
            return
        for item in node.body:
            names: list[str] = []
            if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                names.append(item.name)
            elif isinstance(item, ast.Assign):
                names.extend(target.id for target in item.targets if isinstance(target, ast.Name))
            elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
                names.append(item.target.id)
            for name in names:
                if name.startswith("_") and not is_dunder(name):
                    problem = attribute_problem(name, self.extra_private)
                    if problem:
                        self.error(item, problem)

    def visit_Global(self, node: ast.Global) -> None:
        for name in node.names:
            self.check_bound_name(node, name)

    visit_Nonlocal = visit_Global

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name is not None:
            self.check_bound_name(node, node.name)
        self.generic_visit(node)

    def visit_comprehension(self, node: ast.comprehension) -> None:
        if node.is_async:
            self.error(node, "`async` comprehensions aren't available to strategy code")
        self.generic_visit(node)

    def own_private(self, receiver: ast.AST, name: str) -> bool:
        own = isinstance(receiver, ast.Name) and receiver.id in ("self", "cls")
        return own and self.in_plain_class() and name.startswith("_") and not is_dunder(name)

    def user_named(self, receiver: ast.AST, name: str, load: bool) -> bool:
        if load and name in DATA_COLUMNS and path_name(receiver) not in self.imported:
            return True
        return name in self.user_names and root_name(receiver) not in self.imported

    def visit_Attribute(self, node: ast.Attribute) -> None:
        receiver = node.value
        own = isinstance(receiver, ast.Name) and receiver.id in ("self", "cls")
        if self.own_private(receiver, node.attr) or self.user_named(
            receiver, node.attr, isinstance(node.ctx, ast.Load)
        ):
            problem = None
        else:
            problem = attribute_problem(node.attr, self.extra_private)
        if problem is None and not own:
            problem = other_problem(node.attr)
        if problem:
            self.error(node, problem)
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str) and node.value not in self.user_names:
            problem = string_problem(node.value, self.extra_private)
            if problem:
                self.error(node, problem)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in ("format", "format_map"):
            receiver = func.value
            text = None
            if isinstance(receiver, ast.Constant) and isinstance(receiver.value, str):
                text = receiver.value
            elif isinstance(receiver, ast.Name) and receiver.id == "str" and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    text = first.value
            if text is not None:
                problem = format_problem(text, self.extra_private)
                if problem:
                    self.error(node, problem)
        if isinstance(func, ast.Name) and func.id in ACCESSORS and len(node.args) >= 2:
            named = node.args[1]
            if isinstance(named, ast.Constant) and isinstance(named.value, str):
                load = func.id in ("getattr", "hasattr")
                self.check_named_attribute(node, node.args[0], named.value, load)
        self.generic_visit(node)

    def check_named_attribute(self, node: ast.AST, receiver: ast.AST, name: str, load: bool) -> None:
        if string_problem(name, self.extra_private) or self.own_private(receiver, name):
            return
        if self.user_named(receiver, name, load):
            return
        problem = attribute_problem(name, self.extra_private)
        if problem:
            self.error(node, problem)

    def visit_MatchValue(self, node: ast.MatchValue) -> None:
        if not value_shape(node.value):
            self.error(node, "a `case` value can only be a literal or a dotted name")
            return
        self.generic_visit(node)

    def visit_MatchSingleton(self, node: ast.MatchSingleton) -> None:
        if not any(node.value is item for item in (None, True, False)):
            self.error(node, "a `case` value can only be a literal or a dotted name")

    def visit_MatchMapping(self, node: ast.MatchMapping) -> None:
        if not all(value_shape(key) for key in node.keys):
            self.error(node, "a `case` key can only be a literal or a dotted name")
            return
        if node.rest is not None:
            self.check_bound_name(node, node.rest)
        self.generic_visit(node)

    def visit_MatchClass(self, node: ast.MatchClass) -> None:
        if not dotted(node.cls):
            self.error(node, "a `case` class can only be a name or a dotted name")
            return
        for name in node.kwd_attrs:
            problem = attribute_problem(name, self.extra_private) or other_problem(name)
            if problem is None and name.startswith("_"):
                problem = f"`{name}` can't be read in a `case` pattern"
            if problem:
                self.error(node, problem)
        if class_needs_guard(node) and not expressible(node):
            self.error(node, PATTERN_TOO_COMPLEX)
        self.generic_visit(node)

    def visit_MatchOr(self, node: ast.MatchOr) -> None:
        if holds_guarded_class(node) and not expressible(node):
            self.error(node, PATTERN_TOO_COMPLEX)
        self.generic_visit(node)

    def visit_MatchStar(self, node: ast.MatchStar) -> None:
        if node.name is not None:
            self.check_bound_name(node, node.name)

    def visit_MatchAs(self, node: ast.MatchAs) -> None:
        if node.name is not None:
            self.check_bound_name(node, node.name)
        self.generic_visit(node)


def problems(tree: ast.AST, extra_private: Iterable[str] = ()) -> list[str]:
    checker = Checker(
        frozenset(extra_private), sdk_derived_classes(tree), user_defined_names(tree), imported_names(tree)
    )
    checker.visit(tree)
    seen: set[tuple[int, str]] = set()
    found = []
    for line, message in sorted(checker.errors, key=lambda item: item[0]):
        if (line, message) in seen:
            continue
        seen.add((line, message))
        found.append(f"Line {line}: {message[0].upper()}{message[1:]}.")
    return found
