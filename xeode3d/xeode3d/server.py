"""The viewer's server: shows a design in a browser on this computer, and brings back what the user does there.

It listens on 127.0.0.1 only. Every request needs the right address, our own page as its origin, and a random key
that is made at each start and given to the page in its link. The design's folder holds another key, for whoever wants
to open the page once more. Commands can read that one, so a page with it can't send messages to the chat.

A CLI can start it linked. They then talk in lines of JSON, and the viewer ends when the CLI does:
    from us  {"url": "http://127.0.0.1:..."}                   where the page is
             {"ask": "Make this thinner ...", "id": 3}         comment 3 is the user's next message
    to us    {"open": true}                                    show the page again if it was closed
             {"chat": "working"}                               or "waiting" for an answer in the terminal, or ""
             {"answered": 3, "reply": "...", "done": true}     that message has been dealt with"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
import webbrowser
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import parse_qs

import uvicorn
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from . import bench, faces, sketch
from .errors import DesignError, ProjectError
from .files import hold_open, own_input, read, read_json, read_text, remove, write_json
from .history import History
from .linkage import Linkage, Locked
from .marks import LONGEST, Marks
from .mesh import Mesh
from .project import JobError, Project
from .runner import Live, Worker

SITE = Path(__file__).parent / "site"
PAGE = {"/": "index.html", "/app.js": "app.js", "/app.css": "app.css", "/icon.svg": "icon.svg"}  # needs no key: it holds nothing of the user's
TICK = .2  # seconds between looks at the files
SETTLE = 1.0  # seconds without a change before we build; a command that builds right after an edit gets there first
IDLE = 600  # seconds without a page before a viewer that nothing else started closes itself
COOL = 300  # seconds before an unused warm worker is let go
PLAYS = 3  # scenes that run at once, in as many windows


class Gate:
    """Turns away everything but our own page: other websites, other names for this computer, and anyone without the key."""

    def __init__(self, app, port: int, key: str, spare: str):
        """spare: another key, for a page that may do everything but talk to the chat."""
        self.app, self.key, self.spare = app, key.encode(), spare.encode()
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.origins = {f"http://{host}" for host in self.hosts}
        live = " ".join(f"ws://{host}" for host in sorted(self.hosts))
        policy = (f"default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self' {live}; "
                  "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.extra = [(b"content-security-policy", policy.encode()), (b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer"),
                      (b"cross-origin-resource-policy", b"same-origin"), (b"cache-control", b"no-store")]

    def problem(self, scope) -> str:
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
        if headers.get("host") not in self.hosts:
            return "wrong address"
        origin, reads = headers.get("origin"), scope["type"] == "http" and scope["method"] in ("GET", "HEAD")
        if origin not in self.origins and not (origin is None and reads):
            return "wrong origin"
        if reads and scope["path"] in PAGE:
            return ""
        given = (headers.get("x-key") or parse_qs(scope["query_string"].decode("latin-1")).get("key", [""])[0]).encode()
        scope["talks"] = secrets.compare_digest(given, self.key)
        return "" if scope["talks"] or secrets.compare_digest(given, self.spare) else "wrong key"

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)

        async def sending(message):
            if message["type"] == "http.response.start":
                message = message | {"headers": [*message["headers"], *self.extra]}
            await send(message)
        if not (problem := self.problem(scope)):
            return await self.app(scope, receive, sending)
        if scope["type"] == "websocket":
            await receive()
            return await send({"type": "websocket.close", "code": 1008, "reason": problem})
        await JSONResponse({"detail": problem}, 403)(scope, receive, sending)


class Spare:
    """Keeps one warm worker ready while a design is being worked on, so that a rebuild starts at once."""

    def __init__(self, project: Project):
        self.project, self.worker, self.used, self.guard = project, None, time.monotonic(), threading.Lock()

    def warm(self) -> None:
        with self.guard:
            if self.worker is None:
                self.worker = Worker(self.project.readable, warm=True)

    def take(self) -> Worker | None:
        with self.guard:
            worker, self.worker, self.used = self.worker, None, time.monotonic()
        threading.Thread(target=self.warm, daemon=True).start()
        if worker and worker.process.poll() is not None:
            worker.close()
            return None
        return worker

    def close(self) -> None:
        with self.guard:
            worker, self.worker = self.worker, None
        if worker:
            worker.close()


Real = Annotated[float, Field(allow_inf_nan=False)]
Point = tuple[Real, Real, Real]


class Camera(BaseModel):
    position: Point
    target: Point
    up: Point
    angle: float = Field(gt=0, lt=180, allow_inf_nan=False)


class Place(BaseModel):
    part: str = Field("", max_length=60)  # a part's id, or import: and the name of an imported file
    triangle: int | None = Field(None, ge=0)
    point: Point | None = None


class Look(BaseModel):
    selected: list[Place] = Field([], max_length=50)
    camera: Camera | None = None


class NewComment(Place):
    text: str = Field(max_length=LONGEST)
    camera: Camera | None = None
    ask: bool = False


class Done(BaseModel):
    done: bool


class Values(BaseModel):
    values: dict[str, bool | float | str] = Field(max_length=200)


class Version(BaseModel):
    n: int


class Pose(BaseModel):
    joints: dict[str, Real] = Field(max_length=200)


class Faces(BaseModel):
    """Faces of a part for a test: each by its name in a test, or by a triangle that was clicked."""
    part: str = Field(max_length=60)
    picks: list[str | Annotated[int, Field(ge=0)]] = Field(max_length=100)


class Test(BaseModel):
    test: dict[str, Any]  # trials.py says what is wrong with it


class Pull(BaseModel):
    """The mouse pulls a point of a part, as it is in the model, towards a place."""
    do: Literal["pull"]
    part: str = Field(max_length=60)
    at: Point
    to: Point


class MoveJoint(BaseModel):
    do: Literal["joint"]
    joint: str = Field(max_length=60)
    value: Real | None  # None lets go of it


class Run(BaseModel):
    do: Literal["run"]
    on: bool
    speed: float = Field(gt=0, le=1, allow_inf_nan=False)


class Plain(BaseModel):
    do: Literal["let go", "reset"]


PLAY = TypeAdapter(Annotated[Pull | MoveJoint | Run | Plain, Field(discriminator="do")])  # what a page may do to a scene


class Viewer:
    def __init__(self, project: Project, *, folder: str = "", linked: bool = False, asks: bool = False):
        self.project, self.folder, self.linked, self.asks = project, folder, linked, asks
        self.chat, self.asked = {"doing": "", "reply": ""}, {}  # what the chat does, and what the design was when each question went out
        self.marks, self.bench, self.key, self.spare = Marks(project), bench.Bench(project), secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        self.pages: set[WebSocket] = set()
        self.plays = 0
        self.turn, self.telling, self.working, self.sent = asyncio.Lock(), asyncio.Lock(), False, ""
        self.seen_page = self.since = time.monotonic()
        self.stamp = self.tried = None  # how the files looked last, and when we last tried to build them
        self.measured: tuple[str, dict] = ("", {})
        self.server: uvicorn.Server | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.job: asyncio.Task | None = None  # a build we started ourselves

    # -- what the page shows ------------------------------------------------------

    def _mark(self) -> str:
        try:
            return self.project.fingerprint()
        except ProjectError:
            return ""

    def _stamp(self):
        """Changes when anything the page shows does."""
        p = self.project

        def when(path: Path):
            try:
                stat = path.stat()
                return stat.st_mtime_ns, stat.st_size
            except OSError:
                return None
        versions = History(p).versions()
        files = [p.root / name for name in ("model.py", "params.json", "design.json", "sketch.txt", "comments.json")]
        files += [p.good / "report.json", p.failed, p.root / "history" / f"{versions[-1] if versions else 0:04}" / "about.json", p.root / "tabs" / "try.json", p.root / "tabs" / "build.json"]
        return [when(f) for f in files], len(versions), self._early(), p.building(), self._imports(), self.bench.stamp()

    def _early(self) -> list[str]:
        try:
            return sorted(name for name in os.listdir(self.project.early) if name.endswith(".bin"))
        except OSError:
            return []

    def _imports(self) -> tuple[list, dict | None]:
        """The imported files, and the one that is being read."""
        return self.project.library.listed(), self.project.library.reading()

    def _sketch(self) -> dict | None:
        """The rough shapes, until a build has taken their place."""
        file = self.project.root / "sketch.txt"
        try:
            built = self.project.good / "report.json"
            if built.exists() and built.stat().st_mtime_ns >= file.stat().st_mtime_ns:
                return None
            shapes, problems = sketch.parse(read_text(file, "replace"))
            return {"shapes": shapes, "problems": problems}
        except OSError:
            return None

    def _tab(self, name: str) -> str:
        """Changes when the file of a tab does."""
        try:
            return hashlib.sha256(read(self.project.root / "tabs" / name)).hexdigest()[:12]
        except OSError:
            return ""

    def state(self) -> dict:
        p, mark, title, tabs, values, problem, settings = self.project, self._mark(), self.project.root.name, [], {}, "", {}
        try:
            settings = p.settings
            title, tabs, values = settings["title"] or title, settings["tabs"], p.values()
        except ProjectError as e:
            problem = str(e)
        failed, history, (imports, reading) = read_json(p.failed), History(p), self._imports()
        report = p.report()
        versions = []
        for n in history.versions()[-200:]:
            with suppress(OSError, ValueError, KeyError):
                about = history.about(n)
                versions.append({"n": n, "reason": about["reason"], "time": about["time"], "built": about["built"]})
        return {
            "title": title, "tabs": tabs, "scene": self._tab("try.json"), "guide": self._tab("build.json"), "asks": self.asks, "chat": self.chat, "report": report, "working": self.working or p.building(),
            "values": values, "stale": bool(report) and report["fingerprint"] != mark, "early": self._early(), "sketch": self._sketch(), "problem": problem,
            "failed": failed["info"] if failed and failed["fingerprint"] == mark else None, "versions": versions, "comments": self.marks.all(),
            "imports": imports, "reading": reading, "tests": self.bench.saved(report), "materials": bench.choices(settings)}

    async def tell(self) -> None:
        """Send the page what changed, if anything did."""
        if not self.pages:
            return
        async with self.telling:  # one at a time, so that the last thing a page hears is the newest
            text = json.dumps(await asyncio.to_thread(self.state))
            if text == self.sent:
                return
            self.sent = text
            await asyncio.gather(*(self._send(page, text) for page in list(self.pages)))

    async def _send(self, page: WebSocket, text: str) -> None:
        try:
            await asyncio.wait_for(page.send_text(text), 10)
        except Exception:  # closed, or too slow to matter
            self.pages.discard(page)

    # -- work -----------------------------------------------------------------------

    async def do(self, work, *args, builds=True):
        """Run a job off the event loop, one at a time. builds: show that it changes the design."""
        async with self.turn:
            self.working = builds
            await self.tell()
            try:
                return await asyncio.to_thread(work, *args)
            except (ProjectError, JobError) as e:
                raise HTTPException(409, str(e)) from None
            finally:
                self.working = False
                await self.tell()

    async def watch(self) -> None:
        while True:
            try:
                await self._look_around()
            except Exception as e:  # one bad moment mustn't leave the page showing old things for good
                print(f"viewer: {type(e).__name__}: {e}", file=sys.stderr)
                await asyncio.sleep(1)
            await asyncio.sleep(TICK)

    async def _look_around(self) -> None:
        """Follow the files. Build when they have changed and nobody else does."""
        now, clock = self._stamp(), time.monotonic()
        if now != self.stamp:
            self.stamp, self.since = now, clock
            await self.tell()
        elif clock - self.since > SETTLE and self.tried != now and not self.turn.locked() and not self.project.building():
            self.tried = now
            if self._needs_build():
                self.job = asyncio.create_task(self._build())  # beside this loop, which goes on showing parts as they are done
        spare = self.project.workers
        if spare.worker and clock - spare.used > COOL:
            spare.close()
        if self.pages:
            self.seen_page = clock
        elif not self.linked and clock - self.seen_page > IDLE:
            self.server.should_exit = True

    async def _build(self) -> None:
        with suppress(HTTPException):  # the page hears of it through failed.json
            await self.do(self.project.build)

    def _needs_build(self) -> bool:
        mark, report, failed = self._mark(), self.project.report(), read_json(self.project.failed)
        return bool(mark) and mark not in (report and report["fingerprint"], failed and failed["fingerprint"])

    # -- the Try it tab ------------------------------------------------------------------

    async def play(self, page: WebSocket) -> None:
        """Run the scene for one page, for as long as that looks at it."""
        self.plays += 1
        try:
            if self.plays > PLAYS:
                raise ProjectError("it runs in too many windows already")
            live = await asyncio.to_thread(self.project.play)
        except (ProjectError, JobError) as e:
            self.plays -= 1
            await page.send_text(json.dumps({"problem": str(e)}))
            return await page.close()
        telling = asyncio.create_task(self._pass_on(live, page))
        try:
            while True:
                live.tell(PLAY.validate_json(await page.receive_text()).model_dump())
        except (WebSocketDisconnect, ValidationError):
            pass
        finally:
            self.plays -= 1
            await asyncio.to_thread(live.close)
            telling.cancel()

    @staticmethod
    async def _pass_on(live: Live, page: WebSocket) -> None:
        """What the scene tells goes to the page. A page that is slow slows the scene down."""
        said: dict | bytes | None = b""
        with suppress(WebSocketDisconnect, RuntimeError):  # the page has gone
            while (told := await asyncio.to_thread(live.hear)) is not None:
                said = told
                await (page.send_bytes(said) if isinstance(said, bytes) else page.send_text(json.dumps(said)))
            if not (isinstance(said, dict) and "problem" in said):
                await page.send_text(json.dumps({"problem": f"the simulation {live.stopped[0] if live.stopped else 'broke down'}"}))
            await page.close()

    # -- places on the model -----------------------------------------------------------

    def _mesh(self, part: str) -> Mesh:
        if part.startswith("import:"):
            known = {i["name"]: i["key"] for i in self.project.library.listed()}
            if not (key := known.get(part[7:])):
                raise HTTPException(404, "that file is gone")
            return Mesh.load((self.project.library.cache / key / "mesh.bin").read_bytes())
        report = self.project.report()
        if not report or part not in {p["id"] for p in report["parts"]}:
            raise HTTPException(404, "that part is gone")
        try:
            return Mesh.load((self.project.good / "mesh" / f"{part}.bin").read_bytes())
        except OSError:
            raise HTTPException(404, "that part is being rebuilt") from None

    def place(self, given: Place) -> dict:
        """A place someone clicked, with the face in words."""
        if not given.part:
            return {}
        mesh, made = self._mesh(given.part), {"part": given.part}
        if given.triangle is not None:
            try:
                made |= faces.whole(mesh, faces.face_of(mesh, given.triangle))[1]
            except IndexError:
                raise HTTPException(409, "the part changed; click it again") from None
        return made | ({"point": [round(v, 2) + 0.0 for v in given.point]} if given.point else {})  # + 0.0 makes -0.0 plain

    # -- the chat ------------------------------------------------------------------------

    def ask(self, comment: dict) -> None:
        """Hand a comment to the program that started us, as the user's next message."""
        where = self.marks.where(comment, f"{self.folder}/" if self.folder else "")
        self.asked[comment["id"]] = self._mark()
        limit = " Change only that." if comment.get("part") and not comment["part"].startswith("import:") else ""
        print(json.dumps({"ask": f"{comment['text']}\n\n(Comment {comment['id']} in the 3D viewer, on {where}.{limit})", "id": comment["id"]}), flush=True)
        self.marks.heard([comment["id"]])

    async def hear(self, said: dict) -> None:
        """What the program that started us has to say."""
        if "chat" in said:
            self.chat = self.chat | {"doing": str(said["chat"])} | ({"reply": ""} if said["chat"] else {})
        if (id := said.get("answered")) in self.asked:
            self.chat = {"doing": "", "reply": str(said.get("reply", ""))[:2_000]}
            before, now, failed = self.asked.pop(id), self._mark(), read_json(self.project.failed)
            if said.get("done") and now not in ("", before, failed and failed["fingerprint"]):  # the design changed, so the comment was acted on
                with suppress(ProjectError):  # it may have been deleted meanwhile
                    self.marks.finish([id])
        await self.tell()

    def listen(self, url: str, lines) -> None:
        """Follow the program that started us, until it ends, however it ends."""
        with lines:
            for line in lines:
                try:
                    said = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(said, dict):
                    continue
                if said.get("open") and not self.pages:
                    webbrowser.open(url)
                if self.loop:
                    asyncio.run_coroutine_threadsafe(self.hear(said), self.loop)
        self.server.should_exit = True

    # -- the server --------------------------------------------------------------------

    def app(self) -> FastAPI:
        @asynccontextmanager
        async def life(_):
            self.loop = asyncio.get_running_loop()
            watching = asyncio.create_task(self.watch())
            yield
            watching.cancel()
        app = FastAPI(lifespan=life, docs_url=None, redoc_url=None, openapi_url=None)
        for path, name in PAGE.items():
            app.add_api_route(path, lambda name=name: FileResponse(SITE / name), methods=["GET"])

        @app.websocket("/live")
        async def live(page: WebSocket):
            await page.accept()
            try:
                async with self.telling:
                    await page.send_text(json.dumps(await asyncio.to_thread(self.state)))
                    self.pages.add(page)
                while True:
                    await page.receive_text()
            except WebSocketDisconnect:
                pass
            finally:
                self.pages.discard(page)

        @app.websocket("/play")
        async def play(page: WebSocket):
            await page.accept()
            await self.play(page)

        @app.get("/mesh/{part}")
        async def mesh(part: str, hash: str = ""):
            report = self.project.report()
            found = next((p for p in report["parts"] if p["id"] == part), None) if report else None
            if not found or found["hash"] != hash:
                raise HTTPException(404, "that version of the part is gone")
            return FileResponse(self.project.good / "mesh" / f"{part}.bin", media_type="application/octet-stream")

        @app.get("/early/{name}")
        async def early(name: str):
            if not re.fullmatch(r"\d{3}-[a-z0-9_]{1,40}-[0-9a-fA-F]{6}\.bin", name):
                raise HTTPException(404)
            return left(self.project.early / name)

        @app.get("/import/{key}")
        async def imported(key: str):
            """An imported file as it was read."""
            file = self.project.library.cache / key / "mesh.bin"
            if not re.fullmatch(r"[0-9a-f]{16}-[0-9a-f]{8}", key) or not file.exists():
                raise HTTPException(404)
            return FileResponse(file, media_type="application/octet-stream")

        @app.get("/reading/{name}")
        async def reading(name: str):
            """A piece of a file that is still being read."""
            if not re.fullmatch(r"\d{4}\.bin", name):
                raise HTTPException(404)
            return left(self.project.library.live / name)

        @app.post("/params")
        async def params(given: Values):
            await self.do(self.project.set_params, {k: int(v) if isinstance(v, float) and v.is_integer() else v for k, v in given.values.items()})

        @app.post("/pose")
        async def pose(given: Pose):
            """Where the parts are when some joints are moved: groups of parts, and a 4 x 4 matrix for each."""
            plan = (self.project.report() or {}).get("linkage")
            if not plan:
                raise HTTPException(409, "nothing here can be moved")
            links = Linkage.planned(plan)
            try:
                poses = links.poses(await asyncio.to_thread(links.settled, given.joints))
            except Locked:
                raise HTTPException(409, "the joints can't all be there, since they form a loop") from None
            except DesignError as e:
                raise HTTPException(404, e.cause) from None
            return {"groups": plan["bodies"], "at": [m.ravel().tolist() for m in poses]}

        @app.post("/faces")
        async def some_faces(given: Faces):
            """What the clicked or named faces of a part are. One that isn't there any more tells why, as {"problem"}."""
            mesh = self._mesh(given.part)

            def one(chosen: str | int) -> dict:
                try:
                    return bench.faces(mesh, given.part, *((chosen, None) if isinstance(chosen, str) else ("", chosen)))
                except IndexError:
                    return {"problem": "the part changed; click it again"}
                except ProjectError as e:
                    return {"problem": str(e)}
            return await asyncio.to_thread(lambda: [one(chosen) for chosen in given.picks])

        @app.post("/test")
        async def test(given: Test):
            return await self.do(self.bench.run, given.test, builds=False)

        @app.get("/surface/{key}")
        async def surface(key: str):
            """The part of a stress test under its load; see mesh.Surface."""
            try:
                if not re.fullmatch(r"[0-9a-f]{20}", key):
                    raise OSError
                return Response(self.bench.trials.surface(key), media_type="application/octet-stream")
            except OSError:
                raise HTTPException(404, "that result is gone; run the test again") from None

        @app.post("/tests/{name}")
        async def save_test(name: str, given: Test):
            try:
                self.bench.save(name, given.test)
            except ProjectError as e:
                raise HTTPException(409, str(e)) from None

        @app.delete("/tests/{name}")
        async def forget_test(name: str):
            try:
                self.bench.trials.remove(name)
            except ProjectError as e:
                raise HTTPException(404, str(e)) from None

        @app.post("/revert")
        async def revert(given: Version):
            await self.do(History(self.project).revert, given.n)

        @app.post("/look")
        async def look(given: Look):
            places = [self.place(s) for s in given.selected]
            self.marks.save_look({"selected": places, "camera": given.camera and given.camera.model_dump()})
            return places

        @app.post("/comments")
        async def comment(given: NewComment, request: Request):
            if given.ask and not self.asks:
                raise HTTPException(409, "no chat is connected to this viewer")
            if given.ask and not request.scope["talks"]:
                raise HTTPException(409, "this page isn't connected to the chat; use the page that the chat opened, or save the comment")
            place = self.place(given) | ({"camera": given.camera.model_dump()} if given.camera else {})
            try:
                made = self.marks.add(given.text, place)
            except ProjectError as e:
                raise HTTPException(409, str(e)) from None
            if given.ask:
                self.ask(made)
            return made

        @app.post("/comments/{id}")
        async def finish(id: int, given: Done):
            try:
                self.marks.finish([id], given.done)
            except ProjectError as e:
                raise HTTPException(404, str(e)) from None

        @app.delete("/comments/{id}")
        async def remove(id: int):
            self.marks.remove(id)

        @app.get("/build")
        async def build():
            """How the design goes together, and what that takes."""
            return await self.do(self.project.together, builds=False)

        @app.get("/plates")
        async def plates():
            """How the parts would lie on the printer."""
            return await self.do(self.project.plates, builds=False)

        @app.post("/gaps")
        async def gaps():
            """How close parts are to each other, and the thinnest wall of each."""
            if self.measured[0] != self._mark():
                report, found = await self.do(self.project.inspect, [], builds=False)
                self.measured = report["fingerprint"], found
            return self.measured[1]
        return app


def left(file: Path) -> Response:
    """A piece that is shown while work goes on. The work may have ended since the page heard of it, and then there is nothing to show."""
    try:
        return Response(read(file), media_type="application/octet-stream")
    except OSError:
        return Response(status_code=204)


def serve(project: Project, *, folder: str = "", linked: bool = False, asks: bool = False, open_page: bool = True) -> None:
    """Run until the program that started us goes away, or nobody has looked for a while."""
    project.own()
    project.fill_in()
    viewer = Viewer(project, folder=folder, linked=linked, asks=asks)
    project.workers = Spare(project)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()  # from here on a page that comes early waits, rather than being refused
        port = listener.getsockname()[1]
        url = f"http://127.0.0.1:{port}/#{viewer.key}"
        app = Gate(viewer.app(), port, viewer.key, viewer.spare)
        viewer.server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False, server_header=False, ws_max_size=100_000, ws_per_message_deflate=False,
                                                      timeout_graceful_shutdown=1))
        if linked:
            threading.Thread(target=viewer.listen, args=(url, own_input()), daemon=True).start()
        for old, runs in project.viewers().items():
            if not runs:  # it was stopped before it could clean up
                remove(old.with_suffix(".lock"))
                remove(old)
        note = project.cache / "viewers" / f"{os.getpid()}.json"
        note.parent.mkdir(mode=0o700, parents=True, exist_ok=True)  # on Windows, this and not the mode of a file keeps other users out
        with hold_open(note.with_suffix(".lock")):
            write_json(note, {"url": url.replace(viewer.key, viewer.spare), "pid": os.getpid()}, private=True)
            print(json.dumps({"url": url}), flush=True)
            threading.Thread(target=project.workers.warm, daemon=True).start()
            if open_page:
                threading.Timer(.3, webbrowser.open, [url]).start()
            try:
                viewer.server.run(sockets=[listener])
            finally:
                project.workers.close()
                viewer.marks.save_look(viewer.marks.look() | {"selected": []})
                remove(note)
        with suppress(OSError):
            remove(note.with_suffix(".lock"))
