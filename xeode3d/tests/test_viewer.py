"""The viewer as a person uses it, in a real browser without a window. Skipped where there is no Chrome."""
import json
import time
from pathlib import Path

import pytest
from browser import CHROME, Browser
from viewing import Viewer

from xeode3d import box, tetra

FILES = Path(__file__).with_name("files")
pytestmark = pytest.mark.skipif(not CHROME, reason="needs Chrome, Chromium or Edge")

BOX = """
from xeode3d import *
W = param("width", 60, min=30, max=120, note="Outside width")
base = part("base", box(W, 40, 20).hollow(2))
lid = part("lid", box(W, 40, 3).on_top_of(base))
"""
SETTLED = "document.querySelector('.status.good') !== null"


@pytest.fixture
def seen(project):
    """A viewer and a browser that shows it."""
    viewer, browser = Viewer(project.root), Browser()
    browser.open(viewer.url)
    browser.wait("Boolean(window.stage)")
    yield project, viewer, browser
    browser.close()
    viewer.close()
    assert not browser.errors


def spot(browser, point, part):
    """Where a point of a part is on the page."""
    return browser.js("""(() => { const r = document.querySelector('canvas').getBoundingClientRect(), p = stage.where(%s, '%s'); return [r.left + p.x, r.top + p.y]; })()""" % (json.dumps(point), part))


def still(browser):
    """Where the camera is, once it has stopped moving."""
    before = None
    while before != (now := browser.js("stage.view().position.map((v) => Math.round(v * 10))")):
        before = now
        time.sleep(.25)
    return now


def test_from_a_sketch_to_a_comment_on_a_face(seen):
    project, viewer, browser = seen
    (project.root / "sketch.txt").write_text("box back 50 4 40 at 5 10 20 turn -20 10 30\n")  # it turns around the middle of its underside
    browser.wait("stage.rough.children.length === 1")
    shown = browser.js("(() => { const b = stage.whole(false); return [b.min.x, b.min.y, b.min.z, b.max.x, b.max.y, b.max.z]; })()")
    low, high = box(50, 4, 40).rotate(-20, 10, 30, about=(0, 0, 0)).move(5, 10, 20).extent
    assert shown == pytest.approx([*low, *high], abs=.01)
    (project.root / "sketch.txt").write_text("box base 60 40 20\nbox lid 60 40 3 at 0 0 20\n")
    browser.wait("stage.rough.children.length === 2 && !document.querySelector('.chip').hidden")
    project.write(BOX)  # nobody runs build
    browser.wait(f"stage.bodies.size === 2 && stage.rough.children.length === 0 && {SETTLED}", 40)
    assert browser.js("document.querySelector('.chip').hidden")

    # a click on the lid, then a comment
    browser.js("stage.look('iso')")
    time.sleep(.6)
    browser.click(*spot(browser, [5, 5, 23], "lid"))
    browser.wait("document.querySelector('.target').innerText.includes('top face, flat, 60 x 40 mm')")
    browser.js("document.querySelector('textarea').focus()")
    browser.type("Make this 1 mm thicker")
    browser.key("Enter", 13)
    assert viewer.said()["ask"].startswith("Make this 1 mm thicker\n\n(Comment 1 in the 3D viewer, on lid (thing/model.py line 5), top face, flat, 60 x 40 mm, at (")
    browser.wait("document.querySelectorAll('.pin').length === 1")
    viewer.process.stdin.write('{"answered": 1, "reply": "<b>Done</b>", "done": true}\n')
    viewer.process.stdin.flush()
    browser.wait("document.querySelector('.chat').textContent === '<b>Done</b>'")
    saved = json.loads((project.root / "comments.json").read_text())["comments"][0]
    assert saved["part"] == "lid" and abs(saved["point"][0] - 5) < .5 and abs(saved["point"][1] - 5) < .5 and saved["point"][2] == 23

    # a dimension, changed here, while the camera stays where the user put it
    browser.drag(600, 200, 90, 30)
    camera = still(browser)
    browser.js("(() => { const i = document.querySelector('#p-width'); i.value = 100; i.dispatchEvent(new Event('change')); })()")
    browser.wait(f"document.querySelectorAll('.versions li').length === 2 && {SETTLED}")
    assert browser.js("(() => { const b = stage.bodies.get('lid').box; return Math.round(b.max.x - b.min.x); })()") == 100
    assert still(browser) == camera

    # a value that can't be built, and undoing it
    project.write(BOX.replace(".hollow(2)", ".hollow(W / 5)"))
    browser.wait("!document.querySelector('.banner').hidden")
    assert "part base, line 4" in browser.js("document.querySelector('.banner').innerText") and browser.js("stage.bodies.size") == 2
    browser.js("[...document.querySelectorAll('.versions li')].at(-1).querySelector('button').click()")
    browser.wait(f"document.querySelector('.banner').hidden && {SETTLED}")
    assert (project.root / "model.py").read_text() == BOX and json.loads((project.root / "params.json").read_text()) == {"width": 60}


def test_the_tools(seen):
    project, _, browser = seen
    project.write(BOX + "clip = part('clip', box(10, 10, 10).right_of(base, gap=0.1))\n")
    browser.wait(f"stage.bodies.size === 3 && {SETTLED}", 40)
    browser.js("stage.look('iso')")
    time.sleep(.6)

    # hide and show, from the list and with a key
    browser.js("document.querySelectorAll('.parts .eye')[1].click()")
    assert browser.js("[...stage.bodies.values()].map((b) => b.group.visible)") == [True, False, True]
    assert browser.js("(() => { const p = [%f, %f]; return stage.hit(...p).part; })()" % tuple(spot(browser, [5, 5, 23], "lid"))) == "base"  # what lies behind it
    browser.press("Show everything")
    assert browser.js("[...stage.bodies.values()].every((b) => b.group.visible)")

    # measuring between two flat faces gives their distance, wherever they are clicked
    browser.key("m")
    for point, part in (([10, 10, 23], "lid"), ([35.1, 0, 10], "clip")):
        browser.click(*spot(browser, point, part))
    text = browser.wait("document.querySelector('.reading').textContent.includes('between the points') && document.querySelector('.reading').textContent")
    assert "13.00 mm between the faces" in text
    browser.key("Escape", 27)

    # a cut hides what is in front, for clicks too
    lid = spot(browser, [0, -15, 23], "lid")
    assert browser.js("stage.hit(%f, %f).part" % tuple(lid)) == "lid"
    browser.key("x")
    assert browser.js("(() => { const h = stage.hit(%f, %f); return !h || h.point[1] >= -0.001; })()" % tuple(lid))
    browser.key("x")

    browser.key("e")
    assert browser.js("stage.bodies.get('lid').group.position.z") > 1
    browser.key("e")
    assert browser.js("stage.bodies.get('lid').group.position.length()") == 0

    browser.key("g")
    browser.wait("document.querySelector('.checks').innerText.includes('base and clip: 0.1 mm apart, tight')")
    assert "base and lid touch" in browser.js("document.querySelector('.checks').innerText")

    # the bar stays inside the view however wide the window is, and so does what opens above it
    browser.key("x")
    for width in (1250, 1240, 1000, 905, 641, 500, 360):
        browser.call("Emulation.setDeviceMetricsOverride", width=width, height=800, deviceScaleFactor=1, mobile=False)
        assert browser.js("""(() => { const [view, bar, over] = ['main', '.tools', '.popover'].map((name) => document.querySelector(name).getBoundingClientRect());
            return [bar, over].every((b) => b.left >= view.left && b.right <= view.right) && over.bottom < bar.top; })()"""), width


# -- trying a design ---------------------------------------------------------------------

HINGED = """from xeode3d import *
D = param("depth", 60, min=40, max=90)
base = part("base", box(80, D, 30, round=3).hollow(2))
lid = part("lid", box(80, D, 3, round=3).on_top_of(base))
hinge("lid_hinge", base, lid)
"""
BALL = {"say": "Drop the ball in, then shut the lid.", "start": {"lid_hinge": 100}, "add": ["sphere ball 16 at 0 0 60 mass 5"]}
CLOCK = "document.querySelector('.try small').textContent"
ANGLE = "parseFloat([...document.querySelectorAll('output')].find((o) => !o.closest('[hidden]')).textContent)"


def height(part):
    return f"stage.bodies.get('{part}').group.position.z"


def trying(project, scene):
    (project.root / "tabs").mkdir(exist_ok=True)
    (project.root / "tabs" / "try.json").write_text(json.dumps(scene))


def test_trying_a_design(seen):
    project, _, browser = seen
    project.write(HINGED).build()
    trying(project, BALL)
    browser.wait(f"stage.bodies.size === 3 && {SETTLED}", 40)
    browser.press("Try it")
    browser.wait(f"{CLOCK}.startsWith('at rest after')", 30)
    told = browser.js("document.querySelector('.try').innerText")
    assert "Drop the ball in" in told and "Simulated: gravity, contact, friction 0.4, joints without play" in told and "An estimate, not proof." in told
    assert browser.js(height("ball")) == pytest.approx(-58, abs=.5)  # it lies in the box, perhaps against a rounded corner
    lies = browser.js(ANGLE)
    assert 100 < lies < 111  # the lid has fallen open

    # pull the lid by its front edge, over to the front
    x, y = spot(browser, [0, -28, 33], "lid")
    to = browser.js("(() => { const r = document.querySelector('canvas').getBoundingClientRect(), p = stage.where([0, -10, 60]); return [r.left + p.x, r.top + p.y]; })()")
    said = browser.drag(x, y, to[0] - x, to[1] - y, lambda: browser.wait("document.querySelector('.tag.tie')?.textContent.endsWith(' N') && document.querySelector('.tag.tie').textContent"))
    assert 0 < float(said.split()[0]) < 5
    browser.wait(f"{ANGLE} < 2 && {CLOCK}.startsWith('at rest')", 30)  # past the top, it falls shut
    assert browser.js("document.querySelector('.tag.tie') === null && document.querySelector('.target').innerText.startsWith('The whole design')")  # a pull is not a click

    # a hand on the hinge, and off again
    browser.slide("lid hinge", 60)
    browser.wait(f"Math.abs({ANGLE} - 60) < .3")
    told = browser.js("document.querySelector('.try').innerText")
    assert "moved by you" in told and "Only moved: lid hinge, with whatever force it takes." in told
    browser.press("let go")
    browser.wait(f"{ANGLE} < 2")
    assert "moves by itself" in browser.js("document.querySelector('.try').innerText")

    # time
    browser.press("Start over")
    browser.wait(f"parseFloat({CLOCK}) > .02")
    browser.press("Pause")
    time.sleep(.2)
    before = browser.js(f"[{CLOCK}, {height('ball')}]")
    time.sleep(.4)
    assert browser.js(f"[{CLOCK}, {height('ball')}]") == before and "rest" not in before[0]
    browser.press("Slow")
    browser.press("Start over")
    browser.wait(f"parseFloat({CLOCK}) < .05")
    began = time.monotonic()
    browser.wait(f"parseFloat({CLOCK}) >= .2")
    assert time.monotonic() - began > .7  # a fifth of the speed
    browser.key(" ", 32)
    browser.wait("[...document.querySelectorAll('.try button')].some((b) => b.textContent === 'Play')")

    # the scene leaves nothing behind
    browser.press("Model")
    browser.wait("stage.bodies.size === 3 && [...stage.bodies.values()].every((b) => b.group.visible && b.group.position.length() === 0)")


def test_a_scene_follows_the_design(seen):
    project, _, browser = seen
    project.library.about(project.library.add(FILES / "motor.step"))
    project.write(HINGED)
    trying(project, {"hold": ["wall"]})
    browser.wait(f"stage.bodies.size === 3 && {SETTLED}", 40)
    browser.js('document.querySelector("[aria-label=\\"Show motor.step\\"]").click()')
    browser.wait("stage.bodies.has('import:motor')")
    browser.press("Try it")
    browser.wait("document.querySelector('.try li.bad')?.textContent.includes('no part called wall')", 30)
    trying(project, BALL | {"hold": ["base"]})  # nobody presses anything
    browser.wait(f"stage.bodies.has('ball') && {CLOCK}", 30)
    shown = "[...stage.bodies.values()].filter((b) => b.group.visible).map((b) => b.id).sort()"
    assert browser.js(shown) == ["ball", "base", "lid", "lid_hinge_pin"]  # not the file that is shown by itself
    browser.js("(() => { const i = document.querySelector('#p-depth'); i.value = 80; i.dispatchEvent(new Event('change')); })()")
    browser.wait(f"{SETTLED} && {CLOCK}.startsWith('at rest') && (() => {{ const b = stage.bodies.get('base').box; return Math.round(b.max.y - b.min.y) === 85; }})()  // with the hinge's 5 mm", 40)
    assert browser.js(height("ball")) == pytest.approx(-58, abs=.5)
    browser.press("Model")
    browser.wait(f"JSON.stringify({shown}) === JSON.stringify(['base', 'import:motor', 'lid', 'lid_hinge_pin'])")
    browser.press("Try it")
    browser.wait("stage.bodies.has('ball')", 30)
    (project.root / "design.json").write_text('{"tabs": []}')
    browser.wait("document.querySelector('nav').hidden && !stage.bodies.has('ball') && stage.bodies.get('lid').group.visible")


def test_moving_joints_and_showing_where_they_hit(seen):
    project, _, browser = seen
    project.write("""from xeode3d import *
base = part("base", box(60, 40, 20))
lid = part("lid", box(60, 40, 3).on_top_of(base, gap=2))
post = part("post", box(60, 4, 50).move(y=36, z=15))
fasten(base, post)
pivot("back", base, lid, at=(0, 20, 23.5), axis="-x", range_deg=(0, 170))
""")
    browser.wait(f"stage.bodies.size === 3 && {SETTLED}", 40)
    browser.wait("document.querySelector('.checks').innerText.includes('back: lid runs into post at ')")
    hit = float(browser.js("document.querySelector('.checks').innerText").split(" at ")[1].rstrip("°"))
    browser.slide("back", 90)
    corner = "(() => { const p = stage.bodies.get('lid').group.localToWorld(stage.bodies.get('lid').group.position.clone().set(0, -20, 22)); return [p.x, p.y, p.z]; })()"
    browser.wait(f"{corner}[2] > 60")
    assert browser.js(corner) == pytest.approx([0, 18.5, 63.5], abs=.01)  # its front edge, turned by 90 degrees around the pivot

    # what is clicked is what is seen there now
    browser.js("stage.look('iso')")
    time.sleep(.6)
    browser.click(*spot(browser, [20, -5, 22], "lid"))
    browser.wait("document.querySelector('.target').innerText.includes('bottom face, flat, 60 x 40 mm')")

    browser.js("document.querySelector('.checks li.bad button').click()")
    browser.wait(f"{ANGLE} > {hit}")
    browser.wait("document.querySelectorAll('.parts li.chosen').length === 2")
    browser.press("back")
    browser.wait("stage.bodies.get('lid').group.position.length() === 0")


# -- strength ------------------------------------------------------------------------------

ARM = """from xeode3d import *
L = param("length", 100, min=60, max=140)
arm = box(L, 20, 10)
for x in (12, 26):
    arm = arm.cut(cylinder(d=6, h=40).move(x=x - L / 2, z=-10))
arm = part("arm", arm)
load = part("load", box(20, 20, 20).on_top_of(arm).move(x=L / 2 - 10))
"""
PANEL = "document.querySelector('.strength')"
FACES = "[...document.querySelectorAll('.face')].map((f) => f.firstChild.textContent)"


@pytest.mark.skipif(not tetra.program(), reason="needs gmsh: uv sync --all-extras")
def test_loading_a_part(seen):
    project, _, browser = seen
    project.write(ARM)
    browser.wait(f"stage.bodies.size === 2 && {SETTLED}", 40)
    browser.press("Strength")
    assert "Click the part to test." in browser.js(f"{PANEL}.innerText") and browser.js("document.querySelector('.ask').hidden")
    browser.js("stage.look('top')")
    time.sleep(.6)
    browser.click(*spot(browser, [-10, 0, 10], "arm"))
    browser.wait("!stage.bodies.get('load').group.visible")  # a test is about one part
    browser.js("stage.look('iso')")
    time.sleep(.6)
    browser.click(*spot(browser, [-39.5, 2.9, 9], "arm"))  # the wall of a hole, just under its rim
    browser.wait(f"{FACES}.length === 1")
    assert browser.js(FACES) == ["hole, 6 mm across, 10 mm long"]
    browser.press("all 2")
    browser.wait(f"{FACES}[0] === '2 holes, 6 mm across'")
    browser.js("document.querySelectorAll('.field')[1].click()")
    browser.click(*spot(browser, [40, 0, 10], "arm"))
    browser.wait(f"{FACES}.length === 2")
    browser.click(*spot(browser, [40, 0, 10], "arm"))  # a second click takes it out
    browser.wait(f"{FACES}.length === 1")
    browser.click(*spot(browser, [50, 0, 5], "arm"))
    browser.wait(f"{FACES}[1] === 'right face, flat, 20 x 10 mm'")

    browser.press("Test")
    browser.wait(f"{PANEL}.innerText.includes('It holds.')", 60)
    told = browser.js(f"{PANEL}.innerText")
    assert "you want at least 2" in told and "An estimate, not proof that it is safe" in told and "Bambu PLA Basic" in told
    assert browser.js("stage.load !== null && !stage.bodies.get('arm').solid.visible")
    most = browser.js("Math.max(...stage.load.skin.stress)")
    assert f"{most:.1f}".rstrip("0").rstrip(".") + " N/mm²" in told
    browser.click(*spot(browser, [45, 5, 10], "arm"))  # what it is there
    browser.wait("[...document.querySelectorAll('.tag.tie')].filter((t) => t.textContent.includes('N/mm²')).length === 2")
    assert browser.js(FACES)[1] == "right face, flat, 20 x 10 mm"  # reading changes nothing

    # another force: that answer no longer counts
    browser.js("(() => { const i = document.querySelector('[aria-label=Newtons]'); i.value = 900; i.dispatchEvent(new Event('change')); })()")
    assert browser.js(f"stage.load === null && !{PANEL}.innerText.includes('It holds.')")
    browser.press("Test")
    browser.wait(f"{PANEL}.innerText.includes('Too weak.')", 60)
    browser.js("(() => { const i = document.querySelector('.result input:not([type])'); i.value = 'Shelf load!'; })()")
    browser.press("Save test")
    browser.wait("document.querySelector('.tests').innerText.includes('shelf load\\ntoo weak: safety factor 0.')")
    saved = json.loads((project.root / "tests/shelf_load.json").read_text())
    assert saved["fix"] == ["hole:6"] and saved["push"] == {"right": [0, 0, -900]} and saved["part"] == "arm"

    # closed, and opened again from the list: its answer is known
    browser.press("Strength")
    assert browser.js("stage.load === null && [...stage.bodies.values()].every((b) => b.group.visible && b.solid.visible) && !document.querySelector('.ask').hidden")
    browser.js("document.querySelector('.tests .name').click()")
    browser.wait(f"{PANEL}.innerText.includes('Too weak.')")
    assert browser.js(FACES) == ["2 holes, 6 mm across", "right face, flat, 20 x 10 mm"] and browser.js("document.querySelector('[aria-label=Newtons]').value") == "900"

    # the design changes: the test stays, its answer doesn't
    project.write(ARM.replace("box(L, 20, 10)", "box(L, 20, 14)"))
    browser.wait(f"{FACES}[1] === 'right face, flat, 20 x 14 mm' && stage.load === null", 40)
    browser.wait("document.querySelector('.tests').innerText.includes('not run yet')")
    browser.press("Test")
    browser.wait(f"{PANEL}.innerText.includes('Safety factor')", 60)
    browser.js("document.querySelector('.tests .eye').click()")
    browser.wait("document.querySelector('.tests').closest('section').hidden")
    assert not (project.root / "tests/shelf_load.json").exists()


def test_a_saved_joint_test_shows_where_it_goes(seen):
    project, _, browser = seen
    project.write(HINGED)
    (project.root / "tests").mkdir(exist_ok=True)
    (project.root / "tests" / "half_open.json").write_text('{"joint": "lid_hinge", "range": [0, 45]}')
    browser.wait(f"stage.bodies.size === 3 && {SETTLED}", 40)
    browser.js("document.querySelector('.tests .name').click()")
    browser.wait(f"Math.abs({ANGLE} - 45) < .1")
    browser.wait("document.querySelector('.tests').innerText.includes('half open\\nok')")


def test_an_imported_file_shows_by_itself_until_it_is_used(seen):
    project, viewer, browser = seen
    project.library.about(project.library.add(FILES / "motor.step"))
    browser.wait("stage.bodies.size === 1")
    assert browser.js("(() => { const b = stage.bodies.get('import:motor').box; return Math.round(b.max.z - b.min.z); })()") == 58
    browser.js("stage.look('iso')")
    time.sleep(.6)
    browser.click(*spot(browser, [0, 0, 58], "import:motor"))
    browser.wait("document.querySelector('.target').innerText.includes('top face, flat, 5 x 5 mm')")
    browser.js("document.querySelector('textarea').focus()")
    browser.type("Hold this end")
    browser.key("Enter", 13)
    assert viewer.said()["ask"].startswith('Hold this end\n\n(Comment 1 in the 3D viewer, on the imported file, as imported("motor"), top face')
    project.write('from xeode3d import *\npart("plate", box(60, 60, 4))\n')
    browser.wait(f"stage.bodies.has('plate') && !stage.bodies.has('import:motor') && {SETTLED}", 40)  # it isn't in the design
    browser.js('document.querySelector("[aria-label=\\"Show motor.step\\"]").click()')
    browser.wait("stage.bodies.has('import:motor')")  # but can still be looked at
    project.write('from xeode3d import *\nplate = part("plate", box(60, 60, 4))\npart("motor", imported("motor").on_top_of(plate), buy="NEMA 17 motor")\n')
    browser.wait(f"stage.bodies.has('motor') && {SETTLED}", 40)
    assert "in the design" in browser.js("document.body.innerText")


BOLTED = """
from xeode3d import *
W = param("width", 60, min=30, max=120)
base = part("base", box(W, 40, 16))
lid = part("lid", box(W, 40, 5).on_top_of(base))
screws("bolts", lid, base, "M4", at=corners(lid, 8), hold="thread")
"""
SHOWN = "[...stage.bodies.values()].filter((b) => b.group.visible).map((b) => b.id).sort()"
STEP = "document.querySelector('.try:not([hidden]) small')?.textContent"


def writes(project, about):
    (project.root / "tabs").mkdir(exist_ok=True)
    (project.root / "tabs" / "build.json").write_text(json.dumps(about))


def test_the_same_thing_to_buy_has_one_line(seen):
    project, _, browser = seen
    project.write("""from xeode3d import *
base = part("base", box(60, 40, 10))
for i, x in enumerate((-20, 20)):
    part(f"pin_{i}", cylinder(d=4, h=12).move(x, 0, 10), "steel", buy="dowel pin 4 x 12")
part("cap", box(20, 20, 3).move(0, 0, 10), buy="cap from the shop")
""")
    browser.wait(f"stage.bodies.size === 4 && {SETTLED}", 40)
    assert browser.js("[...document.querySelectorAll('.parts li .name')].map((b) => [...b.children].map((c) => c.textContent).join(' ').trim())") == ["base", "dowel pin 4 x 12 ×2", "cap from the shop"]
    line, seen_now = "[...document.querySelectorAll('.parts li')].find((l) => l.textContent.includes('dowel'))", "[...stage.bodies.values()].filter((b) => b.group.visible).map((b) => b.id).sort()"
    browser.js(f"{line}.querySelector('.name').click()")
    browser.wait(f"{line}.className.includes('chosen') && document.querySelectorAll('.parts li.chosen').length === 1")
    browser.js(f"{line}.querySelector('.eye').click()")
    assert browser.js(seen_now) == ["base", "cap"] and browser.js(f"{line}.className.includes('off')")
    browser.js(f"{line}.querySelector('.eye').click()")
    assert browser.js(seen_now) == ["base", "cap", "pin_0", "pin_1"]
    browser.js("document.activeElement.blur()")
    browser.key("i", 73)  # what is selected, alone
    assert browser.js(seen_now) == ["pin_0", "pin_1"]
    browser.key("i", 73)
    assert browser.js(seen_now) == ["base", "cap", "pin_0", "pin_1"]


def test_building_a_design_step_by_step(seen):
    project, _, browser = seen
    project.write(BOLTED).build()
    browser.wait(f"stage.bodies.size === 3 && {SETTLED}", 40)
    browser.press("Build it")
    browser.wait(f"{STEP} === 'Step 1 of 1' || {STEP} === 'Step 1 of 2'", 30)
    told = browser.js("document.querySelector('.try:not([hidden])').innerText")
    assert "Start with base." in told and "from above: lid" in told and "Nobody has built it yet." in told
    everything = browser.js("document.body.innerText")
    assert "socket head screw (ISO 4762)" in everything and "To buy" in everything and "To make" in everything and "60 × 40 × 16 mm" in everything

    # the last step: four screws that are one part in the design go in one by one
    browser.js("(() => { const i = document.querySelector('.try:not([hidden]) input[type=range]'); i.value = i.max; i.dispatchEvent(new Event('input')); })()")
    assert browser.js(SHOWN) == ["base", "bolts/0", "bolts/1", "bolts/2", "bolts/3", "lid"]  # and not the four as one
    assert browser.js("[0, 1, 2, 3].every((n) => stage.bodies.get(`bolts/${n}`).group.position.z > 1)")  # shown above their holes
    wide = browser.js("[0, 1, 2, 3].map((n) => { const b = stage.bodies.get(`bolts/${n}`).box; return b.max.x - b.min.x; })")
    assert wide == pytest.approx([7.2] * 4, abs=.3)  # the head of one M4 screw
    browser.wait("[0, 1, 2, 3].every((n) => stage.bodies.get(`bolts/${n}`).group.position.length() === 0)")  # then they are in
    browser.key(" ", 32)
    browser.wait("stage.bodies.get('bolts/0').group.position.z > 1")

    # another width while it is open
    project.write(BOLTED.replace('"width", 60', '"width", 90'))
    browser.wait(f"{SETTLED} && document.body.innerText.includes('90 × 40 × 16 mm') && (() => {{ const b = stage.bodies.get('lid').box; return Math.round(b.max.x - b.min.x); }})() === 90", 40)
    browser.wait("(() => { const b = stage.bodies.get('bolts/3')?.box; return b && Math.abs((b.max.x + b.min.x) / 2) > 30; })()")  # the pieces are those of the new design
    assert browser.js(SHOWN) == ["base", "bolts/0", "bolts/1", "bolts/2", "bolts/3", "lid"]

    # a click on a screw means the part it belongs to
    browser.wait("stage.bodies.get('bolts/0').group.position.length() === 0")
    middle = browser.js("(() => { const b = stage.bodies.get('bolts/0').box; return [(b.max.x + b.min.x) / 2, (b.max.y + b.min.y) / 2 - 2.6, b.max.z]; })()")
    still(browser)
    browser.click(*spot(browser, middle, "bolts/0"))
    browser.wait("document.querySelector('.target').innerText.includes('socket head screw')")

    # the printer
    browser.press("Lay the parts out for printing")
    browser.wait(f"{STEP} === 'Plate 1 of 1'", 40)
    assert browser.js(SHOWN) == ["base", "lid"]
    low = browser.js("['base', 'lid'].map((id) => { const b = stage.bodies.get(id); return b.box.clone().applyMatrix4(b.group.matrixWorld).min.z; })")
    assert low == pytest.approx([0, 0], abs=.02)  # both lie on the plate
    browser.press("Back to the steps")
    browser.wait(f"{STEP}.startsWith('Step')")

    # nothing of this stays in the Model tab
    browser.press("Model")
    browser.wait(f"JSON.stringify({SHOWN}) === JSON.stringify(['base', 'bolts', 'lid']) && [...stage.bodies.values()].every((b) => b.group.position.length() === 0)")
    browser.wait("stage.bodies.size === 3")


def test_what_is_written_about_building_it(seen):
    """Notes and tools are shown as text, a wrong file is said, and mending it is enough."""
    project, _, browser = seen
    bad = "<img src=x onerror='window.bad = 1'>"
    project.write(BOLTED).build()
    writes(project, {"tools": [bad], "first": f"First {bad}", "notes": {"lid": f"The `lid` {bad}"}, "last": bad})
    browser.wait(f"stage.bodies.size === 3 && {SETTLED}", 40)
    browser.press("Build it")
    browser.wait(f"{STEP}.startsWith('Step 1')", 30)
    assert browser.js("document.body.innerText").count(bad) >= 3 and browser.js("window.bad === undefined && document.querySelectorAll('img').length") == 1
    writes(project, {"notes": {"lidd": "x"}})
    browser.wait("document.querySelector('.try:not([hidden]) li.bad')?.textContent.includes('no part called lidd')", 30)
    assert browser.js(SHOWN) == ["base", "bolts", "lid"]  # the design itself, for want of steps
    writes(project, {"notes": {"lid": "Shiny side up."}})
    browser.wait("document.querySelector('.try:not([hidden])').innerText.includes('Shiny side up.')", 30)
    project.write("from xeode3d import *\npart('spacer', tube(od=20, id=8, h=5))\n")
    (project.root / "tabs" / "build.json").unlink()
    browser.wait("document.querySelector('.try:not([hidden])').innerText.includes('One part, so there is nothing to put together.')", 40)
    browser.wait(f"JSON.stringify({SHOWN}) === JSON.stringify(['spacer'])")
    assert all("409" in e and e.endswith("/build") for e in browser.errors)
    browser.errors.clear()  # that was the wrong file


def test_names_and_comments_are_shown_as_text(seen):
    """A file from somewhere else must not be able to run anything in the page."""
    project, _, browser = seen
    bad = "<img src=x onerror='window.bad = 1'>"
    (project.root / "design.json").write_text(json.dumps({"title": bad}))
    project.write(f"from xeode3d import *\nW = param('w', 5, note={bad!r})\npart('a', box(W, 5, 5), buy={bad!r})\nprint({bad!r})\n")
    (project.root / "comments.json").write_text(json.dumps({"next": 2, "comments": [{"id": 1, "text": bad, "done": False, "time": 0}]}))
    browser.wait(f"stage.bodies.size === 1 && {SETTLED}", 40)
    assert browser.js("document.body.innerText").count(bad) >= 4 and browser.js("window.bad === undefined && document.querySelectorAll('img').length") == 1
