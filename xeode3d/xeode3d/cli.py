"""The xeode3d command. Its output is read by a model, so every line has to earn its place."""
from __future__ import annotations

import argparse
import re
import shlex
import shutil
import sys
from pathlib import Path

from . import __version__
from .errors import ProjectError
from .marks import Marks
from .names import plain
from .testing import motion_rows, number, size

FORMATS = {"step": "for CAD programs", "stl": "for any slicer", "3mf": "plates for a slicer such as Bambu Studio", "dxf": "outlines for a laser or router", "svg": "the same as a drawing",
           "pdf": "the same on paper at full size, to cut and drill along", "bom": "what to buy and to make", "guide": "how to put it together, with a picture for each step"}


def outline(report: dict, ids=None) -> list[str]:
    rows = []
    for p in report["parts"]:
        if ids is not None and p["id"] not in ids:
            continue
        what = (f"buy {p['qty']}: {p['buy']}" if p["qty"] else "turns, and comes with it") if p["buy"] else f"{size(p['size'])} mm, {number(p['mass'])} g {p['material']}"
        rows.append(f"{p['id']}: {what}")
    return rows


def whole(report: dict) -> str:
    """How large and how heavy all of it is together, for a design of several parts."""
    parts = report["parts"]
    if len(parts) < 2:
        return ""
    far = [max(p["high"][i] for p in parts) - min(p["low"][i] for p in parts) for i in range(3)]
    grams = sum(p["mass"] for p in parts)
    return f", {size(far)} mm and {f'{number(grams / 1000, 2)} kg' if grams >= 1000 else f'{number(grams)} g'} in all"


def faults(report: dict) -> list[str]:
    rows = [f"OVERLAP {o['a']} and {o['b']}: {number(o['volume'], 2)} mm3 at ({', '.join(number(v) for v in o['at'])}), {size(o['size'])} mm" for o in report["overlaps"]]
    for p in report["parts"]:
        if not p["valid"] and p["kind"] != "import":  # import says so itself, and nobody here can mend it
            rows.append(f"FAULT {p['id']} (line {p['line']}): its surface is broken")
        if p["pieces"] > p["expected"] and not p["buy"]:
            rows.append(f"FAULT {p['id']} (line {p['line']}): it is {p['pieces']} separate pieces; make them touch, or name them as parts")
    return rows


def summary(project, report: dict) -> str:
    from .trials import PATIENCE, Trials, rows as tested
    report = project.news(report)
    changed = report["changed"]
    same = len(report["parts"]) - len(changed)
    head = f"built {len(report['parts'])} part{'s' * (len(report['parts']) != 1)}{whole(report)}"
    head += f", version {report['saved']}" if report.get("saved") else ""
    head += f", {same} unchanged" if same else ""
    head += f", removed {', '.join(report['gone'])}" if report["gone"] else ""
    rows = [head, *([f"params now: {', '.join(report['moved'])}"] if report["moved"] else []), *outline(report, changed), *faults(report),
            *motion_rows(report), *report["review"], *tested(Trials(project).all(report, PATIENCE)), *report["notes"]]
    if report["printed"].strip():
        rows.append("printed: " + report["printed"].strip())
    if new := Marks(project).unheard():
        rows.append(f"{new} new comment{'s' * (new > 1)} from the user: run xeode3d comments")
    if report["isolation"] == "none":
        rows.append("note: this system has no sandbox xeode3d supports, so model.py ran with fewer limits")
    return "\n".join(rows + picture_line(report))


def picture_line(report: dict) -> list[str]:
    """xeode looks for this line and attaches the picture to the command's output."""
    shot = report.get("picture")
    return [] if not shot else [f"picture: {shot['path']}"] if shot["new"] else ["the picture looks the same as the last one"]


def failure(info: dict) -> str:
    where = f"model.py line {info['line']}" if info.get("line") else ""
    where += f", {info['owner']}" if info.get("owner") else ""
    rows = [f"FAILED {where}: {info['cause']}" if where else f"FAILED: {info['cause']}"]
    if info.get("code"):
        rows.append(f"  {info['code']}")
    if info.get("fix"):
        rows.append(f"try: {info['fix']}")
    if info.get("printed", "").strip():
        rows.append("printed: " + info["printed"].strip())
    if info.get("detail", "").strip():
        rows.append(info["detail"].strip()[-5000:])
    return "\n".join(rows)


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="xeode3d", description="3D design from text files. Edit model.py, then run build.",
                                  epilog="Guides: xeode3d --help TOPIC, with " + ", ".join(topics()))
    top.add_argument("-C", dest="folder", default="", metavar="DIR", help="the design's folder; default: here")
    top.add_argument("--version", action="version", version=__version__)
    commands = top.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def add(name, about):
        return commands.add_parser(name, help=about, description=about)
    new = add("new", "start a design")
    new.add_argument("name", help="folder to make, or . for this one")
    build = add("build", "build model.py, report faults, save a version")
    build.add_argument("-m", dest="reason", default="", metavar="WHY", help="one line for the history")
    looks(build, "--picture", "also draw it")
    look = add("look", "draw the last build again")
    looks(look, "path", "where to save it")
    inspect = add("inspect", "gaps and thin walls; name parts for their exact places and volumes")
    inspect.add_argument("parts", nargs="*", metavar="PART")
    parts = add("parts", "real motors, bearings, wheels, belts and more at their data-sheet sizes; say what to look for")
    parts.add_argument("words", nargs="*", metavar="WORD", help="such as: neo, or: bearing bore 12, or: wheel")
    bring = add("import", "use a STEP, STL, OBJ, 3MF, DXF or SVG file; without FILE, list them")
    bring.add_argument("file", nargs="?", default="", metavar="FILE", help="a file, or the name of one that was imported")
    bring.add_argument("piece", nargs="?", default="", metavar="PIECE", help="tell about one piece of it")
    bring.add_argument("--as", dest="name", default="", metavar="NAME", help="what model.py calls it; default: the file's own name")
    bring.add_argument("--replace", action="store_true", help="use this file in place of the one with that name")
    bring.add_argument("--all", action="store_true", help="list every piece")
    looks(bring, "--picture", "also draw it")
    test = add("test", "load a part or move a joint; see --help tests. Without WHAT: all saved tests")
    test.add_argument("what", nargs="?", default="", metavar="WHAT", help="a part, a joint, a pair of gears, a bearing, or a saved test")
    test.add_argument("--fix", action="append", default=[], metavar="FACE", help="what holds the part: top, holes, hole:5, a point x,y,z on the face, selected, comment:3")
    test.add_argument("--push", action="append", default=[], metavar="FACE=N", help="newtons into a flat face, or a force with its direction: top=0,0,-50")
    test.add_argument("--material", metavar="NAME", help="default: the part's own")
    test.add_argument("--up", metavar="AXIS", choices=("x", "y", "z"), help="which way is up when it is printed; without it, the way export 3mf lays it on the plate")
    test.add_argument("--factor", type=float, metavar="N", help="how many times the load it should hold; default 2, and 1.5 for a bearing")
    test.add_argument("--torque", action="append", default=[], metavar="GEAR=NM", help="N m on one gear of a pair, to test their teeth")
    test.add_argument("--radial", type=float, metavar="N", help="newtons across the axis of a bearing, to test it")
    test.add_argument("--axial", type=float, metavar="N", help="newtons along its axis")
    test.add_argument("--tilt", type=float, metavar="NM", help="N m that tilt it, for a bearing that is made for that")
    test.add_argument("--range", metavar="A,B", help="how far to move the joint")
    test.add_argument("--at", action="append", default=[], metavar="JOINT=N", help="where another joint stands meanwhile")
    test.add_argument("--as", dest="name", default="", metavar="NAME", help="keep this test; build runs it again when the shape changes")
    test.add_argument("--forget", action="store_true", help="don't keep the saved test WHAT any longer")
    looks(test, "--picture", "also draw it")
    simulate = add("simulate", "let the scene in tabs/try.json go, with gravity and contact; see --help simulation")
    simulate.add_argument("--seconds", type=float, metavar="N", help="how long; default 5. 0 shows how it starts")
    looks(simulate, "--picture", "also draw how it ends")
    history = add("history", "list versions, or: diff N [M], revert N")
    history.add_argument("action", nargs="?", choices=("list", "diff", "revert"), default="list")
    history.add_argument("n", nargs="*", type=int)
    view = add("view", "show the design in the browser, live")
    view.add_argument("--no-open", action="store_true", help="only print the address")
    view.add_argument("--linked", action="store_true", help=argparse.SUPPRESS)  # started by a CLI, and ends with it; see server.py
    view.add_argument("--asks", action="store_true", help=argparse.SUPPRESS)  # that CLI takes what the user asks in the page
    view.add_argument("--serve", action="store_true", help=argparse.SUPPRESS)  # the program behind the page
    comments = add("comments", "what the user marked in the viewer, or: done N...")
    comments.add_argument("action", nargs="?", choices=("list", "done"), default="list")
    comments.add_argument("n", nargs="*", type=int)
    pieces = add("pieces", "settle one gear pair, joint and part after the other: next, done PIECE NOTE, or list")
    pieces.add_argument("action", nargs="?", choices=("list", "next", "done", "leave"), default="list")
    pieces.add_argument("piece", nargs="?", default="", metavar="PIECE")
    pieces.add_argument("note", nargs="?", default="", metavar="NOTE", help="what limits it, with numbers, and what you changed")
    pieces.add_argument("--because", default="", metavar="WHY", help="why it is right without a test, or with a fault that is reported")
    export = add("export", "write files to exports/")
    export.add_argument("formats", nargs="+", choices=FORMATS, metavar="FORMAT", help="; ".join(f"{name}: {about}" for name, about in FORMATS.items()))
    export.add_argument("--part", action="append", help="only this part; can be repeated")
    export.add_argument("--printer", default="", metavar="NAME", help="for 3mf; default: the one in design.json, or a Bambu Lab H2D")
    add("stats", "tokens each command's output has cost")
    add("setup", "get a new install ready, which takes about a minute, and test it")
    return top


def looks(command, name: str, about: str) -> None:
    command.add_argument(name, nargs="?", const="look.png", default="look.png" if name == "path" else None, metavar="FILE", help=about + "; default look.png")
    command.add_argument("--view", default="", metavar="VIEWS", help="iso, back-iso, under, front, back, left, right, top, bottom; several with commas")
    command.add_argument("--size", type=int, metavar="PX", help="how wide each view is; default 1024, or 768 with several")
    command.add_argument("--explode", type=float, default=0, metavar="N", help="move parts apart, for example 0.8")
    command.add_argument("--section", default="", metavar="AXIS", help="cut in half to look inside: x, y, z, or y=12")
    if name == "path" or command.prog.endswith("build"):
        command.add_argument("--pose", action="append", default=[], metavar="JOINT=N", help="with a joint moved, such as lid_hinge=60")
    command.add_argument("--hide", action="append", default=[], metavar="PART")
    command.add_argument("--only", action="append", default=[], metavar="PART")
    command.add_argument("--plain", action="store_true", help="only the design, without names, sizes and directions")


def shot(args, path: str | None) -> dict | None:
    if not path:
        return None
    views = [v for v in args.view.replace(" ", "").split(",") if v]
    size = args.size or (768 if len(views) > 1 else 1024)
    if not 128 <= size <= 4096 or not 0 <= args.explode <= 10:
        raise ProjectError("a picture takes --size 128 to 4096 and --explode 0 to 10")
    if not path.lower().endswith(".png"):
        raise ProjectError("the picture's name should end in .png")
    return {"views": views, "size": size, "explode": args.explode, "section": args.section, "hide": args.hide, "only": args.only, "plain": args.plain,
            "pose": _pairs(getattr(args, "pose", []), "pose"), "path": Path(args.folder, path).resolve()}


GUIDES = Path(__file__).parent / "guides"


def topics() -> list[str]:
    return sorted(p.stem for p in GUIDES.glob("*.md"))


def joined(argv: list[str]) -> list[str]:
    """--range -90,90 as --range=-90,90, since argparse takes a value that starts with a minus for another option."""
    out = []
    for word in argv:
        if out and out[-1] in ("--fix", "--push", "--range") and re.match(r"-[\d.]", word):
            out[-1] += "=" + word
        else:
            out.append(word)
    return out


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) == 2 and argv[0] in ("--help", "-h", "help"):
        if argv[1] in topics():
            print((GUIDES / f"{argv[1]}.md").read_text(encoding="utf-8").strip())
            return 0
        if argv[1] not in COMMANDS:
            print(f"no guide called {argv[1]}; there are {', '.join(topics())}")
            return 1
        argv = [argv[1], "--help"]
    args = parser().parse_args(joined(argv))
    for given in ("what", "part", "parts", "hide", "only"):  # what was called "L bracket" in model.py is l_bracket now, and either will do
        if value := getattr(args, given, None):
            setattr(args, given, plain(value) if isinstance(value, str) else [plain(v) for names in value for v in names.split(",") if v.strip()])
    from .project import JobError, Project
    from .tokens import log
    project, code = Project(Path(args.folder or ".")), 0
    try:
        said = COMMANDS[args.command](project, args)
        code = int(getattr(args, "bad", False))
    except JobError as e:
        code, said = 1, failure(e.info)
        if project.report():
            said += "\nThe last good build is unchanged."
    except ProjectError as e:
        code, said = 1, f"FAILED: {e}"
    except KeyboardInterrupt:
        return 130
    if said:
        print(said)
    if args.command not in ("stats", "view") and project.started():
        log(project.cache, args.command, said)
    return code


def do_new(project, args) -> str:
    from .project import Project
    made = Project.create(project.root / args.name)
    return f"made {made.root}. Write model.py there, then run xeode3d build."


def do_build(project, args) -> str:
    return summary(project, project.build(shot(args, args.picture), args.reason))


def do_look(project, args) -> str:
    before = project.report()
    report = project.build(shot(args, args.path))
    same = before and before["fingerprint"] == report["fingerprint"]
    return "\n".join(picture_line(report)) if same else summary(project, report)


def do_inspect(project, args) -> str:
    report, found = project.inspect(args.parts)
    limit, rows = found["limit"], []
    for p in report["parts"]:
        if args.parts and p["id"] not in args.parts:
            continue
        row = outline(report, [p["id"]])[0]
        thin = found["thin"].get(p["id"])
        if not args.parts:  # every part, briefly
            if thin and thin["mm"] < limit:
                row += f"; THIN: {number(thin['mm'], 2)} mm wall at ({', '.join(map(number, thin['at']))})"
            rows.append(row)
            continue
        row += f"; from ({', '.join(map(number, p['low']))}) to ({', '.join(map(number, p['high']))})"
        if not p["buy"]:
            row += f"; {number(p['volume'] / 1000, 2)} cm3"
        if thin:
            row += f"; {'THIN: ' if thin['mm'] < limit else ''}thinnest wall {number(thin['mm'], 2)} mm at ({', '.join(map(number, thin['at']))})"
        rows.append(row)
    clashing = {(o["a"], o["b"]) for o in report["overlaps"]}  # these have a line of their own
    touch = [f"{g['a']}+{g['b']}" for g in found["gaps"] if g["gap"] < .001 and (g["a"], g["b"]) not in clashing]
    apart = [f"{g['a']}+{g['b']} {number(g['gap'], 2)}" for g in sorted(found["gaps"], key=lambda g: g["gap"]) if g["gap"] >= .001]
    if touch:
        rows.append("touching: " + ", ".join(touch))
    if apart:
        rows.append("smallest gaps, mm: " + ", ".join(apart))
    return "\n".join(rows + faults(report))


def do_parts(project, args) -> str:
    from .stock import load, looked_up
    if args.words:
        said = " ".join(args.words)
        if rows := looked_up(args.words):
            return "\n".join(rows)
        if any(w in said.lower() for w in ("screw", "bolt", "nut", "washer", "insert", "standoff", "spacer")):
            return "screws(...), standoffs(...) and insert(...) know the sizes of screws, nuts, washers, inserts and standoffs, and buy them: see xeode3d --help hardware. A spacer is tube(od=, id=, h=) with buy=\"spacer\""
        return f"nothing in the list says {said}. Look it up at its maker, and tell the user which sizes you couldn't confirm"
    return "\n".join(f"{kind}: {', '.join(rows)}" for kind, rows in load().items()) + "\nsizes and sources: xeode3d parts WORD"


def _pairs(given: list[str], what: str) -> dict:
    """--push, --at and --pose: a name and a number, or three."""
    out = {}
    for text in given:
        name, _, value = text.rpartition("=")
        try:
            numbers = [float(v) for v in value.split(",")]
        except ValueError:
            numbers = []
        if not name or len(numbers) not in ((1, 3) if what == "push" else (1,)):
            use = {"push": "FACE=N for newtons into a face, or FACE=X,Y,Z for a force with its direction, such as top=0,0,-50", "torque": "GEAR=N, such as pinion=2.6 for 2.6 N m on it"}
            raise ProjectError(f"--{what} {text}: use {use.get(what, 'JOINT=N, such as lid_hinge=45')}")
        out[name if what == "push" else plain(name)] = numbers if len(numbers) == 3 else numbers[0]
    return out


def _span(text: str) -> list[float]:
    try:
        return [float(v) for v in text.split(",")]
    except ValueError:
        raise ProjectError(f"--range {text}: use A,B, such as --range 0,90 or --range -45,45") from None


def _pair(what: str, report: dict) -> str:
    """The pair of gears that is meant by its own name, or by that of one of the gears."""
    pairs = [j for j in report["joints"] if j["kind"] == "gears"]
    found = [j["id"] for j in pairs if j["id"] == what] or [j["id"] for j in pairs if what in (j["a"], j["b"])]
    if len(found) == 1:
        return found[0]
    raise ProjectError(f"{what} meshes in {' and '.join(found)}; name one of these" if found else f"no pair of gears called {what}" + (f"; there are {', '.join(j['id'] for j in pairs)}" if pairs else "; gears(\"id\", a, b) in model.py makes one"))


def _wanted(args, report: dict, saved: dict) -> dict:
    """The test that the arguments ask for. A saved one can be tried with something changed."""
    given = {"fix": args.fix, "push": _pairs(args.push, "push"), "material": args.material, "up": args.up, "factor": args.factor, "at": _pairs(args.at, "at"), "torque": _pairs(args.torque, "torque"), "radial": args.radial, "axial": args.axial, "tilt": args.tilt,
             "range": _span(args.range) if args.range else None}
    given = {k: v for k, v in given.items() if v not in (None, [], {})}
    parts, joints = [p["id"] for p in report["parts"]], [j["id"] for j in report["joints"]]
    if args.what in saved and not (args.what in parts and {"fix", "push"} <= given.keys()):
        return saved[args.what] | given
    if "torque" in given:
        return {"gears": _pair(args.what, report)} | given
    if {"radial", "axial", "tilt"} & given.keys():
        return {"bearing": args.what} | given
    if args.what in joints and not {"fix", "push"} & given.keys():
        return {"joint": args.what} | given
    if args.what in parts:
        return {"part": args.what} | given
    known = [f"{word} {', '.join(ids)}" for word, ids in (("part", parts), ("joint", joints), ("saved test", list(saved))) if ids]
    raise ProjectError(f"nothing here is called {args.what}; there is {'; '.join(known)}")


def do_test(project, args) -> str:
    from .testing import LIMITS, basis, motion_faults, motion_rows, ok, told
    from .trials import Trials, rows
    trials = Trials(project)
    if args.forget:
        trials.remove(args.what)
        return f"forgot {args.what}"
    report = project.current()
    saved = trials.now(report)
    if not args.what:
        done = trials.all(report)
        args.bad = any(motion_faults(t) for t in report.get("motion", [])) or any("problem" in t or not ok(t) for t in done.values())
        loads = [t for t in done.values() if t.get("kind") in LIMITS]
        return "\n".join([*motion_rows(report), *rows(done), *([basis(loads)] if loads else [])]) or "nothing to test yet: this design has no joints and no saved tests; see xeode3d --help tests"
    test = trials.settled(_wanted(args, report, saved))
    found = trials.run(test, report)
    args.bad = not ok(found)
    if args.name:
        args.name = plain(args.name)
        trials.save(args.name, test)
    said = told(found)
    if args.name:
        said.append(f"saved as tests/{args.name}.json")
    if picture := shot(args, args.picture):
        said += picture_line({"picture": trials.draw(found, picture, report)})
    return "\n".join(said)


def do_simulate(project, args) -> str:
    from .scene import LONGEST
    from .testing import scene_basis, scene_rows
    if args.seconds is not None and not 0 <= args.seconds <= LONGEST:
        raise ProjectError(f"--seconds takes 0 to {LONGEST}")
    found = project.simulate(shot(args, args.picture), args.seconds)
    return "\n".join([*scene_rows(found), scene_basis(found), *picture_line(found)])


def _foreign(file: Path) -> bool:
    """Whether a file shows that a folder is for something else than a design."""
    from .convert import READERS
    return not file.name.startswith(".") and file.suffix.lower() not in (*READERS, ".png", ".jpg", ".jpeg", ".heic", ".webp", ".pdf")


def do_import(project, args) -> str:
    from . import telling
    from .library import amount
    library = project.library
    if not args.file:
        return "\n".join(f"{name}: imports/{file.name}, {amount(file.stat().st_size)}" for name, file in library.files().items()) or "nothing is imported yet"
    new = not project.root.exists()
    if not new and project.root == Path.cwd().resolve() and not project.started() and any(_foreign(f) for f in project.root.iterdir()):
        raise ProjectError(f"this folder has other things in it and no design. Say where the design is, or will be: xeode3d -C DIR import {shlex.quote(args.file)}")
    picture = shot(args, args.picture)
    try:
        name = library.add(Path(args.file), args.name, args.replace)
        project.fill_in()
        if warning := library.slow(name):
            print(warning, flush=True)  # before the wait
        about = library.about(name)
    except BaseException:
        library.take_back()
        if new:
            shutil.rmtree(project.root, ignore_errors=True)
        raise
    said = telling.file(name, library.files()[name], library.place(name), about, args.piece, args.all)
    return "\n".join([said, *picture_line({"picture": project.draw_import(name, args.piece, picture)} if picture else {})])


def do_history(project, args) -> str:
    from .history import History
    history = History(project)
    want = {"list": (0, 0), "diff": (1, 2), "revert": (1, 1)}[args.action]
    if not want[0] <= len(args.n) <= want[1]:
        raise ProjectError("use history, history diff N, history diff N M, or history revert N")
    if args.action == "revert":
        return summary(project, history.revert(args.n[0]))
    if args.action == "diff":
        return history.diff(*args.n).strip("\n") or "no difference"
    versions = history.versions()
    rows = [f"{n}: {history.about(n)['reason']}{'' if history.about(n)['built'] else ' (not built)'}" for n in reversed(versions)]
    return "\n".join(rows) or "no versions yet"


def do_view(project, args) -> str:
    from . import viewing
    if args.serve or args.linked:
        from .server import serve
        here = Path.cwd().resolve()  # where the chat that hears of a comment works, if there is one
        folder = project.root.relative_to(here).as_posix() if project.root.is_relative_to(here) else str(project.root)
        serve(project, folder="" if folder == "." else folder, linked=args.linked, asks=args.asks, open_page=not args.no_open)
        return ""
    return viewing.start(project, open_page=not args.no_open)


def do_comments(project, args) -> str:
    marks = Marks(project)
    if args.action == "list":
        return marks.told()
    if not args.n:
        raise ProjectError("say which, for example: comments done 3")
    marks.finish(args.n)
    return f"marked {', '.join(f'#{n}' for n in args.n)} as done"


def do_pieces(project, args) -> str:
    from .rounds import Rounds
    rounds = Rounds(project, args.folder)
    if args.action == "done":
        if not args.piece or not args.note:
            raise ProjectError('say which one and what was settled: pieces done PIECE "what limits it, with numbers, and what you changed"')
        said, good = rounds.done(plain(args.piece), args.note, args.because)
        args.bad = not good
        return said
    return {"list": rounds.listed, "next": rounds.next, "leave": lambda: rounds.leave(plain(args.piece))}[args.action]()


def do_export(project, args) -> str:
    files, left, more = project.export(list(dict.fromkeys(args.formats)), args.part, args.printer)
    said = ["wrote " + ", ".join(f.relative_to(project.root).as_posix() for f in files)] if files else []
    if any(f.suffix in (".step", ".stl", ".3mf", ".dxf", ".svg") for f in files):
        said.append("each model and outline was opened again, and its size matches")
    if left:
        said.append(f"not in the STEP file, since meshes have no exact faces: {', '.join(left)}. Export stl for those")
    return "\n".join(said + more)


def do_stats(project, args) -> str:
    from .tokens import table
    return table(project.cache)


def do_setup(project, args) -> str:
    from .setup import setup
    return setup()


COMMANDS = {name[3:]: function for name, function in list(globals().items()) if name.startswith("do_")}

if __name__ == "__main__":
    sys.exit(main())
