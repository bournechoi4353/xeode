import re

import pytest

from xeode.output import clean, estimate, preview, safe, shows_files, shows_failures, visible
from xeode.patch import PatchError, apply_hunks, parse


def test_clean():
    assert clean("\x1b[31mred\x1b[0m\r\n") == "red"
    assert clean("10%\r50%\r100%\ndone") == "100%\ndone"
    assert clean("a\na\na\na\nb") == "a\n[previous line repeated 3 more times]\nb"
    assert clean("a\na\nb") == "a\na\nb"
    assert clean("a\n\n\n\nb") == "a\n\nb"
    assert "\x1b" not in safe("\x1b]52;c;aGk=\x07hi") and safe("\x1b]0;t\x07hi") == "hi"


def test_nothing_is_missing_from_what_the_user_agrees_to():
    assert visible("rm x\x1b[2K\x1b[1Gls\r") == "rm x\\u001b[2K\\u001b[1Gls\\u000d" and visible("a\u202eb\u200bc\ufeff\U000e0041\x9b") == "a\\u202eb\\u200bc\\ufeff\\ue0041\\u009b"
    assert visible("a\u2800\u3164\u115f\u1160\uffa0b") == "a\\u2800\\u3164\\u115f\\u1160\\uffa0b"  # blanks that don't count as such
    plain = "tab\tand\nline, é, ü, 日本語, العربية, 😀, ❤️"
    assert visible(plain) == plain and visible("a\r\nb") == "a\nb"
    assert safe("half \ud83c") == "half \ufffd" and visible("half \ud83c") == "half \\ud83c"


def test_preview_keeps_both_ends():
    text = "\n".join(f"line {i}" for i in range(5000))
    short, cut = preview(text, 500)
    assert cut and short.startswith("line 0") and short.endswith("line 4999") and estimate(short) < 600
    left, right = map(int, re.search(r"\[\.\.\. lines (\d+)-(\d+) left out \.\.\.\]", short).groups())
    assert f"line {left - 2}\n[..." in short and f"...]\nline {right}\n" in short  # numbered from 1, as read counts them
    assert preview("short", 500) == ("short", False)
    assert preview("x" * 9000, 500)[1]


@pytest.mark.parametrize("command", [
    "cat a.py; cat b.py", "sed -n '1,260p' a.py", "git status --short; ls src; cat a.py | head -80", "cat a 2>/dev/null || true", "cat a 2>&1 | tail -5",
    "for f in a b; do echo \"== $f\"; cat $f; done", "cd src && nl -ba x.py", "git show HEAD:a.py", "git diff; grep -n 'def > x' a.py", "cat a.py\ncat b.py",
    "cat src/{a,b}.py", "ls tests/{x,y}; head -95 docs/{a,b/{c,d}}.txt", "{ cat a; cat b; } | head -50", "cat ${F}", "cat a.py; .venv/bin/python -V", "node --version && cat a.js"])
def test_commands_that_show_files(command):
    assert shows_files(command)


@pytest.mark.parametrize("command", [
    "pytest -q", "cat a.py && python -m pytest", "cat a > b", "cat a >> b", "ls -R", "grep -rn x .", "git log", "git commit -m x; git show", "npm test | tail -5",
    "find . -name '*.py'", "echo $(cat a; make)", "", "cat <<E > a\nx\nE", "{ make; cat a; }", "cat a; python setup.py --version", "python -V"])
def test_other_commands_stay_short(command):
    assert not shows_files(command)


def edit(original, body):
    [change] = parse(f"*** Begin Patch\n*** Update File: f\n{body}\n*** End Patch")
    return apply_hunks("f", original, change.hunks)


@pytest.mark.parametrize("text", [
    "======= 3 failed, 236 passed in 0.51s =======", "1 failed in 75.32s (0:01:15)", "2 passed, 1 error in 0.10s", "= 1 failed, 2 passed, 3 warnings, 2 errors in 3s =",
    "Ran 3 tests in 0.001s\n\nFAILED (failures=1)", "FAILED (errors=2, skipped=1)", "test result: FAILED. 3 passed; 1 failed; 0 ignored",
    "--- FAIL: TestAdd (0.00s)\nFAIL\nexit status 1", "FAIL\texample.com/add\t0.2s", " FAIL  src/add.test.ts > adds", "Tests:       1 failed, 2 passed, 3 total",
    "      Tests  2 failed | 5 passed (7)", "  3 passing (5ms)\n  1 failing", "# pass 3\n# fail 1", "not ok 2 - adds"])
def test_failed_tests_are_seen(text):
    assert shows_failures(f"collecting\n\x1b[31m{text}\x1b[0m\n")


@pytest.mark.parametrize("text", [
    "", "===== 239 passed in 0.51s =====", "2451 passed, 25 skipped, 31000 deselected, 1 xfailed in 4.00s", "OK", "test result: ok. 3 passed; 0 failed; 0 ignored", "ok  \texample.com/add\t0.2s",
    "Tests:       3 passed, 3 total", "0 failed, 3 passed in 0.1s", "# fail 0", "not ok 4 - adds # TODO later", "3 failed logins were found in the log", "FAILURE_MODES = 3", "read 10 errors in the list", "All 12 tests passed"])
def test_other_output_is_no_failed_test(text):
    assert not shows_failures(text)


def test_updates():
    assert edit("a\nb\nc\n", " a\n-b\n+B") == "a\nB\nc\n"
    assert edit("a\r\nb\r\n", "-b\n+B") == "a\r\nB\r\n"
    assert edit("a\nb", "-b\n+B") == "a\nB"
    assert edit("x\ndef f():\n  1\ndef g():\n  1\n", "@@ def g():\n-  1\n+  2") == "x\ndef f():\n  1\ndef g():\n  2\n"
    assert edit("a\nb\na\nb\n", "@@\n a\n-b\n+c\n*** End of File") == "a\nb\na\nc\n"
    assert edit("a  \nb\n", "-a\n+z") == "z\nb\n"
    assert edit("a\n", "+b") == "a\nb\n"


def test_lines_that_stay_keep_every_byte():
    mixed = "a\r\nb  \nc\r\nd"
    assert edit(mixed, " a\n b\n-c\n+x\n+y") == "a\r\nb  \nx\r\ny\r\nd"
    assert edit(mixed, " b\n+x\n c") == "a\r\nb  \nx\nc\r\nd"
    assert edit(mixed, "@@ c\n+x") == "a\r\nb  \nc\r\nx\r\nd"
    assert edit(mixed, " d\n+x") == "a\r\nb  \nc\r\nd\nx"
    assert edit(mixed, "-d") == "a\r\nb  \nc"
    assert edit("a  \nb\n", " a\n-b\n+x") == "a  \nx\n"


def test_another_indentation_is_refused():
    with pytest.raises(PatchError, match="aren't in the file"):  # the new line would end up outside the function
        edit("def f():\n        x = 1\n        y = 2\n", "     x = 1\n+    z = 3\n     y = 2")
    assert edit("class A:\n    def f():\n        x\n", "@@ def f():\n-        x\n+        y") == "class A:\n    def f():\n        y\n"


def test_failures_are_explicit():
    with pytest.raises(PatchError, match="2 places"):
        edit("a\na\n", "-a\n+b")
    with pytest.raises(PatchError, match="aren't in the file"):
        edit("a\n", "-zzz\n+b")
    for bad in ("nope", "*** Begin Patch\n*** End Patch", "*** Begin Patch\n*** Add File: x\nraw\n*** End Patch"):
        with pytest.raises(PatchError):
            parse(bad)


def test_the_order_of_the_changes_can_tell_the_place():
    twice = "def f():\n    x\n    y\ndef g():\n    x\n    y\n"
    assert edit(twice, "-    x\n+    z\n@@\n-def g():\n+def h():") == twice.replace("x", "z", 1).replace("g", "h")
    assert edit(twice, "@@\n".join(["-    x\n+    a\n", "-    y\n+    b\n"] * 2)) == twice.replace("x", "a").replace("y", "b")
    for unclear in ("-    x\n+    a\n@@ def g():\n-    y\n+    b",  # the first one can be in g, too
                    "-    x\n+    z\n@@\n-def f():\n+def h():", "-def f():\n+def h():\n@@\n-    x\n+    z",
                    "-    x\n+    a\n@@\n-    x\n+    a\n@@\n-    y\n+    b\n@@\n-nowhere\n+b"):
        with pytest.raises(PatchError, match="2 places|aren't in the file"):
            edit(twice, unclear)


def test_changes_in_another_order():
    text = "def f():\n    x\n    y\ndef g():\n    x\n"
    assert edit(text, "-def g():\n+def h():\n@@\n-    y\n+    z") == text.replace("g", "h").replace("y", "z")
    # A second change in the same function, named again.
    assert edit(text, "@@ def f():\n-    x\n+    a\n@@ def f():\n-    y\n+    b") == text.replace("x", "a", 1).replace("y", "b")
    for unclear in ("-def g():\n+def h():\n@@ def f():\n-    x\n+    a", "-    y\n+    b\n@@ def f():\n+    a",
                    "-    x\n     y\n def g():\n     x\n+    z\n@@\n-def f():\n+def h():\n@@\n-    y\n+    q\n@@ def g():\n-    y\n+    r"):
        with pytest.raises(PatchError, match="from top to bottom|aren't in the file"):
            edit(text, unclear)
    with pytest.raises(PatchError, match="aren't in the file"):  # only there since the first change
        edit(text, "-def g():\n+def g():\n+    new\n@@\n-    new\n+    other")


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
