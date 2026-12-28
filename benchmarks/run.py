"""Give the same coding jobs to xeode and to OpenAI's Codex, check what they wrote and count the tokens.

    python3 benchmarks/run.py                      every job, three times with each tool
    python3 benchmarks/run.py --jobs sql --runs 1  a small part of it
    python3 benchmarks/run.py --report FILE...     the table of finished runs
    python3 benchmarks/run.py --checkpoints JOB KEPT_FOLDER   replay a kept xeode run offline

Both tools have to be signed in. The runs use your ChatGPT plan, so it asks before it starts. README.md has the details.
"""
import argparse
import json
import os
import platform
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import venv
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "xeode-benchmarks"
PACKAGES = ("pytest==9.0.2", "pytest-cov==7.0.0", "pyyaml==6.0.3")
CODEX_APP = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"
JOBS = {  # what is there before the job: nothing, or a repository at a fixed commit
    "chess": {},
    "sql": {},
    "regex": {},
    "tinydb": {"url": "https://github.com/msiemens/tinydb", "commit": "1e39ad3a2d9eca57efd9019fd089b5a04676da95", "source": "", "package": "tinydb 4.9.0"},
    "click": {"url": "https://github.com/pallets/click", "commit": "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1", "source": "src", "package": "click 8.5.1"},
}
# Credits for a million tokens: new input, cached input, output. https://help.openai.com/en/articles/20001106-codex-rate-card
RATES = {"gpt-6.3-astra": (200, 10, 1000), "gpt-6.2-sol": (50, 2.5, 250), "gpt-6.1-terra": (25, 1.25, 125)}
COPIED = 4.5  # A model writes 2 to 3.5 characters of code with a token. Far more in the project means that it copied some.
ENV = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")} | {"PYTHONDONTWRITEBYTECODE": "1"}


def shell(*args, **kwargs):
    return subprocess.run([*map(str, args)], check=True, capture_output=True, text=True, **kwargs).stdout


# What has to be there ------------------------------------------------------------------------------------------------

def packages() -> Path:
    """An environment with pytest that all runs share."""
    folder = CACHE / f"python-{platform.python_version()}"
    if not (folder / "ready").exists():
        print("Installing pytest for the checks...")
        venv.create(folder, clear=True, with_pip=True)
        shell(folder / "bin/python", "-m", "pip", "install", "-q", "--disable-pip-version-check", *PACKAGES)
        (folder / "ready").touch()
    return next(folder.glob("lib/python*/site-packages"))


def repository(job: str) -> Path:
    folder, about = CACHE / job, JOBS[job]
    if not (folder / "ready").exists():
        print(f"Getting {about['url']}...")
        shutil.rmtree(folder, ignore_errors=True)
        project = folder / "project"
        project.mkdir(parents=True)
        for args in (["init", "-q"], ["fetch", "-q", "--depth", "1", about["url"], about["commit"]], ["checkout", "-q", "-B", "main", "FETCH_HEAD"]):
            shell("git", *args, cwd=project)
        (folder / "ready").touch()
    return folder / "project"


def prepare(job: str, folder: Path) -> tuple[Path, Path]:
    """A project as the job finds it, with a Python of its own that has pytest. Gives the project and the Python."""
    project, python = folder / "project", folder / "python"
    venv.create(python, symlinks=True, with_pip=False)
    site, paths = next(python.glob("lib/python*/site-packages")), [str(packages())]
    if about := JOBS[job]:
        shutil.copytree(repository(job), project)
        name, version = about["package"].split()
        (site / f"{name}-{version}.dist-info").mkdir()  # as if it was installed from the project's folder
        (site / f"{name}-{version}.dist-info/METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
        paths.append(str(project / about["source"]))
    else:
        project.mkdir()
        shell("git", "init", "-q", "-b", "main", cwd=project)
        shell("git", "-c", "user.name=benchmark", "-c", "user.email=benchmark@localhost", "commit", "-q", "--allow-empty", "-m", "Start", cwd=project)
    (site / "benchmark.pth").write_text("\n".join(paths) + "\n")
    return project, python / "bin/python"


def check(job: str, project: Path, python: Path) -> dict:
    """Run the hidden checks on a project."""
    out = subprocess.run([str(python), str(HERE / "jobs" / job / "check.py")], cwd=project, capture_output=True, text=True, env=ENV | {"PYTHONPATH": str(HERE)})
    try:
        result = json.loads(out.stdout.splitlines()[-1])
    except (IndexError, ValueError):
        result = {"checks": 1, "ok": 0, "failed": ["the checks can't start: " + out.stderr[-500:]]}
    result["failed"] = [text.replace(f"{project.parent}/", "") for text in result["failed"]]  # where it lay says nothing
    return result


def checkpoints(job: str, folder: Path):
    """Evaluate complete tool edits in fresh projects, never in the live agent or its final checkout."""
    import hashlib
    import itertools
    if job not in JOBS or not (CACHE / f"python-{platform.python_version()}" / "ready").is_file() or (
            JOBS[job] and not (CACHE / job / "ready").is_file()):
        raise ValueError("unknown job or missing offline benchmark cache")
    log, = (folder / "home").glob("**/sessions/*/journal.jsonl")
    entries = [json.loads(line) for line in log.read_text().splitlines()]
    if any(not e.get("batch") or "path" not in e for e in entries):
        raise ValueError("need a batched journal without undo/redo")
    states = {}
    for number, (_, group) in enumerate(itertools.groupby(entries, lambda e: e["batch"]), 1):
        for entry in group:
            states[entry["path"]] = entry["after"]
        with tempfile.TemporaryDirectory() as tmp:
            project, python = prepare(job, Path(tmp).resolve())
            for name, state in sorted(states.items(), key=lambda pair: bool(pair[1]["blob"])):
                path = project / name
                if not name or Path(name).is_absolute() or any(p in ("..", ".git") for p in Path(name).parts) or path.resolve() != path:
                    raise ValueError("unsafe checkpoint path")
                blob = state["blob"]
                if not blob:
                    path.unlink(missing_ok=True)
                    continue
                if state["mode"] & ~0o777 or len(blob) != 64 or any(c not in "0123456789abcdef" for c in blob):
                    raise ValueError("unsupported checkpoint state")
                data = (log.parent / "blobs" / blob).read_bytes()
                if hashlib.sha256(data).hexdigest() != blob:
                    raise ValueError("corrupt checkpoint")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                path.chmod(state["mode"])
            yield {"checkpoint": number, **check(job, project, python)}

def added(project: Path) -> dict:
    """How much text a run added to its project."""
    try:
        shell("git", "add", "-A", "-N", cwd=project)
        start = shell("git", "rev-list", "--max-parents=0", "HEAD", cwd=project).split()[-1]
        diff = shell("git", "diff", start, "--", ".", ":(exclude,glob)**/__pycache__/**", ":(exclude,glob)**/.pytest_cache/**", cwd=project, errors="replace")
    except (OSError, subprocess.CalledProcessError):
        return {"lines": 0, "characters": 0}
    lines = [line[1:] for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++")]
    return {"lines": len(lines), "characters": sum(map(len, lines))}


# The two tools -------------------------------------------------------------------------------------------------------

STOPPED, RUNNING = threading.Event(), set()


def agent(args, command: list[str], **kwargs) -> subprocess.CompletedProcess:
    """Run one of the tools, in a way that Ctrl-C ends it too."""
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kwargs) as process:
        RUNNING.add(process)
        try:
            out, err = process.communicate(timeout=args.minutes * 60)
        except subprocess.TimeoutExpired:
            process.kill()
            raise
        finally:
            RUNNING.discard(process)
    return subprocess.CompletedProcess(command, process.returncode, out, err)


def stop() -> None:
    """End the tools, or they would go on using the plan."""
    for what in (None, signal.SIGINT, signal.SIGKILL):  # in a terminal, Ctrl-C has reached them already
        for process in [*RUNNING] if what else ():
            process.send_signal(what)
        end = time.monotonic() + 3
        while RUNNING and time.monotonic() < end:
            time.sleep(0.1)


def codex(args, prompt: str, project: Path, env: dict) -> dict:
    out = agent(args, [args.codex, "exec", "--json", "--ephemeral", "--ignore-user-config", "-s", "workspace-write", "-m", args.model,
                       "-c", f'model_reasoning_effort="{args.effort}"', "-C", str(project), prompt], env=env)
    used, errors = dict.fromkeys(("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens"), 0), []
    for line in out.stdout.splitlines():
        event = json.loads(line) if line.startswith("{") else {}
        for key in used:
            used[key] += (event.get("usage") or {}).get(key) or 0
        if event.get("type") in ("error", "turn.failed"):
            errors.append(json.dumps(event)[:500])
    (project.parent / "log.jsonl").write_text(out.stdout + out.stderr)
    return {**dict(zip(("input", "cached", "output", "reasoning"), used.values())), "error": "; ".join(errors[-1:]) if out.returncode else ""}


def xeode(args, prompt: str, project: Path, env: dict) -> dict:
    """It gets a home of its own, with xeode's default settings and nothing of yours but the sign-in."""
    home, mine = project.parent / "home", Path(os.environ.get("XEODE_HOME") or Path.home() / ".xeode")
    home.mkdir()
    if (mine / "state.json").exists():
        shutil.copy(mine / "state.json", home)
    (mine / "refresh.lock").touch()
    (home / "refresh.lock").symlink_to(mine / "refresh.lock")  # only one program at a time may renew the sign-in
    out = agent(args, [args.xeode, "--auto", "--model", args.model, "--effort", args.effort, "-p", prompt], cwd=project, env=env | {"XEODE_HOME": str(home)})
    (project.parent / "log.txt").write_text(out.stdout + out.stderr)
    log = home / "usage.jsonl"
    entries = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return {key: sum(e[key] for e in entries) for key in ("input", "cached", "output", "reasoning")} | {"error": out.stderr[-500:] if out.returncode else ""}


TOOLS = {"codex": codex, "xeode": xeode}


def one(args, job: str, tool: str, number: int, versions: dict) -> dict:
    folder = Path(tempfile.mkdtemp(prefix=f"{job}-{tool}-{number}-", dir=args.folder)).resolve()
    project, python = prepare(job, folder)
    prompt = (HERE / "jobs" / job / "prompt.md").read_text().strip() + f"\n\nFor Python use {python}, which has pytest."
    env = ENV | {"PATH": f"{python.parent}:{ENV['PATH']}", "VIRTUAL_ENV": str(python.parent.parent)}
    began = time.time()
    try:
        used = TOOLS[tool](args, prompt, project, env)
    except subprocess.TimeoutExpired:
        used = dict.fromkeys(("input", "cached", "output", "reasoning"), 0) | {"error": f"not finished after {args.minutes} minutes"}
    seconds = round(time.time() - began)
    if STOPPED.is_set():
        return {}  # what was cut short says nothing
    row = {"date": time.strftime("%Y-%m-%d %H:%M", time.localtime(began)), "job": job, "tool": tool, "version": versions[tool], "model": args.model,
           "effort": args.effort, "run": number, **used, "seconds": seconds, **added(project), **check(job, project, python),
           "system": f"{platform.system()} {platform.release()} {platform.machine()}, Python {platform.python_version()}"}
    if args.keep:
        print(f"  {job} by {tool}: {folder}")
    else:
        shutil.rmtree(folder, ignore_errors=True)
    return row


# The result ----------------------------------------------------------------------------------------------------------

def credits(row: dict, rates=None) -> float | None:
    new, cached, output = rates or RATES.get(row["model"]) or (None,) * 3
    return None if new is None else ((row["input"] - row["cached"]) * new + row["cached"] * cached + row["output"] * output) / 1e6


def short(cost: float) -> str:
    return f"{cost:.0f}" if cost >= 10 else f"{cost:.1f}"


def report(rows: list[dict], rates=None) -> str:
    """The table of all runs, with the mean of each job and tool, and every run's credits."""
    lines, sums, saved = [], {}, []
    began = [r for r in rows if r["output"]]
    for model, effort in sorted({(r["model"], r["effort"]) for r in began}):
        lines += [f"{model}, {effort} thinking", "", "| Job | Tool | Input | of it cached | Output | Total | Credits (each run) | Minutes | Checks passed (each run) |",
                  "|---|---|---:|---:|---:|---:|---:|---:|---|"]
        for job in [j for j in JOBS if any(r["job"] == j for r in began)]:
            means = {}
            for tool in TOOLS:
                runs = [r for r in began if (r["job"], r["tool"], r["model"], r["effort"]) == (job, tool, model, effort)]
                if not runs:
                    continue
                cost = [credits(r, rates) for r in runs]
                mean = {k: statistics.mean(r[k] for r in runs) for k in ("input", "cached", "output", "seconds")}
                mean["total"], mean["credits"] = mean["input"] + mean["output"], None if None in cost else statistics.mean(cost)
                means[tool] = mean
                each = "?" if None in cost else f"{short(mean['credits'])} ({', '.join(map(short, cost))})"
                lines.append(f"| {job} | {tool} | {mean['input']:,.0f} | {mean['cached']:,.0f} | {mean['output']:,.0f} | {mean['total']:,.0f} | {each} | "
                             f"{mean['seconds'] / 60:.1f} | {', '.join(f'''{r['ok']}/{r['checks']}''' for r in runs)} |")
            if len(means) == 2:
                for tool, mean in means.items():
                    sums[tool] = {k: sums.get(tool, {}).get(k, 0) + (v or 0) for k, v in mean.items()}
                saved.append((job, means))
        if saved:
            for tool, mean in sums.items():
                runs = [r for r in began if r["tool"] == tool and (r["model"], r["effort"]) == (model, effort) and r["job"] in dict(saved)]
                lines.append(f"| **all** | {tool} | {mean['input']:,.0f} | {mean['cached']:,.0f} | {mean['output']:,.0f} | {mean['total']:,.0f} | {short(mean['credits'])} | "
                             f"{mean['seconds'] / 60:.1f} | {sum(r['ok'] for r in runs):,}/{sum(r['checks'] for r in runs):,}, {sum(r['ok'] == r['checks'] for r in runs)} of {len(runs)} runs all |")
            less = lambda means, key: f"{100 * (means['xeode'][key] / means['codex'][key] - 1):+.0f}%" if means["codex"][key] else "?"  # noqa: E731
            lines += ["", "xeode compared with Codex: " + ", ".join(f"{less(sums, key)} {name}" for key, name in (("credits", "credits"), ("total", "tokens in total"), ("input", "input"), ("output", "output"))) + ".",
                      "Credits by job: " + ", ".join(f"{job} {less(means, 'credits')}" for job, means in saved) + "."]
        sums, saved = {}, []
        lines.append("")
    if copied := [r for r in began if r.get("characters", 0) > COPIED * r["output"]]:
        lines += ["Runs with more text in the project than the model wrote, so look whether they copied code:",
                  *(f"- {r['job']} by {r['tool']}, run {r['run']}: {r['lines']:,} lines, {r['characters'] / r['output']:.1f} characters for each token" for r in copied), ""]
    if stopped := [r for r in rows if r["error"]]:
        lines += ["Runs that ended with an error:", *(f"- {r['job']} by {r['tool']}, run {r['run']}: {' '.join(r['error'].split())[:200]}" for r in stopped)]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--jobs", default=",".join(JOBS), help="some of: %(default)s")
    parser.add_argument("--tools", default="codex,xeode")
    parser.add_argument("--runs", type=int, default=3, help="how often each tool does each job (default: 3)")
    parser.add_argument("--model", default="gpt-6.3-astra")
    parser.add_argument("--effort", default="medium", help="how much the model thinks (default: medium)")
    parser.add_argument("--parallel", type=int, default=2, help="how many runs at the same time (default: 2)")
    parser.add_argument("--minutes", type=int, default=60, help="the longest a run may take (default: 60)")
    parser.add_argument("--rates", help="credits for a million tokens of new input, cached input and output, such as 200,10,1000")
    parser.add_argument("--codex", default=shutil.which("codex") or CODEX_APP, help="the Codex program")
    parser.add_argument("--xeode", default=shutil.which("xeode") or "xeode", help="the xeode program")
    parser.add_argument("--folder", default=tempfile.gettempdir(), help="where the projects are made")
    parser.add_argument("--keep", action="store_true", help="keep the projects, to look at them")
    parser.add_argument("--yes", action="store_true", help="don't ask before starting")
    parser.add_argument("--report", nargs="+", metavar="FILE", help="only show the table of these results")
    parser.add_argument("--check", nargs=2, metavar=("JOB", "FOLDER"), help="only run a job's checks on a project")
    parser.add_argument("--checkpoints", nargs=2, metavar=("JOB", "KEPT_FOLDER"), help="offline checks after each recorded xeode edit")
    args = parser.parse_args()
    rates = tuple(map(float, args.rates.split(","))) if args.rates else None
    if args.report:
        return print(report([json.loads(line) for file in args.report for line in Path(file).read_text().splitlines()], rates))
    if sys.version_info < (3, 12):
        sys.exit("This needs Python 3.12 or newer.")
    if args.checkpoints:
        for result in checkpoints(args.checkpoints[0], Path(args.checkpoints[1])):
            print(json.dumps(result))
        return
    if args.check:
        with tempfile.TemporaryDirectory() as folder:
            project, python = prepare(args.check[0], Path(folder).resolve())
            shutil.rmtree(project)
            shutil.copytree(args.check[1], project, symlinks=True)
            result = check(args.check[0], project, python)
        print(f"{result['ok']} of {result['checks']} checks passed", *(" ".join(name.split())[:300] for name in result["failed"]), sep="\n- ")
        sys.exit(bool(result["failed"]))
    jobs, tools = args.jobs.split(","), args.tools.split(",")
    if wrong := [name for name in jobs if name not in JOBS] + [name for name in tools if name not in TOOLS]:
        sys.exit(f"There is no {wrong[0]}. Jobs: {', '.join(JOBS)}. Tools: {', '.join(TOOLS)}.")
    versions = {}
    for tool in tools:
        try:
            versions[tool] = shell(getattr(args, tool), "--version").strip()
        except (OSError, subprocess.CalledProcessError) as e:
            sys.exit(f"{tool} doesn't start ({e}). Install it and sign in, or give its path with --{tool}.")
    print(f"{len(jobs) * args.runs * len(tools)} runs with {args.model}, {args.effort} thinking: {', '.join(jobs)}, {'once' if args.runs == 1 else f'{args.runs} times'} each with {' and '.join(versions.values())}.\n"
          "With gpt-6.3-astra and medium thinking, one of our runs used 7 to 39 credits and took 2 to 9 minutes.")
    if not args.yes and input("They count against your ChatGPT plan. Start? [y/N] ").strip().lower() not in ("y", "yes"):
        return
    packages()
    for job in jobs:
        JOBS[job] and repository(job)
    Path(args.folder).mkdir(parents=True, exist_ok=True)
    file, lock, rows = HERE / "results" / f"{time.strftime('%Y-%m-%d-%H%M')}-{args.model}-{args.effort}.jsonl", threading.Lock(), []
    file.parent.mkdir(exist_ok=True)

    def work(plan):
        if STOPPED.is_set() or not (row := one(args, *plan, versions)):
            return
        with lock:
            rows.append(row)
            with file.open("a") as f:
                f.write(json.dumps(row) + "\n")
            cost = credits(row, rates)
            print(f"{row['job']}, {row['tool']}, run {row['run']}: {row['ok']}/{row['checks']} checks, {row['input'] + row['output']:,} tokens"
                  f"{f', {short(cost)} credits' if cost else ''}, {row['seconds'] / 60:.1f} minutes{', ERROR ' + row['error'][:300] if row['error'] else ''}", flush=True)
    # The tools take turns, and each is the first one as often as the other, so that neither has the quieter hours.
    plans = [(job, tool, number) for number in range(1, args.runs + 1) for n, job in enumerate(jobs) for tool in (tools if (n + number) % 2 else tools[::-1])]
    with ThreadPoolExecutor(args.parallel) as pool:
        try:
            for future in [pool.submit(work, plan) for plan in plans]:
                future.result()
        except KeyboardInterrupt:
            print(f"\nStopping. {len(rows)} of {len(plans)} runs were finished.", flush=True)
            STOPPED.set()
            pool.shutdown(wait=False, cancel_futures=True)
            stop()
    if rows:
        print(f"\n{report(sorted(rows, key=lambda r: r['run']), rates)}\n\nEvery finished run is in {file}")


if __name__ == "__main__":
    main()
