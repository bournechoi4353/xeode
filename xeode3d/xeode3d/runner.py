"""Runs a job in a separate, limited process. If it fails, nothing in the project has changed."""
from __future__ import annotations

import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager, suppress
from pathlib import Path

import psutil

from . import sandbox
from .files import clear, drop_links
from .start import PYTHON

TIMEOUT = 120  # seconds
MEMORY = 4_000_000_000  # bytes; macOS doesn't enforce limits on a process, so it is watched from here
MAX_PRINT = 1_000  # characters of the model's own print output to show
ADVICE = ("make the model simpler, or use fewer copies", "simplify the last change; very thin or touching faces often cause this")  # after hitting a limit, and after a crash
ADVICE_READING = ("export only the parts you need from the program it came from", "save it again from the program it came from")


class JobError(Exception):
    """A job failed. `info` has cause, and perhaps fix, line, owner and code."""

    def __init__(self, info: dict):
        super().__init__(info.get("cause", "failed"))
        self.info = info


def _environment(scratch: Path) -> dict[str, str]:
    """Nothing from the user's own environment, which can hold keys."""
    keep = {k: os.environ[k] for k in ("LANG", "LC_ALL", "SYSTEMROOT", "PROCESSOR_ARCHITECTURE") if k in os.environ}
    path, own = "/usr/bin:/bin", ["HOME", "TMPDIR", "XDG_CACHE_HOME"]
    if os.name == "nt":
        path, own = rf"{os.environ['SYSTEMROOT']}\System32", [*own, "TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA"]
    return keep | {"PATH": path, "PYTHONDONTWRITEBYTECODE": "1"} | dict.fromkeys(own, str(scratch))


class Worker:
    """A limited process that takes one job. A warm one has loaded the geometry library already, which takes over a second.

    What it prints goes to a file. Its stdout is for what a job has to tell while it runs; see Live."""

    def __init__(self, readable=(), warm: bool = False):
        self.readable = [str(p) for p in readable]
        self.scratch = Path(tempfile.mkdtemp(prefix="xeode3d-")).resolve()
        self.out, self.prints, self.peak = self.scratch / "out", self.scratch / "prints.txt", 0  # peak: the most memory it had, in bytes
        try:
            self.out.mkdir()
            # A library scans every font on the system unless it finds its list. We draw no text with it.
            (self.scratch / "ezdxf").mkdir()
            (self.scratch / "ezdxf" / "font_manager_cache.json").write_text('{"version": 2, "font-faces": []}', encoding="utf-8")
            command = [*PYTHON, "-m", "xeode3d.worker", *(["--warm"] if warm else [])]
            with open(self.prints, "wb") as prints:
                self.process, self.isolation = sandbox.start(command, self.scratch, self.readable, _environment(self.scratch), prints)
        except BaseException:
            clear(self.scratch)
            raise

    def job(self, job: dict) -> bytes:
        """A job as one line, with the places this worker may use."""
        return json.dumps(job | {"out": str(self.out), "scratch": str(self.scratch), "readable": self.readable}).encode() + b"\n"

    @property
    def not_begun(self) -> bool:
        return self.process.returncode == sandbox.NOT_BEGUN

    def close(self) -> None:
        if self.process.poll() is None:
            end(self.process)
        self.process.wait()
        for pipe in (self.process.stdin, self.process.stdout):
            with suppress(OSError):
                pipe.close()
        if not isinstance(self.process, subprocess.Popen):  # Windows keeps its sandbox until this
            self.process.close()
        clear(self.scratch)


def _work(worker: Worker, job: dict, timeout: float, memory: int, progress) -> list[str]:
    """Let it do the job. Returns why it was stopped, if it was."""
    stopped: list[str] = []
    threading.Thread(target=_watch, args=(worker, timeout, memory, stopped, progress), daemon=True).start()
    talk = threading.Thread(target=worker.process.communicate, args=(worker.job(job),), daemon=True)
    talk.start()
    while talk.is_alive():  # in short steps, since Windows doesn't stop a longer wait for Ctrl-C
        talk.join(.1)
    return stopped


@contextmanager
def run(job: dict, *, readable=(), timeout: float = TIMEOUT, memory: int = MEMORY, progress=None, worker: Worker | None = None):
    """Yields (result, folder with the files it made). The folder is deleted afterwards.

    progress: called with that folder about ten times a second while the job runs."""
    worker = worker or Worker(readable)
    try:
        stopped = _work(worker, job, timeout, memory, progress)
        for _ in range(2):
            if worker.not_begun:
                worker.close()
                worker = Worker(readable)
                stopped = _work(worker, job, timeout, memory, progress)
        drop_links(worker.out)  # what a design's code leaves must not lead whoever takes it over to another file
        try:
            result = json.loads((worker.out / "result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            reading = job["do"] == "convert"  # then what was printed could repeat what the file says
            printed = "" if reading else worker.prints.read_text(encoding="utf-8", errors="replace").strip()
            result = {"error": {"cause": stopped[0] if stopped else "the geometry kernel crashed", "fix": (ADVICE_READING if reading else ADVICE)[not stopped], "detail": printed[-MAX_PRINT:]}}
            if not stopped and worker.process.returncode == 1 and "Traceback (most recent call last)" in printed:
                result["error"] |= {"cause": f"xeode3d has a fault of its own here: {printed.rsplit(chr(10), 1)[-1]}", "fix": "the design may be right; do the same in another way, and tell the user about this fault"}
        if "error" in result:
            raise JobError(result["error"])
        result |= {"isolation": worker.isolation, "peak": worker.peak}
        yield result, worker.out
    finally:
        worker.close()


class Live:
    """A job that goes on for as long as somebody wants it. It sends messages, and takes lines of JSON meanwhile."""

    def __init__(self, job: dict, *, readable=(), memory: int = MEMORY, worker: Worker | None = None):
        self.worker, self.stopped = worker or Worker(readable), []
        threading.Thread(target=_watch, args=(self.worker, math.inf, memory, self.stopped, None, 1), daemon=True).start()
        self._write(self.worker.job(job))

    def _write(self, line: bytes) -> None:
        with suppress(OSError, ValueError):  # it has ended, and hear() tells that
            self.worker.process.stdin.write(line)
            self.worker.process.stdin.flush()

    def tell(self, said: dict) -> None:
        self._write(json.dumps(said).encode() + b"\n")

    def hear(self) -> dict | bytes | None:
        """The next message, as soon as there is one. Nothing when the job has ended."""
        pipe = self.worker.process.stdout
        head = pipe.read(5)
        kind, size = struct.unpack("<cI", head) if len(head) == 5 else (b"", 0)
        data = pipe.read(size)
        if not kind or len(data) < size:
            return None
        return json.loads(data) if kind == b"j" else data

    def close(self) -> None:
        self.worker.close()


def footprint(process: psutil.Process) -> int:
    """The most memory a process has had, or what it has now if the system doesn't say. macOS counts what it has compressed too."""
    if sys.platform == "darwin":
        import ctypes
        usage = (ctypes.c_uint64 * 64)()  # rusage_info_v4 in <sys/resource.h>: a 16-byte id, then counters
        if ctypes.CDLL(None).proc_pid_rusage(process.pid, 4, ctypes.byref(usage)) == 0:
            return usage[2 + 28]  # ri_lifetime_max_phys_footprint
    memory = process.memory_info()
    return memory.peak_pagefile if os.name == "nt" else memory.rss


def end(process: subprocess.Popen) -> None:
    """Stop a worker and whatever it has started."""
    with suppress(psutil.Error):
        for child in psutil.Process(process.pid).children(recursive=True):
            with suppress(psutil.Error):
                child.kill()
    process.kill()


def _watch(worker: Worker, timeout: float, memory: int, stopped: list, progress, every: float = .1) -> None:
    process, deadline = worker.process, time.monotonic() + timeout
    try:
        watched = psutil.Process(process.pid)
        while process.poll() is None:
            used = footprint(watched)
            for child in watched.children(recursive=True):
                with suppress(psutil.Error):  # it may have ended just now
                    used += footprint(child)
            worker.peak = max(worker.peak, used)
            if time.monotonic() > deadline:
                stopped.append(f"stopped after {timeout:g} seconds")
            elif worker.peak > memory:
                stopped.append(f"stopped at its memory limit of {memory / 1e9:g} GB")
            if stopped:
                end(process)
                return
            if progress:
                with suppress(OSError):  # the limits above must go on working
                    progress(worker.out)
            time.sleep(every)
    except psutil.Error:
        return
