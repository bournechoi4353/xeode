"""Bounded TypeScript navigation hints, without executing repository code or loading plugins."""
from __future__ import annotations

import re
from collections import defaultdict

from .codemap import MAX_FILE, TEST
from .observations import source
from .output import clip_line, preview, safe
from .tools import SKIP_DIRS

IDENT = r"[a-zA-Z_$][\w$]*"
DECL = re.compile(r"^\s*(?:(?:export|default|declare|abstract|async)\s+)*(?:class|interface|type|enum|function|const|let|namespace)\s+(" + IDENT + ")")
IMPORT = re.compile(r"^\s*(?:import|export)\s+(?:type\s+)?\{([^}]{1,2000})\}\s+from\s+['\"]([^'\"]+)['\"]", re.M)

def navigate(tools, target, text, symbol):
    """Show likely links; same-spelled symbols in unrelated modules can also match."""
    if not re.fullmatch(IDENT, symbol) or len(symbol) > 128:
        return "Use a single TypeScript identifier, '*' for an outline, or a line range."
    groups = defaultdict(list)
    wanted = {symbol}
    if len(text) > MAX_FILE:
        return "Large TypeScript file; use search or a line range."
    for match in IMPORT.finditer(text):
        for spec in match[1].split(","):
            names = spec.strip().removeprefix("type ").split()
            if symbol in names:
                wanted.add(names[0])
    wanted = {n for n in wanted if re.fullmatch(IDENT, n)}
    dependencies = set()
    budget, remaining = 5_000_000, 500

    def scan(path, body):
        file = tools._name(path)
        lines = body.splitlines()
        local = set(wanted)
        def add(kind, number, snippet):
            if len(groups[kind]) < 8:
                groups[kind].append(f"{kind} {clip_line(safe(file), 130)}:{number} {clip_line(safe(' '.join(snippet.split())), 165)}")

        for match in IMPORT.finditer(body):
            for spec in match[1].split(","):
                names = spec.strip().removeprefix("type ").split()
                if names and names[0] in wanted:
                    if len(names) == 3 and names[1] == "as":
                        local.add(names[2])
                    add("link", body.count("\n", 0, match.start(1)) + 1, spec + " from " + match[2])
        declarations = []
        for i, line in enumerate(lines):
            if not line.strip() or line.lstrip().startswith(("//", "/*", "*")):
                continue
            declaration = DECL.match(line)
            if declaration and declaration[1] in local:
                # Include multiline type parameters and arguments, not a whole function body.
                signature = line.strip()
                for extra in lines[i+1:i+7]:
                    if len(signature) >= 240 or signature.endswith((";", "}")):
                        break
                    if (signature.count("(") <= signature.count(")") and signature.count("<") <= signature.count(">")
                            and not signature.endswith(("=", ",", ":", "|", "&"))):
                        break
                    signature += " " + extra.strip()
                if "function " in signature:
                    signature = signature.split(" {", 1)[0]
                add("definition", i+1, signature)
                if path == target:
                    dependencies.update(re.findall(IDENT, signature))
                continue
            if declaration:
                declarations.append((declaration[1], i+1, line))
            words = set(re.findall(IDENT, line))
            if not words.intersection(local):
                continue
            if line.lstrip().startswith(("import ", "export {", "export type {")):
                if "{" not in line or " from " not in line:
                    add("link", i+1, line)
            elif TEST.search(file):
                add("test", i+1, line)
            elif words.intersection(("implements", "extends")):
                add("implementation", i+1, line)
            else:
                add("reference", i+1, line)
        for name, number, line in declarations:
            if name in dependencies:
                add("dependency", number, line)
    scan(target, text)
    if tools._inside(target):
        for path in tools.files(tools.root):
            if path == target or path.suffix.lower() not in (".ts", ".tsx", ".cts", ".mts"):
                continue
            if SKIP_DIRS.intersection(path.relative_to(tools.root).parts):
                continue
            if not remaining or budget <= 0:
                break
            remaining -= 1
            data = source(tools, tools._name(path))
            if data:
                body = data[1]
                budget -= len(body)
                if len(body) <= MAX_FILE and any(n in body for n in wanted | dependencies):
                    scan(path, body)
    order = ("definition", "implementation", "test", "link", "dependency", "reference")
    rows = [groups[k][i] for i in range(8) for k in order if i < len(groups[k])]
    body, cut = preview("\n".join(rows), min(1200, tools.config.read_tokens))
    return ("TypeScript candidates (partial, by name; verify aliases and scope):\n" +
            (body or "No matches; try search or a line range.") + ("\n[truncated]" if cut else ""))
