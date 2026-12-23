"""A look at model.py before it runs. This catches mistakes and obvious misuse; the sandbox is what contains it."""
from __future__ import annotations

import ast

from .errors import DesignError

MODULES = {"xeode3d", "build123d", "math", "random", "itertools", "functools", "operator", "dataclasses", "typing",
           "collections", "enum", "statistics", "fractions", "numpy", "__future__"}
BANNED = {"eval", "exec", "compile", "open", "input", "breakpoint", "globals", "locals", "vars", "getattr", "setattr",
          "delattr", "help", "exit", "quit", "memoryview"}


class CheckError(DesignError):
    def __init__(self, line: int, cause: str, fix: str = ""):
        super().__init__(cause, fix)
        self.line = line


def check(source: str) -> ast.Module:
    try:
        tree = ast.parse(source, "model.py")
    except SyntaxError as e:
        raise CheckError(e.lineno or 0, f"syntax error: {e.msg}") from None
    except (ValueError, RecursionError, MemoryError) as e:
        raise CheckError(0, f"model.py can't be read: {e}") from None
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = ["." if node.level else node.module or "."]
        for name in names:
            if name.split(".")[0] not in MODULES:
                raise CheckError(node.lineno, f"model.py can't import {name}", f"it may use {', '.join(sorted(MODULES - {'__future__'}))}")
        word = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""
        if (isinstance(node, ast.Name) and word in BANNED) or (word.startswith("__") and word != "__name__"):
            raise CheckError(node.lineno, f"model.py can't use {word}", "a design only needs shapes, numbers and parts")
    return tree


def owner(tree: ast.Module, line: int) -> str:
    """The part or name being made on a line, for error messages."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.Expr)) and node.lineno <= line <= (node.end_lineno or node.lineno):
            for call in ast.walk(node):
                if (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.args
                        and isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str)
                        and call.func.id in ("part", "param", "screws", "insert", "bearing", "gears", "hinge", "snap", "pivot", "slider", "imported")):
                    return f"{call.func.id} {call.args[0].value}"
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                return node.targets[0].id
    return ""
