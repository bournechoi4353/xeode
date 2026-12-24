"""A small map of the project: its most-referenced files and the names they define."""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from .output import clip_line, estimate
from .tools import is_sensitive

_JS = r"^(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:abstract\s+)?(?:function\*?|class|interface|enum)\s+(\w+)" \
      r"|^export\s+(?:const|type|let)\s+(\w+)"
_TYPED = r"^\s*(?:[\w@]+\s+)*?(?:class|interface|enum|struct|record|protocol|object|func|fun)\s+(\w+)"
DEFINITIONS = {suffix: re.compile(pattern, re.M) for suffixes, pattern in {
    ".py": r"^(?:async\s+)?(?:def|class)\s+(\w+)|^    (?:async\s+)?def\s+([a-z]\w*)",
    ".js .jsx .ts .tsx .mjs .cjs .vue .svelte": _JS,
    ".go": r"^func\s+(?:\([^)]*\)\s*)?(\w+)|^type\s+(\w+)",
    ".rs": r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:fn|struct|enum|trait)\s+(\w+)",
    ".java .kt .cs .swift .scala": _TYPED,
    ".rb": r"^\s*(?:def|class|module)\s+(?:self\.)?(\w+)",
    ".c .h .cc .cpp .hpp": r"^(?:struct|class|enum)\s+(\w+)|^[A-Za-z_][\w\s*&<>:,]*?\b(\w+)\([^;]*$",
    ".php": r"^\s*(?:\w+\s+)*?(?:function|class|interface|trait)\s+(\w+)",
}.items() for suffix in suffixes.split()}
MAX_FILE, MAX_TOTAL, MAX_NAMES = 200_000, 20_000_000, 12
TEST = re.compile(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_|[._]test\.|\.spec\.")


def build(root: Path, files: list[Path], tokens: int) -> str:
    """Same files in, same map out, so it doesn't disturb caching."""
    defined: dict[str, list[str]] = {}
    used: Counter[str] = Counter()  # name -> files that mention it
    total = 0
    for path in files:
        pattern = DEFINITIONS.get(path.suffix.lower())
        if not pattern or is_sensitive(path) or path.is_symlink():
            continue
        try:
            size = path.stat().st_size
            if size > MAX_FILE or total + size > MAX_TOTAL:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        total += size
        used.update(set(re.findall(r"\w{3,}", text)))
        names = [next(filter(None, m.groups()), "") for m in pattern.finditer(text)]
        if names := list(dict.fromkeys(n for n in names if len(n) > 2)):
            defined[path.relative_to(root).as_posix()] = names

    def score(name: str) -> float:
        # Names used nearly everywhere (get, main) say little about a file.
        others = used[name] - 1
        return others if others <= max(3, len(defined) / 2) else 0

    ranked = sorted(defined, key=lambda f: (-sum(map(score, defined[f])) * (0.2 if TEST.search(f) else 1), f))
    chosen = {}
    for file in ranked:
        top = set(sorted(defined[file], key=lambda n: -score(n))[:MAX_NAMES])
        line = clip_line(f"{file}: {', '.join(n for n in defined[file] if n in top)}", 400)
        tokens -= estimate(line)
        if tokens < 0:
            break
        chosen[file] = line
    return "\n".join(chosen[f] for f in sorted(chosen))
