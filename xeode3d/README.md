# xeode3d

3D design that a coding CLI such as xeode drives with text files and one command. The model
writes `model.py`, `xeode3d` builds it, checks it and draws it, and you watch it in your
browser. Everything runs on your computer. xeode3d itself never calls a model and needs no
key.

It works in millimetres, on macOS and Windows 11. Linux is not tested yet.

![The viewer with a hinged enclosure that xeode designed from a sketch, its lid open](../docs/viewer.png)

## Install

It comes with xeode. This needs [uv](https://docs.astral.sh/uv/), and brings both:

    uv tool install git+https://github.com/bournechoi4353/xeode.git

Before the first design, xeode gets it ready with `xeode3d setup`. That loads every library
once, which takes about a minute because the system checks them, and builds a hinged box as a test.

To use it with another CLI, run `xeode3d setup` yourself after an install or an update. Then
tell the model: "to design a 3D object, first run `xeode3d --help modeling`".

## Use

Ask xeode for what you want: "make a wall hook for a 2 kg bag", "design a hinged enclosure
for @sketch.jpg". The design opens in your browser and changes while the model works. There
you can

- turn it, hide parts, pull it apart, cut it open and measure it;
- change its sizes. This rebuilds on your computer and uses no tokens;
- mark a place and write a comment, or ask for a change there. It becomes the next message
  in xeode;
- move its joints, test how strong a part is, and try the design with gravity;
- see how it goes together step by step, what to buy, and how the parts lie on your printer;
- go back to an earlier version.

`/view` in xeode opens the viewer again.

Once the whole design stands, xeode lets the model go through it again piece by piece: the
loads, each pair of gears, each joint, each part, and the whole at the end. Every piece gets
its own tests and pictures. This finds weak spots that a look at the whole misses, and takes
far more of your allowance. `/pieces off` leaves it out.

A design is a folder:

| | |
|---|---|
| `model.py`, `params.json` | the parts, and the values you can change |
| `design.json` | process, material, and what the viewer offers |
| `sketch.txt` | the rough shapes shown before the model is there |
| `imports/` | your STEP, STL, OBJ, 3MF, DXF and SVG files, never changed |
| `tests/` | saved tests, which run again when a part changes |
| `tabs/` | the scene of the Try it tab, and notes for the Build it tab |
| `history/` | versions |
| `exports/` | files you asked for |

`xeode3d --help` lists the commands, and `xeode3d --help TOPIC` prints a guide.

## Files to make it from

Ask for them in the chat, or run `xeode3d export FORMAT`:

| | |
|---|---|
| `3mf` | plates for Bambu Studio and other slicers, laid out for your printer |
| `step`, `stl` | for CAD programs and workshops. STEP comes with the whole assembly too |
| `dxf`, `svg` | outlines of the flat parts, for a laser or router |
| `pdf` | the same outlines on paper at full size, to cut and drill along by hand |
| `bom` | what to buy and what to make, for a spreadsheet |
| `guide` | a page with a picture of every assembly step |

Models and outlines are opened again and measured before you get them. The printer is a Bambu
Lab H2D unless `design.json` names another one, such as `"printer": "X1C"`.

## What the checks mean

Results are estimates. They never prove that something is safe.

- **Overlaps and motion** are exact to a few hundredths of a millimetre. Every joint is moved
  through its range, together with what gears and loops tie to it. Joints that don't move each
  other are tried one at a time, not in every combination.
- **Strength** is worked out for one part at a time with small bends. It doesn't know about
  fatigue, heat, wear, impact, or how parts press on each other. The layers of printed parts
  hold less than the plastic itself, and that is counted. The solver is tested against
  formulas from engineering books: beams, plates with holes, straps that hang on a pin.
- **Gears** are tested for the bending of their teeth and the pressure between them, not for
  how long they last.
- **Try it** simulates gravity, contact and joints with MuJoCo. Parts don't bend there. What a
  joint is made to do is only moved, not simulated, and the tab says so.
- **Assembly steps** are worked out from the shapes: each part has to reach its place along a
  straight line. A part that has to be tilted or bent in is reported as having no way in.
- **Bought parts** have the sizes of their data sheets. [SOURCES.md](SOURCES.md) says where
  each number comes from and which ones weren't confirmed.

## Safety

`model.py` is code that a model wrote, and imported files can come from anywhere.

| | macOS, Windows | Linux |
|---|---|---|
| runs in its own process with a time limit (2 minutes), a memory limit (4 GB), an empty environment and a scratch folder | yes | yes |
| may import only shapes and maths; no `open`, `eval` and such | yes | yes |
| Python-level guard against files, network and programs | yes | yes |
| sandbox of the system: no network, no other programs, no writing outside the scratch folder, no reading your files | yes | **no** |

The import check and the guard stop mistakes, not an attacker. The sandbox is what contains
the code, so without one, only build designs you trust. Inside xeode, which already runs
commands in a sandbox, that one applies, because a sandbox can't be started within another.

The viewer listens on 127.0.0.1 only. Its address holds a random key, and requests from other
pages are refused. Text in imported files is treated as data, and links in SVG and XML files
are not followed.

The viewer itself isn't in a sandbox, so nothing in a design's folder may lead it to other
files. `model.py` can't leave links behind, and links in the folder are refused. The key kept in
`.cache/viewer.json`, which commands can read, opens the viewer but can't write to the chat. One
gap is known: a program that is already running as you, and swaps a folder for a link in the
moment between the check and the use, isn't caught.

## Licences

xeode3d is under the MIT licence. Stress tests use [gmsh](https://gmsh.info), which is under
the GPL. It is installed along with xeode and runs as a program of its own. The built viewer
contains [three.js](https://threejs.org), under [the MIT licence](xeode3d/site/three-license.txt) too.

## Develop

From the root of the repository:

    uv sync
    uv run pytest xeode3d/tests
    cd xeode3d/viewer && npm ci && npx tsc --noEmit && npm run build

Some tests need Chrome. The viewer's build goes into `xeode3d/site`, which is part of the
package. The versions of the libraries are fixed in [pyproject.toml](../pyproject.toml).
