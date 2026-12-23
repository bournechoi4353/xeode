"""The tasks that xeode was developed with, for xeode and for Codex. The comparison to go by is ../run.py: its jobs are new.

    python benchmarks/tuning/compare.py codex --codex PATH --model NAME [--runs 2]
    python benchmarks/tuning/compare.py xeode --model NAME [--runs 2]
    python benchmarks/tuning/compare.py report

The larger tasks in heavy.py run with --heavy --django PATH --python PATH: Django's unpacked source
distribution, and a Python that has pytest, asgiref and sqlparse. --new runs the programs in newcode.py,
and --suites the two big ones in suites.py, which are checked with public test suites.

Uses your real plan allowance. Codex runs as its own program with its own sign-in;
this script never reads its credentials. Codex's personal config is ignored so
plugins and MCP servers don't inflate its numbers. Each result is checked by code
the agents don't see.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import heavy
import newcode
import suites

REPO = Path(__file__).resolve().parents[2]
RESULTS = Path(__file__).with_name("results.jsonl")

REDIRECT_CHECK = """
import httpx
def handler(r):
    if r.url.host == "a.example": return httpx.Response(302, headers={"location": "https://b.example/"})
    return httpx.Response(200, json=dict(r.headers))
c = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
assert "authorization" not in c.get("https://a.example/", headers={"Authorization": "x"}).json()
"""
FEATURE_CHECK = """
import httpx
R = httpx.Response
assert R(429, headers={"Retry-After": "7"}).retry_after == 7 and R(429).retry_after is None
assert R(429, headers={"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"}).retry_after is None
"""
NOISY_TESTS = """
import pytest
from httpx._utils import is_ipv4_hostname

@pytest.mark.parametrize("n", range(1500))
def test_addresses(n):
    print("checking", n)
    assert is_ipv4_hostname(f"10.0.{n // 256}.{n % 256}")

def test_cidr():
    assert is_ipv4_hostname("10.0.0.0/8")
"""

RENAME_CHECK = """
import ast, pathlib, re, httpx
text = {p: p.read_text() for p in pathlib.Path("httpx").rglob("*.py")}
assert not [p for p, t in text.items() if "trust_env" in t], "old name left"
c = httpx.Client(use_environment=False); assert c.use_environment is False and httpx.AsyncClient().use_environment is True
assert httpx.create_ssl_context(use_environment=False)
import inspect; assert "use_environment" in inspect.signature(httpx.get).parameters
want = 70; got = sum(len(re.findall("use_environment", t)) for t in text.values()); assert got >= want - 4, got
"""
SPLIT_CHECK = """
import ast, httpx, pathlib
from httpx._models import Headers, Cookies, Request, Response
from httpx._headers import Headers as H, _obfuscate_sensitive_headers, _normalize_header_key
from httpx._cookies import Cookies as C
assert H is Headers is httpx.Headers and C is Cookies is httpx.Cookies
names = lambda f: {n.name for n in ast.parse(pathlib.Path(f).read_text()).body if isinstance(n, (ast.ClassDef, ast.FunctionDef))}
assert names("httpx/_models.py").isdisjoint({"Headers", "Cookies", "_obfuscate_sensitive_headers", "_normalize_header_key", "_normalize_header_value"}), names("httpx/_models.py")
import subprocess; old = ast.parse(subprocess.run(["git", "show", "HEAD:httpx/_models.py"], capture_output=True, text=True).stdout)
body = lambda tree, n: next(ast.dump(x) for x in tree.body if getattr(x, "name", "") == n)
for f, n in (("_headers", "Headers"), ("_headers", "_normalize_header_value"), ("_cookies", "Cookies")): assert body(old, n) == body(ast.parse(pathlib.Path(f"httpx/{f}.py").read_text()), n), n
c = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, headers={"set-cookie": "a=b"})))
c.get("https://x.example/"); assert c.cookies["a"] == "b" and "[secure]" in repr(Headers({"authorization": "x"}))
"""
TASKS = {
    "bugfix": {
        "edit": ("httpx/_client.py", "if not _is_https_redirect(request.url, url):",
                 "if _is_https_redirect(request.url, url):"),
        "prompt": "When a request is redirected to a different host, the Authorization header is still sent. "
                  "Find the cause and fix it, and add a regression test in tests/.",
        "check": REDIRECT_CHECK},
    "feature": {
        "prompt": "Add a `retry_after` property to httpx.Response: the Retry-After header as an int number of "
                  "seconds, or None if it is missing or isn't a whole number. Add a short test in tests/.",
        "check": FEATURE_CHECK},
    "noisy-tests": {
        "edit": ("httpx/_utils.py", 'IPv4Address(hostname.split("/")[0])', "IPv4Address(hostname)"),
        "files": {"tests/test_utils.py": NOISY_TESTS},
        "prompt": "Run `python -m pytest -v` and fix the failing test by correcting the library, not the test.",
        "check": "from httpx._utils import is_ipv4_hostname as f\nassert f('10.0.0.0/8') and not f('x.example')"},
    "rename": {
        "files": {"tests/test_env.py": "import httpx\n\ndef test_env():\n    assert httpx.Client(trust_env=False).trust_env is False\n"},
        "prompt": "Rename the trust_env option to use_environment everywhere in the package: parameters, attributes, docstrings and tests. "
                  "Don't keep the old name.",
        "check": RENAME_CHECK},
    "split": {
        "files": {"tests/test_models.py": "import httpx\n\ndef test_headers():\n    assert httpx.Headers({'A': '1'})['a'] == '1'\n\ndef test_cookies():\n    assert httpx.Cookies({'a': 'b'})['a'] == 'b'\n"},
        "prompt": "httpx/_models.py is too long. Move Headers, with the private helpers that are about headers, to httpx/_headers.py and Cookies to "
                  "httpx/_cookies.py, without changing how anything works. Importing them from httpx._models must keep working.",
        "check": SPLIT_CHECK},
}


def prepare(task: dict, folder: Path, django: str | None) -> None:
    import httpx
    if task.get("django"):
        shutil.copytree(django, folder, dirs_exist_ok=True)
    if "django" in task or "empty" in task:
        (folder / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n")
        for name, old, new in task.get("edits", []):
            source = (folder / name).read_text()
            assert source.count(old) == 1, f"benchmark edit no longer applies to {name}"
            (folder / name).write_text(source.replace(old, new))
        return commit(folder)
    shutil.copytree(Path(httpx.__file__).parent, folder / "httpx", ignore=shutil.ignore_patterns("__pycache__"))
    (folder / "tests").mkdir()
    (folder / "conftest.py").write_text("")
    (folder / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n")
    for name, text in task.get("files", {}).items():
        (folder / name).write_text(text)
    if "edit" in task:
        name, old, new = task["edit"]
        source = (folder / name).read_text()
        assert source.count(old) == 1, f"benchmark edit no longer applies to {name}"
        (folder / name).write_text(source.replace(old, new))
    commit(folder)


def commit(folder: Path) -> None:
    for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=b", "-c", "user.email=b@b", "commit", "--allow-empty", "-qm", "start"]):
        subprocess.run(["git", *args], cwd=folder, check=True)


def run_codex(args, prompt: str, folder: Path, env: dict) -> dict:
    out = subprocess.run(
        [args.codex, "exec", "--json", "--ephemeral", "--ignore-user-config", "-s", "workspace-write",
         "-m", args.model, "-c", f'model_reasoning_effort="{args.effort}"', "-C", str(folder), prompt],
        capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=1800)
    total, steps = defaultdict(int), 0
    for line in out.stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        steps += event.get("type") == "item.completed"
        for key, value in (event.get("usage") or {}).items():
            total[key] += value if isinstance(value, int) else 0
        if event.get("type") in ("error", "turn.failed"):
            print("  codex:", json.dumps(event)[:300])
    return {"input": total["input_tokens"], "cached": total["cached_input_tokens"], "output": total["output_tokens"],
            "reasoning": total["reasoning_output_tokens"], "raw": dict(total), "steps": steps}


def run_xeode(args, prompt: str, folder: Path, env: dict) -> dict:
    sys.path.insert(0, str(REPO))
    from xeode import usage
    out = subprocess.run([sys.executable, "-m", "xeode", "--auto", "--model", args.model, "--effort", args.effort,
                          "-p", prompt], cwd=folder, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                         env=env | {"PYTHONPATH": str(REPO)}, timeout=1800)
    if out.returncode:
        print("  xeode:", out.stderr[-300:])
    u = usage.total(usage.read(project=str(folder)))
    return {"input": u.input, "cached": u.cached, "output": u.output, "reasoning": u.reasoning,
            "cache_write": u.cache_write, "steps": u.requests}


def report() -> None:
    groups = defaultdict(list)
    for line in RESULTS.read_text().splitlines():
        row = json.loads(line)
        groups[row["task"], row["tool"], row["model"], row["effort"]].append(row)
    print("Averages. 'new' is uncached input plus output.")
    print(f"{'task':<16}{'tool':<15}{'model':<18}{'effort':<8}{'passed':<8}{'input':>9}{'cached':>9}{'output':>8}{'new':>9}{'secs':>6}")
    for (task, tool, model, effort), rows in sorted(groups.items()):
        mean = lambda k: sum(r.get(k, 0) for r in rows) / len(rows)
        new = mean("input") - mean("cached") + mean("output")
        print(f"{task:<16}{tool:<15}{model:<18}{effort:<8}{sum(r['passed'] for r in rows)}/{len(rows):<6}"
              f"{mean('input'):>9,.0f}{mean('cached'):>9,.0f}{mean('output'):>8,.0f}{new:>9,.0f}{mean('seconds'):>6.0f}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("tool", choices=["codex", "xeode", "report"])
    parser.add_argument("--codex", default="codex", help="path to the Codex program")
    parser.add_argument("--model")
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--task", choices=[*TASKS, *heavy.TASKS, *newcode.TASKS, *suites.TASKS], action="append")
    parser.add_argument("--heavy", action="store_true")
    parser.add_argument("--new", action="store_true", help="the programs in newcode.py")
    parser.add_argument("--suites", action="store_true", help="the two big programs in suites.py")
    parser.add_argument("--django")
    parser.add_argument("--python", default=sys.executable, help="the Python the agents and checks use")
    parser.add_argument("--label", help="name for these results, to compare versions")
    parser.add_argument("--keep", help="save each run's changes in this folder")
    args = parser.parse_args()
    if args.tool == "report":
        return report()
    if not args.model:
        parser.error("--model is required, so both tools use the same one")
    runner = {"codex": run_codex, "xeode": run_xeode}[args.tool]
    env = os.environ | {"PATH": f"{Path(args.python).parent}:{os.environ['PATH']}", "PYTHONDONTWRITEBYTECODE": "1"}
    lock = threading.Lock()
    tasks = TASKS | heavy.TASKS | newcode.TASKS | suites.TASKS
    names = args.task or [*(heavy.TASKS if args.heavy else newcode.TASKS if args.new else suites.TASKS if args.suites else TASKS)]
    if set(names) & set(suites.TASKS):
        suites.fetch()

    def run_task(name: str) -> None:
        for n in range(args.runs):  # one after another, so repeats don't compete
            with tempfile.TemporaryDirectory(prefix="xeode-bench-") as tmp:
                folder = Path(tmp).resolve() / "project"
                folder.mkdir()
                prepare(tasks[name], folder, args.django)
                start = time.time()
                row = runner(args, tasks[name]["prompt"], folder, env)
                seconds = round(time.time() - start, 1)
                check = subprocess.run([args.python, "-c", tasks[name]["check"]], cwd=folder, capture_output=True, text=True)
                if check.stdout.startswith('{"checks"'):
                    score = json.loads(check.stdout)
                    row |= {"checks": score["checks"], "ok": score["ok"], "failed": score["failed"]}
                if check.returncode:
                    print("  check:", name, check.stderr[-400:])
                if args.keep:
                    subprocess.run(["git", "add", "-A"], cwd=folder)
                    diff = subprocess.run(["git", "diff", "--cached", "HEAD"], cwd=folder, capture_output=True, text=True).stdout
                    Path(args.keep, f"{args.label or args.tool}-{name}-{n}.diff").write_text(diff)
            row |= {"folder": folder.parent.name, "task": name, "tool": args.label or args.tool, "model": args.model, "effort": args.effort,
                    "seconds": seconds, "passed": check.returncode == 0}
            with lock, open(RESULTS, "a") as f:
                f.write(json.dumps(row) + "\n")
                print(json.dumps(row), flush=True)

    # Different tasks are independent, so they run side by side.
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(run_task, names))


if __name__ == "__main__":
    main()
