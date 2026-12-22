import pytest

from xeode.output import clean, estimate, preview, safe
from xeode.patch import PatchError, apply_hunks, parse


def test_clean():
    assert clean("\x1b[31mred\x1b[0m\r\n") == "red"
    assert clean("10%\r50%\r100%\ndone") == "100%\ndone"
    assert clean("a\na\na\na\nb") == "a\n[previous line repeated 3 more times]\nb"
    assert clean("a\na\nb") == "a\na\nb"
    assert clean("a\n\n\n\nb") == "a\n\nb"
    assert "\x1b" not in safe("\x1b]52;c;aGk=\x07hi") and safe("\x1b]0;t\x07hi") == "hi"


def test_preview_keeps_both_ends():
    text = "\n".join(f"line {i}" for i in range(5000))
    short, cut = preview(text, 500)
    assert cut and short.startswith("line 0") and short.endswith("line 4999") and estimate(short) < 600
    assert preview("short", 500) == ("short", False)
    assert preview("x" * 9000, 500)[1]


def edit(original, body):
    [change] = parse(f"*** Begin Patch\n*** Update File: f\n{body}\n*** End Patch")
    return apply_hunks("f", original, change.hunks)


def test_updates():
    assert edit("a\nb\nc\n", " a\n-b\n+B") == "a\nB\nc\n"
    assert edit("a\r\nb\r\n", "-b\n+B") == "a\r\nB\r\n"
    assert edit("a\nb", "-b\n+B") == "a\nB"
    assert edit("x\ndef f():\n  1\ndef g():\n  1\n", "@@ def g():\n-  1\n+  2") == "x\ndef f():\n  1\ndef g():\n  2\n"
    assert edit("a\nb\na\nb\n", "@@\n a\n-b\n+c\n*** End of File") == "a\nb\na\nc\n"
    assert edit("a  \nb\n", "-a\n+z") == "z\nb\n"
    assert edit("a\n", "+b") == "a\nb\n"


def test_failures_are_explicit():
    with pytest.raises(PatchError, match="2 places"):
        edit("a\na\n", "-a\n+b")
    with pytest.raises(PatchError, match="aren't in the file"):
        edit("a\n", "-zzz\n+b")
    for bad in ("nope", "*** Begin Patch\n*** End Patch", "*** Begin Patch\n*** Add File: x\nraw\n*** End Patch"):
        with pytest.raises(PatchError):
            parse(bad)


def test_multi_file_parse():
    kinds = [(c.kind, c.path, c.move_to) for c in parse(
        "*** Begin Patch\n*** Add File: n\n+x\n*** Delete File: d\n*** Update File: u\n*** Move to: v\n*** End Patch")]
    assert kinds == [("add", "n", ""), ("delete", "d", ""), ("update", "u", "v")]


def test_blank_lines_may_be_miscounted():
    text = "a = 1\n\nb = 2\n\n\n\ndef f():\n    x\n    y\n"
    assert edit(text, " a = 1\n \n \n+new = 0\n+\n b = 2") == text.replace("b = 2", "new = 0\n\nb = 2")
    assert edit(text, "-b = 2\n+b = 3\n def f():") == text.replace("b = 2", "b = 3")
    assert edit(text, " def f():\n \n-    x\n     y") == text.replace("    x\n", "")
    with pytest.raises(PatchError, match="aren't in the file"):
        edit(text, " a = 1\n def f():\n+z")
    with pytest.raises(PatchError, match="aren't in the file"):  # two places would fit, so it isn't clear which
        edit("a\n\nb\na\n\nb\n", " a\n+c\n b")
