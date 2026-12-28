"""Present shell output, never predict it in place of running a command."""
from __future__ import annotations

import hashlib
import re
import shlex

from .config import WINDOWS
from .output import MAX_LINE, clip_line, estimate, safe

LOCATION = re.compile(r'^(?:\s*File "([^"]+)", line (\d{1,8})|([^\s:]+):(\d{1,8})(?=[: ]|$))')

def listing_delta(history, command, listing):
    """Fold exact runs from a previous complete preview of this compound command.

    Keep the edges around edits. Never infer file coordinates from shell output,
    or store the command or its contents in this bounded index.
    """
    if not command or not 600 <= len(listing) <= 100_000:
        return listing
    lines = listing.split("\n")
    if not 8 <= len(lines) <= 2000:
        return listing
    key = hashlib.sha256(command.encode("utf-8", "surrogatepass")).digest()
    previous = history.pop(key, ())
    current = tuple(hashlib.sha256(line.encode("utf-8", "surrogatepass")).digest() for line in lines)
    history[key] = current
    if len(history) > 12:
        del history[next(iter(history))]
    if not previous:
        return listing
    result, i = [], 0
    while i < len(lines):
        if i >= len(previous) or previous[i] != current[i]:
            result.append(lines[i])
            i += 1
            continue
        start = i
        while i < min(len(previous), len(lines)) and previous[i] == current[i]:
            i += 1
        lo, hi = start + 1, i - 1
        if hi - lo >= 4 and sum(map(len, lines[lo:hi])) >= 240:
            result.extend((lines[start], f"[output lines {lo+1}-{hi} same as above]", lines[i-1]))
        else:
            result.extend(lines[start:i])
    return "\n".join(result)

def source(tools, name):
    from .tools import ToolError, is_sensitive
    try:
        path = tools._path(name)
        if not tools._inside(path) or ".." in path.parts or is_sensitive(path):
            return
        if any(p.lower() == ".git" for p in path.relative_to(tools.root).parts):
            return
        if path.resolve() != path or not path.is_file() or path.stat().st_size > 500_000:
            return
        tools._keep_out(path)
        return path, tools._text(path, exact=True)
    except (OSError, ValueError, RuntimeError, ToolError):
        return

def search_rows(lines, wanted, hits, seen):
    """Keep every match coordinate. Elide only known context or exact repeats."""
    rows, previous, numbers = [], None, []
    known = set()
    if seen and len(wanted) >= 6:
        known = {j for j in wanted if j not in hits and any(a <= j+1 <= b for a, b in seen)}
    for j in wanted:
        raw = lines[j]
        value = None if j in known else raw
        if numbers and (value != previous or len(numbers) == 12):
            rows.append((numbers, previous))
            numbers = []
        numbers.append(str(j+1))
        previous = value
    if numbers:
        rows.append((numbers, previous))
    return [f"{','.join(nums)}: " + ("[unchanged context above]" if text is None else clip_line(text, 200))
            for nums, text in rows]

def grep_rows(tools, output, annotated, command):
    """Share only exact numbered matches from a complete preview, never inferred ranges."""
    if not re.search(r"\b(?:grep|rg|egrep|fgrep)\b", command):
        return annotated
    files, rows, last = {}, [], ""
    for line, shown in zip(output.split("\n"), annotated.split("\n")):
        match = re.fullmatch(r"([^\s:]+):([1-9]\d{0,7}):(.*)", line)
        if not match:
            last = ""
            rows.append(shown)
            continue
        name, number, body = match.groups()
        if name not in files and len(files) < 12:
            data = source(tools, name)
            if data:
                path, text = data
                files[name] = path, hashlib.sha256(text.encode()).hexdigest(), tools._lines(text), []
            else:
                files[name] = None
        entry = files.get(name)
        if entry:
            _, _, lines, spans = entry
            n = int(number)
            if n <= len(lines) and lines[n-1] == body:
                spans.append((n, n))
        rows.append(shown[len(name)+1:] if name == last else shown)
        last = name
    for entry in files.values():
        if entry:
            path, digest, _, spans = entry
            if spans:
                old, ranges = tools.seen.get(path, ("", []))
                tools.seen[path] = digest, tools._merge((ranges if digest == old else []) + spans)
    grouped = "\n".join(rows)
    return grouped if len(annotated) - len(grouped) > 180 else annotated

def annotate(tools, output, command):
    """Label exact spans only. Keep diagnostics intact and bound incidental file access."""
    from .codemap import outline
    matches = re.search(r"\b(?:grep|rg|egrep|fgrep)\b", command)
    if not matches and not tools.failed:
        return output
    files, labeled, result = {}, set(), []
    words = command.split()
    single = words[-1] if matches and words else ""
    for line in output.split("\n"):
        result.append(line)
        if len(labeled) >= 12:
            continue
        if m := LOCATION.match(line):
            name, number = m[1] or m[3], int(m[2] or m[4])
        elif single and (m := re.match(r"^(\d{1,8}):", line)):
            name, number = single, int(m[1])
        else:
            continue
        if name not in files:
            if len(files) >= 8:
                continue
            data = source(tools, name)
            files[name] = list(outline(*data)) if data else []
        for symbol, a, b, _ in reversed(files[name]):
            if a <= number <= (b or a):
                if (name, a) not in labeled:
                    labeled.add((name, a))
                    result[-1] += f"  [{clip_line(safe(symbol), 80)}:{a}" + (f"-{b}" if b else "") + "]"
                break
    return "\n".join(result)

def requests(command):
    """Only simple, untransformed ranges; decoded stdout must also match exactly."""
    for step in re.split(r"&&|[;\n]", re.sub(r"(?<=p);(?=\d)", " ", command)):
        words = shlex.split(step)
        if not words:
            continue
        numbered = words[:2] in (["nl", "-ba"], ["cat", "-n"])
        if numbered:
            if len(words) == 3:
                yield words[2], 1, None, True
                continue
            if len(words) != 7 or words[3:6] != ["|", "sed", "-n"]:
                raise ValueError
            words = ["sed", "-n", words[6], words[2]]
        if words[0] == "cat":
            for name in words[1:]:
                yield name, 1, None, False
        elif len(words) == 4 and words[:2] == ["sed", "-n"]:
            for part in words[2].split():
                m = re.fullmatch(r"(\d+)(?:,(\d+|\$))?p", part)
                if not m:
                    raise ValueError
                yield words[3], int(m[1]), None if m[2] == "$" else int(m[2] or m[1]), numbered
        elif words[0] in ("head", "tail") and len(words) >= 2:
            count = int("".join(words[1:-1]).removeprefix("-n").removeprefix("-") or "10")
            yield (words[-1], 1, count, False) if words[0] == "head" else (words[-1], -count, None, False)
        else:
            raise ValueError

def present(tools, command, output):
    """Share the read ledger. A second request for omitted lines borrows one extra budget.
    Spend on unseen lines across all regions before giving spare space to the largest."""
    if len(output) > 2_000_000:
        return
    try:
        wanted = list(requests(command))
    except ValueError:
        return
    if not 1 <= len(wanted) <= 16:
        return
    regions, raw, files = [], [], {}
    for name, start, end, numbered in wanted:
        if name not in files:
            data = source(tools, name)
            if not data:
                return
            path, text = data
            # Match windows.text's stdout decoding, but hash the original file
            # so read, search and patch still agree on the revision.
            lines = (text.replace("\r\n", "\n") if WINDOWS else text).splitlines(True)
            if any(not s.endswith("\n") for s in lines[:-1]):
                return  # read and shell must agree on line boundaries
            files[name] = path, hashlib.sha256(text.encode()).hexdigest(), lines
        path, digest, lines = files[name]
        if start < 0:
            start = max(1, len(lines) + start + 1)
        block = lines[start - 1:end]
        if not block or start < 1:
            return
        if numbered:
            raw.extend(f"{i:6}\t{s}" for i, s in enumerate(block, start))
            block = [f"{i}:{s}" for i, s in enumerate(block, start)]
        else:
            raw.extend(block)
        regions.append((path, digest, start, [s.removesuffix("\n") for s in block]))
    if "".join(raw) != output or safe(output) != output or "\r" in output or any(not s.endswith("\n") for s in raw[:-1]):
        return

    groups, debt = [], False
    # Don't archive an otherwise complete listing just for removing number padding.
    shortened = False
    for path, digest, start, block in regions:
        known, ranges = tools.seen.get(path, ("", []))
        stop = start + len(block) - 1
        gaps = tools.debt.get((path, digest), [])
        debt |= any(a <= stop and b >= start for a, b in gaps)
        rows, i = [], start
        for a, b in ranges if known == digest else ():
            a, b = max(a, start), min(b, stop)
            tools.overlap += max(0, b - a + 1)
            if b - a < 2 or len("\n".join(block[a-start:b-start+1])) < 120:
                continue
            rows.extend((j, j, block[j-start]) for j in range(i, a))
            rows.append((a, b, f"[{tools._name(path)}:{a}-{b} unchanged; see above]"))
            shortened = True
            i = b + 1
        rows.extend((j, j, block[j-start]) for j in range(i, stop + 1))
        groups.append(rows)
    budget = tools.config.output_show_tokens * (2 if debt else 1)
    costs = [sum(estimate(s) for _, _, s in rows) for rows in groups]
    # A broad first look at a large file gets a declaration index instead
    # of thousands of middle lines. Explicit ranges and retries keep priority.
    index_rows = []
    if (not debt and not shortened and len(wanted) == 1 and wanted[0][1:3] == (1, None)
            and costs[0] > 4000 and budget > 3000):
        from .codemap import outline
        path, text = data
        index_rows = [(a, clip_line(lines[a-1].strip(), 110)) for _, a, _, _ in outline(path, text)
                      if a <= len(lines)]
        if 4 <= len(index_rows) <= len(lines) // 3:
            budget = 2400
        else:
            index_rows = []
    shares = [0] * len(groups)
    for remaining, index in zip(range(len(groups), 0, -1), sorted(range(len(groups)), key=costs.__getitem__)):
        shares[index] = min(costs[index], budget // remaining)
        budget -= shares[index]
    shown = []
    for (path, digest, start, block), rows, share in zip(regions, groups, shares):
        known, ranges = tools.seen.get(path, ("", []))
        seen = list(ranges) if known == digest else []
        if len(groups) > 1 and share < sum(estimate(s) for _, _, s in rows):
            shown.append(f"[{tools._name(path)}:{start}-{start+len(block)-1}]")
        lo, hi = 0, len(rows)
        left = share // 2
        while lo < hi and estimate(rows[lo][2]) <= left:
            left -= estimate(rows[lo][2])
            lo += 1
        left += share - share // 2
        while hi > lo and estimate(rows[hi-1][2]) <= left:
            left -= estimate(rows[hi-1][2])
            hi -= 1
        while lo < hi and estimate(rows[lo][2]) <= left:
            left -= estimate(rows[lo][2])
            lo += 1
        omitted = []
        for index, (a, b, line) in enumerate(rows):
            if lo <= index < hi:
                if index == lo:
                    shortened = True
                    omitted.append((a, rows[hi-1][1]))
                    shown.append(f"[... lines {a}-{rows[hi-1][1]} left out ...]")
                    if index_rows:
                        middle = [f"{n}:{line}" for n, line in index_rows if a <= n <= rows[hi-1][1]]
                        if middle:
                            from .output import preview
                            shown.append("[declarations in omitted region]")
                            shown.append(preview("\n".join(middle), 500)[0])
                continue
            shown.append(clip_line(line))
            if len(line) <= MAX_LINE:
                seen.append((a, b))
            else:
                shortened = True
        tools.seen[path] = digest, tools._merge(seen)
        stop = start + len(block) - 1
        gaps = tools.debt.get((path, digest), [])
        unpaid = [(a, min(b, start - 1)) for a, b in gaps if a < start]
        unpaid += [(max(a, stop + 1), b) for a, b in gaps if b > stop]
        tools.debt[path, digest] = tools._merge(unpaid + omitted)
    short = "\n".join(shown)
    return short, shortened
