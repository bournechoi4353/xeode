import re

import pytest

from xeode.cli import COMMANDS, App
from xeode.markdown import Markdown
from xeode.ui import Terminal, short

SAMPLE = """# Title
Use **bold** and `a**b` here, but 2**3 and *args and **kwargs stay.
- one
  * two
```python
# not a heading
- not a bullet **x**
```
Plain - dash, snake_case and __init__.
"""


def plain(text):
    return re.sub(r"\x1b\[\d+m", "", text)


def render(pieces):
    markdown = Markdown()
    return "".join(markdown.feed(p) for p in pieces) + markdown.close()


def test_markdown_is_styled_and_keeps_the_text():
    out = render([SAMPLE])
    assert plain(out) == """Title
Use bold and a**b here, but 2**3 and *args and **kwargs stay.
• one
  • two
# not a heading
- not a bullet **x**
Plain - dash, snake_case and __init__.
"""
    assert "\x1b[1mbold" in out and "\x1b[36ma**b" in out


@pytest.mark.parametrize("size", [1, 2, 3, 7])
def test_markdown_does_not_depend_on_how_text_is_split(size):
    pieces = [SAMPLE[i:i + size] for i in range(0, len(SAMPLE), size)]
    assert render(pieces) == render([SAMPLE])


@pytest.mark.parametrize("text", ["", "-", "*", "**", "#", "a *", "x **y", "a ` b", "a ` b\nc", "**kwargs\nok"])
def test_unfinished_markdown_is_kept_as_text(text):
    assert plain(render([text])) == plain(render(text)) == text


@pytest.mark.parametrize("text", ["# a", "**a** b", "```\ncode", "`a`"])
def test_colour_never_leaks_out_of_a_message(text):
    codes = re.findall(r"\x1b\[\d+m", render([text]))
    assert codes[-1] == "\x1b[0m"


def test_text_streams_without_waiting_for_the_line_to_end():
    markdown = Markdown()
    assert markdown.feed("Hello wor") == "Hello wor"


def test_piped_output_is_plain(capsys):
    ui = Terminal(interactive=False)
    ui.stream("**a**\x1b[2J")
    ui.stream("")
    with ui.busy("Working"):
        ui.activity("read a.py")
    out, err = capsys.readouterr()
    assert out == "**a**\n" and err == "  read a.py\n"


def test_every_command_is_listed():
    handlers = {name[3:] for name in dir(App) if name.startswith("do_")}
    assert handlers | {"quit"} == set(COMMANDS)


def test_short_numbers():
    assert [short(n) for n in (999, 1000, 12_345, 999_949, 999_950, 2_500_000)] == [
        "999", "1.0k", "12.3k", "999.9k", "1.0M", "2.5M"]


@pytest.mark.parametrize("columns, drawn", [(100, True), (60, True), (30, False)])
def test_welcome_draws_the_geode_only_where_it_fits(monkeypatch, capsys, columns, drawn):
    monkeypatch.setenv("COLUMNS", str(columns))
    ui = Terminal()
    ui.colour = True
    ui.welcome("xeode 1", ["~/" + "deep/" * 20 + "project", "model medium", "Using ChatGPT plan"])
    out = re.sub(r"\x1b\[[\d;]*m", "", capsys.readouterr().out)
    assert ("▀" in out) is drawn
    assert "Using ChatGPT plan" in out and "project" in out
    if drawn:
        assert max(map(len, out.splitlines())) <= columns


def test_welcome_is_plain_text_without_colour(capsys):
    ui = Terminal()
    ui.colour = False
    ui.welcome("xeode 1", ["~/project", "model medium"])
    assert capsys.readouterr().out == "xeode 1\n~/project\nmodel medium\n"
