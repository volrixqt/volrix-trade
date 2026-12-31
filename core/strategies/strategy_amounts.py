"""Works out a leg's lots or qty from strategy code without running it.

An amount is resolved only when the code leaves one possible value. Anything reassigned, conditional or set in a loop
stays unresolved, so the preview says it is worked out at entry instead of showing a wrong size.
"""

from __future__ import annotations

import ast
import math
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any

MAX_DEPTH = 12
MAX_AMOUNT = 1e12
LOT_SIZE = "getLotSize"
LOT_SIZE_CALL = "lotSize"
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
SCOPES = (*FUNCTIONS, ast.Lambda)
WRITERS = frozenset({"setattr", "delattr", "vars", "exec", "eval"})


@dataclass(frozen=True)
class Amount:
    """count, times the lot size if per_lot, times the strategy input if one is named."""

    count: float
    per_lot: bool = False
    input: str | None = None

    @property
    def plain(self) -> bool:
        return not self.per_lot and self.input is None


NOTHING = Amount(0, input="")  # an explicit None


@dataclass(frozen=True)
class _Store:
    value: ast.expr | None
    scope: ast.AST | None
    statement: ast.stmt | None
    order: int


def _pairs(target: ast.expr, value: ast.expr) -> Iterable[tuple[ast.expr, ast.expr]]:
    if (
        isinstance(target, (ast.Tuple, ast.List))
        and isinstance(value, (ast.Tuple, ast.List))
        and len(target.elts) == len(value.elts)
        and not any(isinstance(item, ast.Starred) for item in [*target.elts, *value.elts])
    ):
        for inner, item in zip(target.elts, value.elts, strict=True):
            yield from _pairs(inner, item)
    else:
        yield target, value


def _parameters(function: ast.AST) -> list[ast.arg]:
    args = function.args
    extra = [arg for arg in (args.vararg, args.kwarg) if arg is not None]
    return [*args.posonlyargs, *args.args, *args.kwonlyargs, *extra]


class Amounts:
    def __init__(
        self,
        tree: ast.Module,
        chain: list[ast.ClassDef],
        methods: dict[str, Any],
        inputs: list[dict[str, Any]],
    ):
        self.chain = chain
        self.methods = methods
        self.init = methods.get("__init__")
        self.inputs = {item["name"]: item["kind"] for item in inputs}
        self.scopes: dict[int, ast.AST | None] = {}
        self.lines: dict[int, int] = {}  # the statement each node belongs to, in code order
        self.names: dict[tuple[int, str], list[_Store]] = {}
        self.attributes: dict[str, list[_Store]] = {}
        self.uses: dict[str, list[tuple[ast.Attribute, ast.Call | None]]] = {}
        self.globals: set[str] = set()
        self.opaque = False
        self._scan(tree)

    def _scan(self, tree: ast.Module) -> None:
        values: dict[int, tuple[ast.expr, ast.stmt]] = {}
        calls: dict[int, ast.Call] = {}
        todo: list[tuple[ast.AST, ast.AST | None, ast.AST | None, int]] = [(tree, None, None, 0)]
        while todo:
            node, scope, frame, line = todo.pop()
            self.scopes[id(node)] = scope
            line = len(self.scopes) if isinstance(node, ast.stmt) else line
            self.lines[id(node)] = line
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    values.update({id(name): (value, node) for name, value in _pairs(target, node.value)})
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                values[id(node.target)] = (node.value, node)
            elif isinstance(node, ast.Call):
                calls[id(node.func)] = node
                if isinstance(node.func, ast.Name) and node.func.id in WRITERS:
                    self.opaque = True
            elif isinstance(node, (ast.Global, ast.Nonlocal)):
                self.globals.update(node.names)
            if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
                self._store(self.names, (id(frame), node.id), node, scope, values)
            elif isinstance(node, ast.Attribute):
                if node.attr == "__dict__":
                    self.opaque = True
                if isinstance(node.ctx, ast.Load):
                    self.uses.setdefault(node.attr, []).append((node, calls.get(id(node))))
                else:
                    self._store(self.attributes, node.attr, node, scope, values)
            for bound in self._other_bindings(node):
                self.names.setdefault((id(frame), bound), []).append(_Store(None, scope, None, len(self.scopes)))
            inner_scope = node if isinstance(node, SCOPES) else scope
            inner_frame = node if isinstance(node, (*SCOPES, ast.ClassDef)) else frame
            # Reversed, so that parents and earlier statements are always seen first.
            todo.extend((child, inner_scope, inner_frame, line) for child in reversed(list(ast.iter_child_nodes(node))))

    def _store(self, into: dict, key: Any, node: Any, scope: ast.AST | None, values: dict) -> None:
        value, statement = values.get(id(node), (None, None))
        into.setdefault(key, []).append(_Store(value, scope, statement, len(self.scopes)))

    @staticmethod
    def _other_bindings(node: ast.AST) -> list[str]:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            return [(alias.asname or alias.name).partition(".")[0] for alias in node.names]
        if isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
            return [node.name]
        return []

    def resolve(self, node: ast.expr | None, scope: ast.AST | None, depth: int = 0) -> Amount | None:
        if node is None or depth > MAX_DEPTH:
            return None
        try:
            found = self._resolve(node, scope, depth + 1)
        except (ArithmeticError, ValueError):
            return None
        if found is None or not math.isfinite(found.count) or abs(found.count) > MAX_AMOUNT:
            return None
        return found

    def _resolve(self, node: ast.expr, scope: ast.AST | None, depth: int) -> Amount | None:
        if isinstance(node, ast.Constant):
            if node.value is None:
                return NOTHING
            number = isinstance(node.value, (int, float)) and not isinstance(node.value, bool)
            return Amount(node.value) if number else None
        if isinstance(node, ast.Name):
            return self._name(node.id, scope, depth)
        if isinstance(node, ast.Attribute):
            if not isinstance(node.value, ast.Name) or node.value.id != "self":
                return None
            if node.attr == LOT_SIZE:
                return Amount(1, per_lot=True) if self._builtin(LOT_SIZE) else None
            return self._attribute(node, scope, depth)
        if isinstance(node, ast.IfExp):
            first, second = self.resolve(node.body, scope, depth), self.resolve(node.orelse, scope, depth)
            return first if first == second else None
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            found = self.resolve(node.operand, scope, depth)
            if found is None or found == NOTHING:
                return None
            return replace(found, count=-found.count) if isinstance(node.op, ast.USub) else found
        if isinstance(node, ast.BinOp):
            left, right = self.resolve(node.left, scope, depth), self.resolve(node.right, scope, depth)
            if left is None or right is None or NOTHING in (left, right):
                return None
            return self._combined(node.op, left, right)
        if isinstance(node, ast.Call):
            return self._called(node, scope, depth)
        return None

    @staticmethod
    def _combined(op: ast.operator, left: Amount, right: Amount) -> Amount | None:
        if isinstance(op, ast.Mult):
            if (left.per_lot and right.per_lot) or (left.input and right.input):
                return None
            return Amount(left.count * right.count, left.per_lot or right.per_lot, left.input or right.input)
        if isinstance(op, (ast.Add, ast.Sub)):
            if (left.per_lot, left.input) != (right.per_lot, right.input):
                return None
            sign = 1 if isinstance(op, ast.Add) else -1
            return replace(left, count=left.count + sign * right.count)
        if isinstance(op, ast.Div) and right.plain:
            return replace(left, count=left.count / right.count)
        if isinstance(op, ast.FloorDiv) and left.plain and right.plain:
            return Amount(left.count // right.count)
        return None

    def _called(self, node: ast.Call, scope: ast.AST | None, depth: int) -> Amount | None:
        func = node.func
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) and func.value.id == "self":
            known = func.attr == LOT_SIZE_CALL and not node.args and not node.keywords
            return Amount(1, per_lot=True) if known and self._builtin(LOT_SIZE_CALL) else None
        if not isinstance(func, ast.Name) or func.id not in ("int", "float") or node.keywords or len(node.args) != 1:
            return None
        found = self.resolve(node.args[0], scope, depth)
        if found is None or found == NOTHING:
            return None
        if found.plain:
            return Amount(int(found.count) if func.id == "int" else found.count)
        # The preview only accepts whole numbers for an int input, so int() leaves it as it is.
        whole = found.count == int(found.count) and not found.per_lot and self.inputs.get(found.input or "") == "int"
        return found if func.id == "float" or whole else None

    def _builtin(self, name: str) -> bool:
        return name not in self.methods and name not in self.attributes and not self._class_stores(name)

    def _name(self, name: str, scope: ast.AST | None, depth: int) -> Amount | None:
        if name in self.globals:
            return None
        if scope is not None:
            if scope not in self.methods.values():
                return None
            stores = self.names.get((id(scope), name))
            if name in {arg.arg for arg in _parameters(scope)}:
                return None if stores else self._parameter(name, scope, depth)
            if stores:
                return self.resolve(stores[0].value, scope, depth) if len(stores) == 1 else None
        stores = self.names.get((id(None), name)) or []
        return self.resolve(stores[0].value, None, depth) if len(stores) == 1 else None

    def _parameter(self, name: str, method: Any, depth: int) -> Amount | None:
        if method is self.init:
            return Amount(1, input=name) if name in self.inputs else None
        args = method.args
        positional = [arg.arg for arg in [*args.posonlyargs, *args.args]]
        named = [*positional, *(arg.arg for arg in args.kwonlyargs)]
        uses = self.uses.get(method.name)
        if name not in named or method.decorator_list or not uses:
            return None
        defaults = dict(zip(reversed(positional), reversed(args.defaults), strict=False))
        defaults.update({arg.arg: value for arg, value in zip(args.kwonlyargs, args.kw_defaults, strict=True) if value})
        found: set[Amount | None] = set()
        for function, call in uses:
            if call is None or any(isinstance(arg, ast.Starred) for arg in call.args):
                return None
            if any(keyword.arg is None for keyword in call.keywords):
                return None
            index = positional.index(name) - 1 if name in positional else -1
            passed = next((keyword.value for keyword in call.keywords if keyword.arg == name), None)
            if passed is None and 0 <= index < len(call.args):
                passed = call.args[index]
            if passed is not None:
                found.add(self.resolve(passed, self.scopes[id(function)], depth))
            else:
                found.add(self.resolve(defaults.get(name), None, depth))
        return found.pop() if len(found) == 1 else None

    def _class_stores(self, name: str) -> list[_Store]:
        for node in self.chain:
            stores = self.names.get((id(node), name))
            if stores:
                return stores
        return []

    def _attribute(self, node: ast.Attribute, scope: ast.AST | None, depth: int) -> Amount | None:
        name = node.attr
        if self.opaque or name in self.methods:
            return None
        stores = self.attributes.get(name, [])
        body = self.init.body if self.init is not None else []
        certain = [s for s in stores if s.scope is self.init and any(s.statement is line for line in body)]
        if certain:
            last = certain[-1]
            if scope is self.init and self.lines[id(node)] <= self.lines[id(last.statement)]:
                return None
            # Whatever __init__ set earlier is replaced by its last plain assignment.
            stores = [last, *(s for s in stores if s.scope is not self.init or s.order > last.order)]
        else:
            own = self._class_stores(name)
            if len(own) != 1:
                return None
            stores = [own[0], *stores]
        found = {self.resolve(s.value, s.scope, depth) for s in stores}
        return found.pop() if len(found) == 1 else None
