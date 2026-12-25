"""What is different on Windows. All that can be tried without one runs everywhere; commands in the containment are in test_safety.py."""
import base64
import importlib.util
import io
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import psutil
import pytest
from conftest import WINDOWS, completed, link, message, pc, sh
from PIL import Image
from test_agent import call, make, outputs, patch, root  # noqa: F401

from xeode import cli, config, git, images, sandbox, windows
from xeode.context import text_of
from xeode.credentials import VaultStore
from xeode.tools import Toolbox
from xeode.ui import Terminal

on_windows = pytest.mark.skipif(not WINDOWS, reason="only for Windows")


# -- the list of what a contained program may do, read back the way Windows does it --

def number(data, at, kind="I"):
    return struct.unpack_from(f"<{kind}", data, at)[0]


def told(data, at):
    at += number(data, at)
    return data[at + 4:at + 4 + number(data, at)].decode()


def rows(data, at):
    at += number(data, at)
    return [told(data, at + 4 + 4 * i) for i in range(number(data, at))]


def table(data, at):
    """Where its values are, by slot."""
    at += number(data, at)
    head = at - number(data, at, "i")
    return {slot: at + place for slot in range(number(data, head, "H") // 2 - 2) if (place := number(data, head + 4 + 2 * slot, "H"))}


def test_the_list_says_what_was_meant():
    data = windows.spec(writable=["C:\\a", "C:\\ä b"], readable=["C:\\r"], denied=["C:\\a\\.git\\config"], listed=["C:\\"], network=True)
    found = table(data, 0)
    assert data[4:8] == b"PSEC" and struct.unpack_from("<HH", data, found[0]) == (1, 1) and told(data, found[1]) == windows.OPEN_NETWORK
    assert number(data, found[3], "Q") == 0x3FF and found[3] % 8 == 0  # nothing of the desktop
    assert [rows(data, found[slot]) for slot in (4, 5, 6, 8)] == [["C:\\a", "C:\\ä b"], ["C:\\r"], ["C:\\a\\.git\\config"], ["C:\\"]]
    way = table(data, found[7])
    assert data[table(data, way[1])[0]] == 1 and told(data, way[2]) == "MXC-Loopback"


def test_without_a_network_nothing_speaks_of_one():
    data = windows.spec(writable=["C:\\a"], readable=[])
    found = table(data, 0)
    way = table(data, found[7])
    assert set(found) == {0, 3, 4, 7} and set(way) == {1} and data[table(data, way[1])[0]] == 0


# -- names and text --

@pytest.mark.parametrize("name, path", [("/c/work/a.py", "c:/work/a.py"), ("/d", "d:/"), ("src/a.py", "src/a.py"), (r"src\ä b.py", r"src\ä b.py"), ("../a", "../a"),
                                        ("C:/work", "C:/work"), (".git/config", ".git/config"), ("console.py", "console.py"), ("a.con", "a.con")])
def test_names_that_are_fine(name, path):
    assert windows.path_of(name) == path


@pytest.mark.parametrize("name", [r"\\server\share\a", "//server/share", r"\\?\C:\a", r"\\.\pipe\a", "C:a", "a.txt:hidden", "src/a.py::$DATA", "con", "src/NUL", "aux.py",
                                  "com1", "lpt¹.txt", "conin$", "nul .txt", "a.", "a ", "a./b", "what?", "a*", "a|b", "a\x07"])
def test_names_that_lead_elsewhere(name):
    with pytest.raises(ValueError):
        windows.path_of(name)


def test_text_in_any_character_set():
    assert windows.text("grün 你好\r\n".encode()) == "grün 你好\n"
    assert windows.text(b"gr\x81n\r\n" + "grün\r\n".encode()) == "grün\ngrün\n"  # Windows' own programs use the set of the console
    assert windows.text("naïve\r\n".encode("utf-16-le")) == "naïve\n" and windows.text(b"") == ""


def test_text_in_pieces():
    read, whole = windows.reader(), "grün 你好\n".encode()
    assert "".join(read(whole[i:i + 1]) for i in range(len(whole))) == "grün 你好\n"
    read = windows.reader()
    assert read(b"gr\xc3") == "gr" and read(b"\xbcn, gr\x81n").endswith("n, grün") and read("ü".encode()) == "ü"


def test_waiting_for_what_takes_time():
    gate, stopped = threading.Event(), []

    def slow(last):
        yield 1
        gate.wait(.1)
        yield 2
        last()

    def fail():
        raise OSError("gone")
    assert list(windows.waiting(slow(int), lambda: stopped.append("too early"))) == [1, 2] and not stopped
    items = windows.waiting(slow(fail))
    assert [next(items), next(items)] == [1, 2]
    with pytest.raises(OSError, match="gone"):
        next(items)
    items = windows.waiting(slow(lambda: gate.wait(10)), lambda: stopped.append(True))
    next(items)
    items.close()  # as Ctrl-C does it
    gate.set()
    assert stopped == [True]


def test_the_shell_of_the_user(monkeypatch):
    above = []
    monkeypatch.setattr(psutil.Process, "parents", lambda self: [SimpleNamespace(name=lambda p=p: Path(p).name, exe=lambda p=p: p) for p in above])
    above += ["C:/Tools/xeode.exe", "C:/Windows/System32/cmd.exe", "C:/Program Files/PowerShell/7/pwsh.exe"]
    assert windows.shell('echo "a b" & dir') == ('"C:/Windows/System32/cmd.exe" /d /s /c "echo "a b" & dir"', {})
    del above[1]
    args, env = windows.shell("Get-Date")
    assert args[0] == above[1] and "\nGet-Date\n" in args[-1] and not env
    above[:] = ["C:/Program Files/Git/usr/bin/bash.exe"]
    assert windows.shell("echo \"$HOME\" 'x'") == ([above[0], "-c", 'eval "$XEODE_RUN"'], {"XEODE_RUN": "echo \"$HOME\" 'x'"})
    above.clear()
    assert windows.shell("dir")[0][0].endswith("powershell.exe")


def test_where_xeode_cannot_work(monkeypatch):
    monkeypatch.setattr(windows, "git_programs", lambda: None)
    assert "winget install Git.Git" in cli.unfit_for_windows(PureWindowsPath("C:/work"), False)
    monkeypatch.setattr(windows, "git_programs", lambda: Path("C:/Git/ucrt64"))
    assert "in WSL" in cli.unfit_for_windows(PureWindowsPath(r"\\wsl.localhost\Ubuntu\home"), True)
    assert cli.unfit_for_windows(PureWindowsPath("C:/work"), True) == ""
    monkeypatch.setattr(sys, "stdin", None)
    monkeypatch.setenv("MSYSTEM", "UCRT64")
    assert "winpty xeode" in cli.unfit_for_windows(PureWindowsPath("C:/work"), False)
    monkeypatch.delenv("MSYSTEM")
    assert "-p" in cli.unfit_for_windows(PureWindowsPath("C:/work"), False)


# -- the sign-in in the Credential Manager --

class Ring:
    """An entry there holds 1,280 characters. left: how many more it takes before xeode is ended."""

    def __init__(self):
        self.kept, self.left, self.meanwhile = {}, 1000, None

    def get_password(self, service, user):
        if service.count(":") == 3 and (then := self.meanwhile):
            self.meanwhile = None
            then()
        return self.kept.get((service, user))

    def set_password(self, service, user, text):
        assert len(text) <= 1280
        self.left -= 1
        if self.left < 0:
            raise KeyboardInterrupt
        self.kept[service, user] = text

    def delete_password(self, service, user):
        del self.kept[service, user]


def test_a_sign_in_is_kept_in_parts():
    ring, long = Ring(), {"token": "ä" * 3000}
    store = VaultStore(ring)
    assert store.get("account:a") is None
    store.set("account:a", long)
    store.set("active", {"client_id": "a"})
    assert store.get("account:a") == long and store.get("active") == {"client_id": "a"} and len(ring.kept) > 12
    store.set("account:a", {"token": "short"})
    assert store.get("account:a") == {"token": "short"} and len(ring.kept) == 4  # for each of the two, one that says where, and one part
    for name in ("account:a", "active", "active"):
        store.delete(name)
    assert not ring.kept and store.get("active") is None


def test_a_sign_in_is_never_half_written():
    ring, old, new = Ring(), {"token": "old"}, {"token": "n" * 3000}
    store = VaultStore(ring)
    store.set("a", old)
    for left in range(4):  # three parts, and then the one that says where they are
        ring.left = left
        with pytest.raises(KeyboardInterrupt):
            store.set("a", new)
        assert store.get("a") == old
    ring.left = 1000
    store.set("a", new)
    assert store.get("a") == new and len(ring.kept) == 4


def test_a_sign_in_that_another_window_replaces():
    ring = Ring()
    store = VaultStore(ring)
    store.set("a", {"token": "o" * 3000})
    ring.meanwhile = lambda: store.set("a", {"token": "new"})
    assert store.get("a") == {"token": "new"}


def test_a_sign_in_that_cannot_be_kept(monkeypatch):
    def refuse(*_):
        raise OSError(1312, "A specified logon session does not exist")
    monkeypatch.setattr(Ring, "set_password", refuse)
    with pytest.raises(ValueError, match="logon session does not exist.*not one over SSH"):
        VaultStore(Ring()).set("a", {"token": "secret"})


# -- files --

def test_one_lock_at_a_time(tmp_path):
    with open(tmp_path / "lock", "a+b") as mine, open(tmp_path / "lock", "a+b") as other:
        assert config.lock(mine) and not config.lock(other)
        threading.Timer(.2, mine.close).start()
        assert config.lock(other, wait=True) and mine.closed


def test_what_is_removed(tmp_path):
    """A link goes without what it leads to, and git's own files are read-only."""
    top = tmp_path / "top"
    (top / "git/objects").mkdir(parents=True)
    (tmp_path / "mine").mkdir()
    for file in (top / "git/objects/a", top / "b", tmp_path / "mine/c"):
        file.write_text("1")
        file.chmod(0o444)
    link(top / "git/away", tmp_path / "mine")
    link(top / "l", tmp_path / "mine")
    for name in ("l", "b", "git", "nothing"):
        config.remove(top / name)
    assert not list(top.iterdir()) and (tmp_path / "mine/c").read_text() == "1"


@on_windows
def test_a_file_that_is_in_use_is_replaced_a_little_later(tmp_path):
    path = tmp_path / "f/a"
    path.parent.mkdir()
    path.write_text("old")
    path.chmod(0o444)
    file = open(path)
    threading.Timer(.3, file.close).start()
    config.write_atomic(path, b"new")
    assert path.read_text() == "new" and os.listdir(path.parent) == ["a"]


def test_a_file_that_is_replaced_again_and_again_can_be_read(tmp_path):
    path, found, end = tmp_path / "a", set(), time.monotonic() + 1
    config.write_atomic(path, b"0" * 5_000)

    def look():
        while time.monotonic() < end:
            found.add(len(config.read(path)))
    readers = [threading.Thread(target=look) for _ in range(2)]
    for reader in readers:
        reader.start()
    while time.monotonic() < end:
        config.write_atomic(path, b"0" * 5_000)
    for reader in readers:
        reader.join()
    assert found == {5_000} and os.listdir(tmp_path) == ["a"]


def test_settings_from_an_editor_of_windows(tmp_path, xeode_home):
    config.home()
    (xeode_home / "config.toml").write_bytes('\ufeff# mine\r\nmodel = "one"\r\neffort = "low"\r\n'.encode())
    read = config.Config.load()
    assert (read.model, read.effort) == ("one", "low")
    read.effort = "high"
    read.save("effort")
    assert (xeode_home / "config.toml").read_bytes() == b'# mine\nmodel = "one"\neffort = "high"\n'


def test_a_text_of_windows_stays_one(root):
    """The model never sees how lines end, or the mark at the start that some editors put there. Both have to be as before after a change."""
    (root / "a.txt").write_bytes("\ufeffone\r\ntwo\r\nthree\r\n".encode())
    agent, api = make(root, completed(call("read", path="a.txt")), completed(patch("*** Update File: a.txt\n one\n-two\n+2\n+2.5\n*** Add File: go.bat\n+@echo off\n+echo hi\n*** Add File: b.txt\n+x")),
                      completed(message("Done.")))
    agent.turn("go")
    assert "one\ntwo\nthree" in outputs(api.bodies[-1])[0]
    assert (root / "a.txt").read_bytes() == "\ufeffone\r\n2\r\n2.5\r\nthree\r\n".encode()
    assert (root / "go.bat").read_bytes() == b"@echo off\r\necho hi\r\n" and (root / "b.txt").read_bytes() == b"x\n"  # Windows misreads a .bat with other lines


@on_windows
def test_mentions_the_way_windows_writes_paths(root):
    (root / "src").mkdir()
    (root / "src/b.py").write_text("y = 1\n")
    agent, api = make(root, completed(message("ok")))
    agent.turn(rf"compare @src\b.py, @src\b.py#1-1 and @{root}\src\b.py")
    text = text_of(api.bodies[0]["input"][-1])
    assert "src/b.py" in text and "\\" not in text and "y = 1" in text


# -- where nothing can contain commands --

def test_each_command_needs_a_yes_where_nothing_contains_it(root, monkeypatch):
    monkeypatch.setattr(sandbox, "missing", lambda: "this Windows is too old")
    agent, api = make(root, completed(call("run", command="echo one")), completed(call("run", 2, command="echo two")), completed(message("Done.")), completed(patch("*** Add File: b.txt\n+x")), completed(message("Done.")))
    agent.turn("go")
    assert agent.ui.asked == ["Run WITHOUT A SANDBOX: echo one", "Run WITHOUT A SANDBOX: echo two"] and outputs(api.bodies[-1]) == ["one", "two"]
    assert [line for line in agent.ui.shown if "sandbox" in line] == ["Commands can't run in a sandbox here, so xeode asks before each one: this Windows is too old."]
    agent.check_path.write_text("echo three")
    agent.turn("and a file")
    assert agent.ui.asked[-1] == "Run WITHOUT A SANDBOX: echo three"  # the user's own check is a command too


def test_nothing_runs_uncontained_unless_somebody_allows_it(root, monkeypatch):
    """Auto mode is no yes to that, and plan mode couldn't keep its promise."""
    monkeypatch.setattr(sandbox, "missing", lambda: "this Windows is too old")
    agent, _ = make(root, ui=Terminal(auto=True, interactive=False))
    run = call("run", command="touch made", network=True)
    assert "nobody is here to allow commands" in agent.tools.call(run)
    agent.session.set(plan=True)
    assert "nothing could keep a command from changing files" in agent.tools.call(run)
    assert not (root / "made").exists()


# -- git's data, which commands can't change --

def test_what_of_git_is_closed(root):
    sh("git init -q inner && mkdir other && echo 'gitdir: ../inner/.git' > other/.git", root)
    own, inner = root / ".git", root / "inner/.git"
    names = lambda changing=False, making=False: {p.relative_to(root).as_posix() for p in git.Settings(root, own, True).closed(changing, making)[0]}
    parts = lambda place, *names: {f"{place}/{name}" for name in names}
    assert names() == parts(".git", "hooks", "commondir", "config", "config.worktree") | parts("inner/.git", "hooks", "commondir", "config", "config.worktree") | {"other/.git"}
    assert names(changing=True) == names() - parts(".git", "config", "config.worktree")  # git itself writes there, and check() looks at it afterwards
    assert names(changing=True, making=True) == parts(".git", "hooks", "commondir")
    assert git.Settings(root, own, True).closed(False, False)[1] == [own] and inner.is_dir()  # nobody may put another folder in its place
    (tmp := root / "plain").mkdir()
    settings = git.Settings(tmp, None, True)
    assert settings.closed(False, False) == ([tmp / ".git"], []) and settings.closed(True, True) == ([], [])  # only git init may make one


@on_windows
def test_looking_for_a_name(tmp_path):
    top = tmp_path / "top"
    deep = top / ("d" * 100) / ("e" * 100) / ("f" * 100)  # longer than a path usually may be
    os.makedirs(rf"\\?\{deep}\.GIT\.git")
    (top / "x/.git").mkdir(parents=True)
    (top / "y").mkdir()
    link(top / "y/away", top / "x")
    (top / "y/.git").write_text("gitdir: elsewhere")
    try:
        assert windows.look_for(".git", top) == sorted([deep / ".GIT", top / "x/.git", top / "y/.git"])
    finally:
        config.remove(Path(rf"\\?\{top}"))


@on_windows
def test_what_may_be_read_leaves_out_what_may_be_written(tmp_path):
    for name in ("tools/a", "tools/b/c", "tools/b/mine", "toolsbox"):
        (tmp_path / name).mkdir(parents=True)
    top, mine = str(tmp_path / "tools"), str(tmp_path / "TOOLS/b/mine")
    assert windows.within(mine, top) and windows.within(top, top) and not windows.within(top + "box", top)
    assert sorted(windows._around(top, [mine])) == [rf"{top}\a", rf"{top}\b\c"]
    assert windows._around(top, [str(tmp_path)]) == [] and windows._around(top, [top + "box"]) == [top]


@on_windows
def test_which_folders_commands_can_read(tmp_path, monkeypatch):
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    names = ["Documents/bin", "node/bin", "kit/plain", "AppData/Local/Programs", ".local/bin", "project/bin", "secret"]
    for name in names:
        (tmp_path / name).mkdir(parents=True)
    path = ";".join([".", "bin", "C:\\", str(tmp_path), str(tmp_path / "nothing"), *(str(tmp_path / name) for name in names if "secret" not in name)])
    found = windows.programs(path, [str(tmp_path / "project")], tmp_path / "project")
    assert sorted(Path(p).relative_to(tmp_path).as_posix() for p in found if windows.within(p, tmp_path)) == [".local/bin", "AppData/Local/Programs", "Documents/bin", "kit/plain", "node"]
    assert "C:\\" not in found and not any(windows.within(p, os.environ["SystemRoot"]) for p in found)
    for package in ("xeode", "xeode3d"):  # wherever they are
        assert any(windows.within(str(Path(importlib.util.find_spec(package).origin).parent), p) for p in found)


@on_windows
def test_windows_own_python_only_opens_a_shop(tmp_path):
    offer = tmp_path / "WindowsApps/python.exe"
    offer.parent.mkdir()
    offer.write_bytes(b"")
    assert windows.is_offer(str(offer)) and not windows.is_offer(sys.executable)


def test_pictures_without_the_tool_of_the_mac(tmp_path, monkeypatch):
    monkeypatch.setattr(images, "sys", SimpleNamespace(platform="win32"))
    turned, note = Image.Exif(), tmp_path / "note.png"
    turned[0x0112] = 6  # as a phone was held
    Image.new("RGB", (300, 90), "red").save(tmp_path / "wide.jpg", exif=turned)
    note.write_text("no picture")
    assert images.size(tmp_path / "wide.jpg") == 300 and images.size(note) == 0
    kind, data = images.load(tmp_path / "wide.jpg", 100)["image_url"].split(",")
    assert kind == "data:image/jpeg;base64" and Image.open(io.BytesIO(base64.b64decode(data))).size == (30, 100)


# -- programs --

def test_a_command_that_had_not_begun_starts_again(tmp_path):
    codes, starts = [windows.NOT_BEGUN, 0], []

    class Started:
        def __init__(self, code):
            self.returncode, self.stdout = code, io.BufferedReader(io.BytesIO(b"" if code else b"done\n"))

        def poll(self):
            return self.returncode

        def end(self):
            return True

        def close(self):
            pass
    toolbox, command = Toolbox.__new__(Toolbox), SimpleNamespace(start=lambda cwd, env: starts.append(cwd) or Started(codes[min(len(starts), len(codes)) - 1]))
    toolbox.root = tmp_path
    assert toolbox._watch(command, 5, {}, None) == ("done\n", "exit 0") and len(starts) == 2
    starts.clear()
    codes[1] = windows.NOT_BEGUN
    assert toolbox._watch(command, 5, {}, None)[1] == f"exit {windows.NOT_BEGUN}" and len(starts) == 3  # not for ever


@on_windows
def test_a_program_that_is_given_something(tmp_path):
    louder = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read().upper()); sys.stderr.write('aside')"
    with open(tmp_path / "errors", "wb") as errors:
        process = windows.Process([sys.executable, "-c", louder], tmp_path, dict(os.environ), talks=True, errors=errors)
    said = process.communicate(b"abc" * 100_000)[0]
    process.close()
    assert said == b"ABC" * 100_000 and process.returncode == 0 and (tmp_path / "errors").read_text() == "aside"


def test_a_script_gets_its_arguments_through_cmd():
    plain = [r"C:\Program Files\x.exe", "a b", 'say "hi"', "c\\"]
    assert windows.line(plain) == subprocess.list2cmdline(plain)
    said = windows.line([r"C:\node js\npx.cmd", "-y", "@a/b@1", "a & b", "%PATH%", 'q"x', "end\\"])
    assert said.endswith(r'cmd.exe" /e:ON /v:OFF /d /c ""C:\node js\npx.cmd" "-y" "@a/b@1" "a & b" "%%cd:~,%PATH%%cd:~,%" "q""x" "end\\""')
    with pytest.raises(ValueError, match="line breaks"):
        windows.line(["x.CMD", "a\nb"])


@on_windows
@pytest.mark.parametrize("ending", ["py", "cmd"])
def test_a_program_gets_exactly_the_arguments_it_was_given(tmp_path, ending):
    (tmp_path / "show.py").write_text("import json, sys; print(json.dumps(sys.argv[1:]))")
    (tmp_path / "show.cmd").write_text(f'@"{sys.executable}" "%~dp0show.py" %*\n')
    given = ["-y", "a b", "", 'say "hi"', "50%", "%PATH%", "%CD%", "!PATH!", "a&b|c>d<e^f", "end\\", 'end\\"', "(x)", "a,b;c=d", "ü ☀", "*.py", "'"]
    process = windows.Process(windows.line([*([sys.executable, str(tmp_path / "show.py")] if ending == "py" else [str(tmp_path / "show.cmd")]), *given]), tmp_path, dict(os.environ))
    said = process.stdout.read()
    process.wait(20)
    process.close()
    assert json.loads(said) == given


@on_windows
def test_a_folder_that_is_held(tmp_path):
    held = tmp_path / "held"
    held.mkdir()
    process = windows.Process([sys.executable, "-c", "import time; time.sleep(30)"], tmp_path, dict(os.environ), held=[held, tmp_path / "nothing"])
    with pytest.raises(PermissionError):
        held.rename(tmp_path / "moved")
    (held / "a").write_text("1")  # in there, all goes on
    with pytest.raises(subprocess.TimeoutExpired):
        process.wait(.1)
    assert process.poll() is None and process.end() and process.returncode == 1
    process.close()
    held.rename(tmp_path / "moved")


@on_windows
def test_a_program_that_is_not_there(tmp_path):
    with pytest.raises(FileNotFoundError):
        windows.Process(["not-there.exe"], tmp_path, dict(os.environ))


@pc
def test_a_contained_program_knows_it(tmp_path):
    source, code = Path(windows.__file__).parents[1], windows.NOT_BEGUN
    ask = f"import sys; sys.path.insert(0, {str(source)!r}); from xeode import windows; print(windows.contained(), windows.desktop())"
    may = windows.spec(writable=[str(tmp_path)], readable=[sys.prefix, sys.base_prefix, str(source / "xeode")])
    while code == windows.NOT_BEGUN:
        process = windows.Process([sys.executable, "-c", ask], tmp_path, dict(os.environ), windows.Containment(may))
        said, code = process.stdout.read(), process.wait(20)
        process.close()
    assert said.split() == [b"True", b"True"] and windows.desktop() and not windows.contained()


@on_windows
def test_logins_are_only_for_who_knows_the_key(tmp_path, monkeypatch):
    """The command asks at a port of this computer, where other programs can ask too."""
    monkeypatch.setattr(git, "login", lambda host, path="": ("me", "hunter22"))
    with git.Lender("git push https://example.com/a", tmp_path) as lender:
        def ask(key):
            with socket.create_connection(lender.server.getsockname(), 5) as line:
                line.sendall(f"{key}\nprotocol=https\nhost=example.com\n\n".encode())
                return b"".join(iter(lambda: line.recv(100), b""))
        assert b"hunter22" in ask(lender.key) and ask("0" * 32) == ask("") == ask("protocol=https") == b""
        with pytest.raises(OSError), socket.socket() as other:  # and no other program can stand in for it
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            other.bind(lender.server.getsockname())
