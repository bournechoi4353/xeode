import os
import re
import time

import pytest

from xeode.cli import COMMANDS, App
from xeode.config import Config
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


def test_a_plain_question_can_be_the_last(monkeypatch, capsys):
    ui, asked = Terminal(interactive=True), []
    answers = iter(["s", "n", "s"])
    monkeypatch.setattr("builtins.input", lambda prompt: asked.append(prompt) or next(answers))
    assert ui.confirm("Run WITH NETWORK ACCESS: x", key="run:x", auto=False) == (False, "") and not ui.auto  # auto mode asks this too
    assert "stop asking" not in asked[0] and len(asked) == 2
    assert ui.confirm("Edit a.py?", key="edits", auto=True) == (True, "") and ui.auto and "[s]top asking" in asked[2]
    assert ui.confirm("Edit b.py?", key="edits", auto=True) == (True, "") and len(asked) == 3


def test_a_plain_question_hides_nothing(monkeypatch, capsys):
    ui = Terminal(interactive=True)
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    ui.confirm("Run: rm -r x\x1b[2K\x1b[1Gls", key=None, auto=False)
    ui.show_diff("+x = 1\u202e # harmless")
    out = capsys.readouterr().out
    assert "Run: rm -r x\\u001b[2K\\u001b[1Gls" in out and "+x = 1\\u202e # harmless" in out


def test_a_long_plain_question_says_at_its_end_what_it_was(monkeypatch, capsys):
    ui = Terminal(interactive=True)
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    monkeypatch.setattr("shutil.get_terminal_size", lambda *_: os.terminal_size((80, 24)))
    for rest, again in (("\n".join("abc"), 1), ("\n".join(["x"] * 30), 2), ("x" * 3_000, 2)):
        ui.confirm(f"Use demo: write\ntext: {rest}", key=None, auto=False)
        out = capsys.readouterr().out
        assert out.count("Use demo: write") == again and (again == 1 or out.rstrip().endswith("This was all of: Use demo: write"))


def test_a_command_is_no_answer_to_a_plain_question(monkeypatch, capsys):
    ui, answers = Terminal(interactive=True), iter(["/cost", "!ls", "/new now", "/etc/hosts is the wrong file"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    assert ui.confirm("Edit a.py?", key="edits", auto=True) == (False, " and said: /etc/hosts is the wrong file")
    assert capsys.readouterr().out.count("Answer the question first.") == 3


def test_nothing_is_drawn_over_a_plain_question(monkeypatch, capsys):
    ui = Terminal(interactive=True)
    ui.animated = True

    def answer(prompt):
        capsys.readouterr()
        time.sleep(0.35)
        assert capsys.readouterr().err == ""
        return "y"
    monkeypatch.setattr("builtins.input", answer)
    with ui.busy("Running"):
        time.sleep(0.25)
        assert "Running" in capsys.readouterr().err
        assert ui.confirm("Lend it?", key=None, auto=False) == (True, "")
        time.sleep(0.25)
        assert "Running" in capsys.readouterr().err


def test_mode_command(tmp_path, xeode_home):
    app = App(None, Config(model="m"), Terminal(interactive=False), tmp_path)
    app.open()
    app.do_mode("auto")
    assert (app.mode, app.ui.auto, app.agent.tools.planning) == ("auto", True, False) and not Config.path().exists()
    app.do_mode("plan")
    assert (app.mode, app.ui.auto, app.agent.tools.planning) == ("plan", False, True)
    app.do_mode("auto always")
    assert app.mode == "auto" and Config.load().mode == "auto"
    app.do_mode("ask always")
    assert app.mode == "ask" and Config.load().mode == "ask"
    for wrong in ("yolo", "auto never", "plan always"):
        with pytest.raises(ValueError):
            app.do_mode(wrong)
    assert [app.next_mode() or app.mode for _ in range(3)] == ["auto", "plan", "ask"]
    app.close()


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
