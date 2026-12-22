"""The startup logo: a red crystal geode, drawn two pixels to a character."""
from __future__ import annotations

# w glint, p pink facet, h bright, b red, r deep red, d dark, k hollow, m/s stone base
PIXELS = """
......bphph.......
.....phbrhbp......
....bhrbdrphb.....
....hbrdrdbrh.....
...phrddbrdrhb....
...hbrdkdrdrbh....
..bhrdbrdkdrbph...
..phrdrdkkdbrhb...
..hbrrdkkkkdrbh...
.bhrdrdkkkddrbwh..
.phbrddkkkkdrrhb..
.hbrdrkkkkkdrbhp..
bhpbrddkkkddrbhhb.
hbhprrdkkddrbphbh.
bhbhwbrddrrbhbphbr
rbhbhpbrrbhwhbhbbr
mrrbbhbbhbbhbbrrmm
smmrrmmssmrrmmssss
""".split()
WIDTH = len(PIXELS[0])
RED = {"w": 231, "p": 210, "h": 196, "b": 160, "r": 124, "d": 88, "k": 52, "m": 95, "s": 240}
GREY = {"w": 231, "p": 253, "h": 250, "b": 247, "r": 243, "d": 239, "k": 235, "m": 242, "s": 238}

def rows(mono: bool = False) -> list[str]:
    """Styled lines, each WIDTH columns wide."""
    colours = GREY if mono else RED
    lines = []
    for upper, lower in zip(PIXELS[::2], PIXELS[1::2]):
        line = ""
        for a, b in zip(upper, lower):
            if a == b == ".":
                line += "\x1b[0m "
            elif a == ".":
                line += f"\x1b[0;38;5;{colours[b]}m▄"
            elif b == ".":
                line += f"\x1b[0;38;5;{colours[a]}m▀"
            else:
                line += f"\x1b[0;38;5;{colours[a]};48;5;{colours[b]}m▀"
        lines.append(line + "\x1b[0m")
    return lines
