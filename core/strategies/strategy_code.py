from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from typing import Any

from . import aliases, code_rules

BASE_NAMES = frozenset({"Strategy", "MultiStrategy"})
PLAIN_MODULES = ("volrix", "strategy.sdk")
DETECTED_RUN = frozenset(
    {"symbol", "symbols", "timeframe", "intraday", "sl_on_high_low", "trading_days", "trading_days_by"}
)
ENGINE_LINE = re.compile(r"#\s*([A-Za-z_]\w*)\s*:\s*([A-Za-z_]\w*)\.([A-Za-z_][\w.]*)\s*$")
MAX_CODE_BYTES = 400_000


@dataclass
class CodeCheck:
    ok: bool
    class_name: str | None = None
    classes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    detected: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "class_name": self.class_name,
            "classes": self.classes,
            "errors": self.errors,
            "warnings": self.warnings,
            "detected": self.detected,
        }


def is_known_module(name: str | None) -> bool:
    if not name:
        return False
    if any(name == known or name.startswith(known + ".") for known in PLAIN_MODULES):
        return True
    return aliases.is_root(name.split(".")[0])


def _base_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _literal(node: ast.expr) -> Any:
    try:
        return ast.literal_eval(node)
    except (ValueError, SyntaxError):
        return None


def strategy_classes(tree: ast.Module) -> list[str]:
    bases = set(BASE_NAMES)
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and is_known_module(node.module):
            for alias in node.names:
                if alias.name in BASE_NAMES and alias.asname:
                    bases.add(alias.asname)
    found: list[str] = []
    changed = True
    while changed:
        changed = False
        for node in tree.body:
            if not isinstance(node, ast.ClassDef) or node.name in found:
                continue
            if any(_base_name(base) in bases for base in node.bases):
                found.append(node.name)
                bases.add(node.name)
                changed = True
    ordered = [node.name for node in tree.body if isinstance(node, ast.ClassDef) and node.name in found]
    parents = {
        _base_name(base)
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name in found
        for base in node.bases
    }
    leaves = [name for name in ordered if name not in parents]
    return leaves or ordered


def multi_header(code: str) -> bool:
    header = code.lstrip("\ufeff \t\r\n").partition("\n")[0].strip()
    found = ENGINE_LINE.fullmatch(header)
    if found is None or not aliases.is_engine_marker(found[1]):
        return False
    return aliases.is_multi_engine(found[2], found[3])


def imports_strategy(tree: ast.Module) -> bool:
    return any(
        isinstance(node, ast.ImportFrom)
        and is_known_module(node.module)
        and any(alias.name == "Strategy" and alias.asname in (None, "Strategy") for alias in node.names)
        for node in tree.body
    )


def extends_multi(tree: ast.Module, class_name: str | None, strategy_is_multi: bool = False) -> bool:
    multi = {"MultiStrategy"}
    if strategy_is_multi and not imports_strategy(tree):
        multi.add("Strategy")
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and is_known_module(node.module):
            multi.update(a.asname for a in node.names if a.name == "MultiStrategy" and a.asname)
    parents = {
        node.name: {_base_name(base) for base in node.bases}
        for node in tree.body
        if isinstance(node, ast.ClassDef)
    }
    seen: set[str] = set()
    todo = [class_name] if class_name else []
    while todo:
        name = todo.pop()
        if name in multi:
            return True
        if name in seen:
            continue
        seen.add(name)
        todo.extend(base for base in parents.get(name, ()) if base)
    return False


def detected_run(tree: ast.Module) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not aliases.is_runner(_base_name(node.func)):
            continue
        for keyword in node.keywords:
            if keyword.arg == "strategy":
                name = _base_name(keyword.value)
                if name:
                    found["class_name"] = name
            elif (target := aliases.run_keyword(keyword.arg)) in DETECTED_RUN:
                value = _literal(keyword.value)
                if value is not None:
                    found[target] = value
    return found


def check(code: str, class_name: str | None = None, extra_private: frozenset[str] = frozenset()) -> CodeCheck:
    if not code or not code.strip():
        return CodeCheck(ok=False, errors=["Paste the strategy code: one class that extends Strategy."])
    if len(code.encode()) > MAX_CODE_BYTES:
        return CodeCheck(ok=False, errors=["The code is larger than 400 kB."])
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return CodeCheck(ok=False, errors=[f"Line {exc.lineno}: {exc.msg}"])
    unsafe = code_rules.problems(tree, extra_private)
    if unsafe:
        return CodeCheck(ok=False, classes=strategy_classes(tree), errors=unsafe)
    classes = strategy_classes(tree)
    detected = detected_run(tree)
    result = CodeCheck(ok=True, classes=classes, detected=detected)
    if not classes:
        result.ok = False
        result.errors.append("No class extends Strategy. Add `class MyStrategy(Strategy):`.")
        return result
    wanted = class_name or detected.get("class_name")
    if wanted:
        if wanted not in classes:
            result.ok = False
            result.errors.append(
                f"{wanted} isn't a Strategy class in this code. Found: {', '.join(classes)}."
            )
            return result
        result.class_name = wanted
    elif len(classes) == 1:
        result.class_name = classes[0]
    else:
        result.class_name = classes[-1]
        result.warnings.append(
            f"Several Strategy classes found ({', '.join(classes)}); {classes[-1]} will run. "
            "Set the class name to choose another."
        )
    if extends_multi(tree, result.class_name, multi_header(code)):
        result.detected["multi"] = True
        symbols = detected.get("symbols")
        if isinstance(symbols, list) and symbols and all(isinstance(item, str) for item in symbols):
            result.detected["symbols"] = [item.strip().upper() for item in symbols]
            result.detected.setdefault("symbol", result.detected["symbols"][0])
        else:
            result.detected.pop("symbols", None)
    else:
        result.detected.pop("symbols", None)
    return result
