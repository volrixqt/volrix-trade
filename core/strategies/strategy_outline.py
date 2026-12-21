from __future__ import annotations

import ast
from typing import Any

from .strategy_code import MAX_CODE_BYTES, check

ENGINE_ARGS = frozenset(
    {
        "self",
        "_data",
        "intraday",
        "SLonhighLow",
        "WTonPos",
        "legs",
        "run",
        "log_sink",
    }
)
MAX_INPUTS = 40
MAX_LEGS = 40
MAX_CHOICES = 6
MAX_EXPR = 60

LEG_CALLS: dict[str, dict[str, Any]] = {
    "addLeg": {
        "kind": "leg",
        "positional": ("transactionType", "optionType", "qty", "lots", "symbol"),
        "side": ("transactionType",),
        "type": ("optionType",),
        "qty": ("qty", "quantity"),
        "name": ("legName", "legID"),
        "trail": ("trailSL",),
    },
    "add_managed_leg": {
        "kind": "leg",
        "positional": ("side", "option_type", "quantity", "lots", "symbol"),
        "side": ("side",),
        "type": ("option_type",),
        "qty": ("quantity",),
        "name": ("leg_name", "leg_id"),
        "trail": ("trailing_stop_loss",),
    },
    "placeOrder": {
        "kind": "order",
        "positional": ("symbol", "transactionType", "qty", "lots"),
        "side": ("transactionType",),
        "type": (),
        "qty": ("qty", "quantity"),
        "name": (),
        "trail": (),
    },
    "place_direct_order": {
        "kind": "order",
        "positional": ("symbol", "side", "quantity", "lots"),
        "side": ("side",),
        "type": (),
        "qty": ("quantity",),
        "name": (),
        "trail": (),
    },
}


def _literal(node: ast.expr | None) -> tuple[bool, Any]:
    if node is None:
        return False, None
    try:
        return True, ast.literal_eval(node)
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
        return False, None


def _expr(node: ast.expr) -> str:
    try:
        text = ast.unparse(node)
    except Exception:
        return "…"
    return text if len(text) <= MAX_EXPR else text[: MAX_EXPR - 1] + "…"


def _kind(value: Any) -> str:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    return "json"


def _jsonable(value: Any) -> Any:
    if isinstance(value, tuple):
        return [_jsonable(item) for item in value]
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            raise TypeError
        return {key: _jsonable(item) for key, item in value.items()}
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    raise TypeError


def _chain(tree: ast.Module, class_name: str) -> list[ast.ClassDef]:
    classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}
    chain: list[ast.ClassDef] = []
    todo = [class_name]
    while todo:
        name = todo.pop(0)
        node = classes.get(name)
        if node is None or node in chain:
            continue
        chain.append(node)
        todo.extend(base.id for base in node.bases if isinstance(base, ast.Name))
    return chain


def _methods(chain: list[ast.ClassDef]) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    found: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for cls in chain:
        for node in cls.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name not in found:
                found[node.name] = node
    return found


def _input(arg: ast.arg, default: ast.expr | None) -> dict[str, Any]:
    item: dict[str, Any] = {"name": arg.arg, "required": default is None}
    ok, value = _literal(default)
    if ok:
        try:
            value = _jsonable(value)
        except TypeError:
            ok = False
    if default is not None and not ok:
        item.update(default=None, kind="json", expression=_expr(default))
        return item
    item.update(default=value, kind=_kind(value) if default is not None else "json")
    return item


def _inputs(init: ast.FunctionDef | ast.AsyncFunctionDef | None) -> list[dict[str, Any]]:
    if init is None:
        return []
    args = init.args
    positional = [*args.posonlyargs, *args.args]
    defaults: list[ast.expr | None] = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
    pairs = [*zip(positional, defaults, strict=True), *zip(args.kwonlyargs, args.kw_defaults, strict=True)]
    return [_input(arg, default) for arg, default in pairs if arg.arg not in ENGINE_ARGS][:MAX_INPUTS]


def _self_inputs(init: ast.FunctionDef | ast.AsyncFunctionDef | None, names: set[str]) -> dict[str, str]:
    found: dict[str, str] = {}
    if init is None:
        return found
    for node in ast.walk(init):
        if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Name):
            continue
        if node.value.id not in names:
            continue
        for target in node.targets:
            if (
                isinstance(target, ast.Attribute)
                and isinstance(target.value, ast.Name)
                and target.value.id == "self"
            ):
                found[target.attr] = node.value.id
    return found


class _Outliner:
    def __init__(self, methods, inputs: set[str], attributes: dict[str, str]):
        self.methods = methods
        self.inputs = inputs
        self.attributes = attributes
        self.legs: list[dict[str, Any]] = []

    def run(self) -> list[dict[str, Any]]:
        for name, method in self.methods.items():
            if name != "__init__":
                self._walk(method, method, 0)
        self.legs.sort(key=lambda leg: leg["line"])
        return self.legs[:MAX_LEGS]

    def _walk(self, node: ast.AST, method, loops: int) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            inner = (
                loops + 1
                if isinstance(child, (ast.For, ast.AsyncFor, ast.While, ast.comprehension))
                else loops
            )
            if isinstance(child, ast.Call):
                self._call(child, method, loops > 0)
            self._walk(child, method, inner)

    def _call(self, call: ast.Call, method, repeated: bool) -> None:
        func = call.func
        name = func.attr if isinstance(func, ast.Attribute) else None
        spec = LEG_CALLS.get(name or "")
        if spec is None:
            return
        given: dict[str, ast.expr] = {}
        for index, arg in enumerate(call.args):
            if index < len(spec["positional"]) and not isinstance(arg, ast.Starred):
                given[spec["positional"][index]] = arg
        for keyword in call.keywords:
            if keyword.arg:
                given[keyword.arg] = keyword.value
        leg: dict[str, Any] = {
            "line": call.lineno,
            "call": name,
            "kind": spec["kind"],
            "method": method.name,
            "repeated": repeated,
            "name": self._text(given, spec["name"]),
            "remark": self._text(given, ("remark",)),
            "side": self._words(given, spec["side"], method),
            "option_type": self._words(given, spec["type"], method),
            "segment": self._text(given, ("segment",)) or ("OPT" if spec["kind"] == "leg" else None),
            "lots": self._amount(given.get("lots")),
            "qty": self._amount(next((given[key] for key in spec["qty"] if key in given), None)),
            "trail": self._trail(next((given[key] for key in spec["trail"] if key in given), None)),
        }
        if spec["kind"] == "order":
            leg["symbol"] = self._text(given, ("symbol",))
        self.legs.append(leg)

    def _text(self, given: dict[str, ast.expr], keys: tuple[str, ...]) -> str | None:
        for key in keys:
            ok, value = _literal(given.get(key))
            if ok and isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
                return str(value).strip()[:80]
        return None

    def _words(self, given: dict[str, ast.expr], keys: tuple[str, ...], method) -> list[str] | None:
        for key in keys:
            if key in given:
                choices = self._choices(given[key], method, 0)
                return sorted(choices)[:MAX_CHOICES] if choices else None
        return None

    def _choices(self, node: ast.expr, method, depth: int) -> set[str]:
        ok, value = _literal(node)
        if ok:
            return {str(value).strip().upper()} if isinstance(value, str) and value.strip() else set()
        if isinstance(node, ast.IfExp):
            return self._choices(node.body, method, depth) | self._choices(node.orelse, method, depth)
        if depth >= 3 or not isinstance(node, ast.Name):
            return set()
        found: set[str] = set()
        for sub in ast.walk(method):
            if isinstance(sub, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == node.id for target in sub.targets
            ):
                found |= self._choices(sub.value, method, depth + 1)
            if isinstance(sub, (ast.For, ast.AsyncFor)) and isinstance(sub.target, ast.Name):
                ok, items = _literal(sub.iter) if sub.target.id == node.id else (False, None)
                if ok and isinstance(items, (list, tuple, set)):
                    found |= {
                        item.strip().upper() for item in items if isinstance(item, str) and item.strip()
                    }
        params = [arg.arg for arg in [*method.args.posonlyargs, *method.args.args]]
        if node.id in params:
            position = params.index(node.id) - (1 if params and params[0] == "self" else 0)
            for caller in self.methods.values():
                for sub in ast.walk(caller):
                    if not isinstance(sub, ast.Call) or not isinstance(sub.func, ast.Attribute):
                        continue
                    if sub.func.attr != method.name:
                        continue
                    passed = next((k.value for k in sub.keywords if k.arg == node.id), None)
                    if passed is None and 0 <= position < len(sub.args):
                        passed = sub.args[position]
                    if passed is not None:
                        found |= self._choices(passed, caller, depth + 1)
        return found

    def _amount(self, node: ast.expr | None) -> dict[str, Any] | None:
        if node is None:
            return None
        ok, value = _literal(node)
        if ok and isinstance(value, (int, float)) and not isinstance(value, bool):
            return {"value": value}
        if ok and value is None:
            return None
        if isinstance(node, ast.Name) and node.id in self.inputs:
            return {"input": node.id, "expression": node.id}
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "self"
            and node.attr in self.attributes
        ):
            return {"input": self.attributes[node.attr], "expression": _expr(node)}
        return {"expression": _expr(node)}

    def _trail(self, node: ast.expr | None) -> dict[str, Any] | None:
        if node is None:
            return None
        ok, value = _literal(node)
        if not ok:
            return {"expression": _expr(node)}
        if not isinstance(value, dict) or not value.get("isTrailSL"):
            return None
        return {
            "on": str(value.get("trailSLon") or "val"),
            "x": value.get("trailSL_X"),
            "y": value.get("trailSL_Y"),
        }


def outline(code: str, class_name: str | None = None) -> dict[str, Any]:
    empty: dict[str, Any] = {"class_name": None, "inputs": [], "legs": [], "init": False}
    if not code or not code.strip() or len(code.encode()) > MAX_CODE_BYTES:
        return empty
    result = check(code, class_name)
    if not result.class_name:
        return empty
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return empty
    methods = _methods(_chain(tree, result.class_name))
    init = methods.get("__init__")
    inputs = _inputs(init)
    names = {item["name"] for item in inputs}
    attributes = _self_inputs(init, names)
    legs = _Outliner(methods, names, attributes).run()
    return {"class_name": result.class_name, "inputs": inputs, "legs": legs, "init": init is not None}
