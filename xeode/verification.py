"""Cheap evidence for deciding when to keep the agent's extra review pass."""
from __future__ import annotations

import ast
import re
from pathlib import Path

from . import codemap
from .journal import Journal, State
from .output import clean, shows_failures
from .context import arguments, text_of

def failure_key(call, output):
    """Identify the failing case, not the spelling of the runner or elapsed time."""
    name = call["name"].rsplit(".", 1)[-1]
    errors = re.findall(r"^(?:FAILED |ERROR |E +|[\w.]+(?:Error|Exception):).+$", output, re.M)
    if errors:
        return name, tuple(errors)
    action = text_of(call)
    if name == "run":
        try:
            args = arguments(call)
        except (ValueError, TypeError):
            return name, action, output
        if isinstance(args, dict):
            action = str(args.get("command", "")).strip()
    return name, action, re.sub(r"\bin [\d.]+s\b", "", output)

_RUNNER = re.compile(r"(?:^|[\s/])(?:py\.test|pytest|unittest|jest|vitest|mocha|node --test|"
                     r"(?:npm|yarn|pnpm|cargo|go) (?:run )?test)(?:\s|$)")
_EMPTY = re.compile(r"\b(?:no tests? (?:ran|found|collected|selected)|collected 0 items?|ran 0 tests?|"
                    r"[1-9]\d* (?:skipped|xfailed|pending|ignored|failed|errors?)|skipped=[1-9]\d*)\b"
                    r"|^# (?:skipped|fail) [1-9]", re.I | re.M)
_PASS = re.compile(r"^(?:=+ )?[1-9]\d* passed\b.*\bin [\d.]+s\b|^Ran [1-9]\d* tests? in .*\n\s*OK\s*$"
                   r"|^test result: ok\. [1-9]\d* passed|^\s*Tests:?\s+[1-9]\d* passed\b"
                   r"|^# pass [1-9]\d*|^\s*[1-9]\d* passing\b|^ok\s+\S+\s+[\d.]+s\b", re.M)

def test_result(command: str, status: str, output: str) -> str:
    """Empty means not a recognized test command. Never infer success from exit status alone."""
    if not _RUNNER.search(command):
        return ""
    text = clean(output)
    if status != "exit 0" or shows_failures(output):
        return "test failure"
    if _EMPTY.search(text):
        return "skipped, missing or failed tests"
    if re.search(r"[;&|`<>\n]|\$\(|(?:^|\s)(?:echo|printf)\s", command) or not _PASS.search(text):
        return "no reliable passing test count"
    return "passed"

def _bindings(tree: ast.Module) -> set[str]:
    """Public bindings, not references. Don't treat function locals as module attributes."""
    names = set()

    def bind(target, prefix):
        if isinstance(target, (ast.Tuple, ast.List)):
            for item in target.elts:
                bind(item, prefix)
        elif isinstance(target, ast.Starred):
            bind(target.value, prefix)
        elif isinstance(target, ast.Name) and not target.id.startswith("_"):
            names.add(prefix + target.id)
        elif (prefix and isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
              and target.value.id in ("self", "cls") and not target.attr.startswith("_")):
            names.add(prefix + target.attr)

    def visit(nodes, prefix="", method=False):
        for node in nodes:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                if method:
                    continue
                if not node.name.startswith("_"):
                    names.add(prefix + node.name)
                if isinstance(node, ast.ClassDef):
                    if not node.name.startswith("_"):
                        visit(node.body, prefix + node.name + ".")
                elif prefix:
                    visit(node.body, prefix, True)
            elif isinstance(node, (ast.Import, ast.ImportFrom)) and not method:
                if isinstance(node, ast.ImportFrom) and node.module == "__future__":
                    continue
                for alias in node.names:
                    name = alias.asname or alias.name.split(".")[0]
                    if not name.startswith("_"):
                        names.add(prefix + name)
            elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                    if not method or isinstance(target, ast.Attribute):
                        bind(target, prefix)
                    if not prefix and isinstance(target, ast.Name) and target.id == "__all__":
                        names.add("__all__")
                        if node.value:
                            for part in ast.walk(node.value):
                                if isinstance(part, ast.Constant) and isinstance(part.value, str) and part.value.isidentifier():
                                    names.add("__all__." + part.value)
            elif isinstance(node, (ast.If, ast.Try, ast.With, ast.AsyncWith, ast.For, ast.While)):
                visit(node.body, prefix, method)
                visit(getattr(node, "orelse", []), prefix, method)
                if isinstance(node, ast.Try):
                    for handler in node.handlers:
                        visit(handler.body, prefix, method)
                    visit(node.finalbody, prefix, method)
    visit(tree.body)
    return names

def _api(tree: ast.Module) -> dict:
    """Compare public Python call signatures, including class methods and defaults."""
    result = {}
    def visit(nodes, prefix=""):
        for node in nodes:
            if not isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if node.name.startswith("_") and node.name != "__init__":
                continue
            key = prefix + node.name
            if isinstance(node, ast.ClassDef):
                result[key] = tuple(map(ast.dump, node.bases))
                visit(node.body, key + ".")
            else:
                result[key] = (type(node), ast.dump(node.args), ast.dump(node.returns) if node.returns else "",
                               tuple(map(ast.dump, node.decorator_list)))
    visit(tree.body)
    return result

def _assertions(source: str) -> set[str]:
    result = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Assert):
            result.add(ast.dump(node))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            owner = node.func.value
            if isinstance(owner, ast.Name) and (
                    owner.id == "self" and node.func.attr.startswith("assert")
                    or owner.id == "pytest" and node.func.attr == "raises"):
                result.add(ast.dump(node))
    return result

def _source(journal: Journal, state: State) -> str:
    if not state.blob:
        return ""
    path = journal.blobs / state.blob
    if path.stat().st_size > codemap.MAX_FILE:
        raise ValueError("large file")
    return path.read_text(encoding="utf-8")

def concern(journal: Journal, states: dict[str, tuple[State, State]], result: str, *, compatibility_only=False) -> str:
    """Return a reason for review, not a claim of coverage. Inspect immutable undo blobs only."""
    if not states or len(states) > 20:
        return "" if compatibility_only else "change set too large or not fully recorded"
    issue = "change set not fully recorded" if journal.unsaved else ""
    removed = []
    tested = implemented = False
    for name, (before, after) in states.items():
        suffix = Path(name).suffix.lower()
        if not after.blob:
            issue = issue or "a file was removed"
            continue
        if suffix not in codemap.DEFINITIONS:
            continue
        if suffix != ".py":
            issue = issue or "public signatures not verified for this language"
            continue
        try:
            if codemap.TEST.search(name.replace("\\", "/")):
                if compatibility_only or result != "passed":
                    continue
                old, new = _source(journal, before), _source(journal, after)
                tested |= bool(_assertions(new) - _assertions(old))
            else:
                if compatibility_only and not before.blob:
                    continue
                old, new = _source(journal, before), _source(journal, after)
                implemented |= old.strip() != new.strip()
                a, b = ast.parse(old), ast.parse(new)
                missing = _bindings(a) - _bindings(b)
                if missing:
                    removed.append(f"{name[:120]!r}: " + ", ".join(k[:100] for k in sorted(missing)[:6]))
                if compatibility_only:
                    continue
                previous, current = _api(a), _api(b)
                changed = [str(k) for k, v in previous.items() if current.get(k) != v]
                if changed:
                    issue = issue or ("public signature, default or export changed: "
                                      + repr(name)[:120] + " " + ", ".join(changed[:4])[:200]
                                      + "; exercise an existing caller with omitted arguments")
        except (OSError, ValueError, SyntaxError, RecursionError, OverflowError):
            issue = issue or "source could not be checked"
    if removed:
        return ("Removed public names: " + "; ".join(removed)[:700] +
                ". Check callers and fixtures, including monkeypatch targets. Preserve compatibility unless removal was requested.")
    if compatibility_only:
        return ""
    if result != "passed":
        return result or "no confirmed test run for this edit"
    if issue:
        return issue
    if not implemented:
        return "no implementation change verified"
    if not tested:
        return "no new test assertion detected; check a behavior that fails on the original implementation"
    return ""
