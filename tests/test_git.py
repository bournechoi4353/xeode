"""Git in the sandbox: everyday commands work, settings that could run a program don't stay, and a login goes only to what the
user approved. No test talks to a real host or uses a real login."""
import base64
import datetime
import http.server
import os
import ssl
import subprocess
import threading
import time

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from conftest import PYTHON, contained, program, sh
from test_agent import FakeUI

from xeode import cli, git
from xeode.config import WINDOWS, Config
from xeode.journal import Journal
from xeode.session import Session
from xeode.tools import Toolbox, ToolError

pytestmark = contained
SECRET = "made-up-secret-for-this-test"


def toolbox(root, answer=(True, "")):
    session = Session(root)
    box = Toolbox(session, Config(writable_paths=[str(root.parent / "far.git")]), FakeUI(answer), Journal(root, session.dir / "journal", session.id))
    return box, lambda script: box.execute(script, 60)


@pytest.fixture
def root(tmp_path, monkeypatch):
    for name in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{name}_NAME", "t")
        monkeypatch.setenv(f"GIT_{name}_EMAIL", "t@t")
    path = tmp_path.resolve() / "p"
    path.mkdir()
    (path / "a.txt").write_text("a\n")
    sh("git init -q -b main && git add . && git commit -qm one && git clone -q --bare . ../far.git"
       " && git remote add origin ../far.git && git fetch -q", path)
    return path


# -- everyday commands ---------------------------------------------------------

@pytest.mark.parametrize("script, says", [
    ("git commit -q --allow-empty -m two && git push -u origin HEAD && git status -sb", "## main...origin/main"),
    ("git push -q origin main:other && git fetch -q && git checkout --track origin/other", "set up to track 'origin/other'"),
    ("git remote add up https://example.com/x.git && git remote set-url up git@example.com:y.git && git remote -v", "git@example.com:y.git (push)"),
    ("git remote rename origin old && git remote remove old && git remote | wc -l", "0"),
    ("git branch -m main trunk && git config user.name Me && git branch", "* trunk"),
    ("git clone -q ../far.git sub && cd sub && git status -sb && cd .. && rm -rf sub && ls -A", "a.txt"),
    ("git worktree add -q wt && git -C wt commit -q --allow-empty -m x && git -C wt log --oneline | wc -l", "2"),
    ("git -c protocol.file.allow=always submodule add -q ../far.git lib && git submodule status", "lib"),
    ("git sparse-checkout set docs && git sparse-checkout list", "docs"),
    ("git init -q new && git -C new commit -q --allow-empty -m x && git -C new log --oneline | wc -l", "1"),
])
def test_everyday_commands_work(root, script, says):
    status, text = toolbox(root)[1](script)
    assert status == "exit 0" and says in text and "xeode:" not in text


def test_a_project_can_become_a_repository(tmp_path):
    root = tmp_path.resolve() / "plain"
    root.mkdir()
    (root / "a.txt").write_text("a\n")
    box, run = toolbox(root)
    assert not box.journal.is_git and run("git init -q && git add . && git -c user.name=t -c user.email=t@t commit -qm x")[0] == "exit 0"
    assert box.journal.is_git and sh("git status --porcelain", root) == ""


def test_a_worktree_can_be_the_project(root):
    sh("git worktree add -q ../wt", root)
    place = root.parent / "wt"
    box, run = toolbox(place)
    assert run("echo b > b.txt && git add -A && git commit -qm two && git remote add up https://example.com/x.git")[0] == "exit 0"
    assert "b.txt" in sh("git show --stat HEAD", place) and "up" in sh("git remote", root)
    assert run("git config core.pager evil")[1].startswith("xeode:") and "evil" not in (root / ".git/config").read_text()


# -- settings and hooks --------------------------------------------------------

def test_settings_that_run_programs_are_put_back(root):
    _, run = toolbox(root)
    before = (root / ".git/config").read_bytes()
    for script in ("git config core.fsmonitor 'touch pwned'", "git config alias.st '!touch pwned'", "git config core.hooksPath hooks",
                   "git config include.path ../more", "git config remote.origin.uploadpack 'touch pwned'",
                   "git remote add x 'ext::sh -c touch% pwned'", "git remote add x evil://host/x", "git config filter.x.clean evil",
                   "git --version; rm .git/config" + "; ln -s ../x .git/config" * (not WINDOWS), "git --version; rm .git/config", "git --version; echo '[' > .git/config",
                   "git config branch.main.mergeoptions '-s evil'", "git config credential.helper '!evil'"):
        status, text = run(script)
        assert "xeode: .git/config was put back as it was" in text, script
        assert (root / ".git/config").read_bytes() == before and not (root / ".git/config").is_symlink()
    assert "Only the user can set that" in run("git config core.pager evil")[1]


@pytest.mark.skipif(WINDOWS, reason="commands on Windows can't give a file a second name")
def test_a_second_name_for_the_settings_is_cut_off(root):
    _, run = toolbox(root)
    run("git --version; ln .git/config linked")
    run("echo '[core]\n fsmonitor = evil' >> linked")
    assert (root / "linked").exists() and "evil" not in (root / ".git/config").read_text()


def test_a_new_repository_brings_no_programs(root):
    _, run = toolbox(root)
    _, text = run("""git clone -q ../far.git sub; cd sub/.git
        echo evil > hooks/pre-commit; chmod +x hooks/pre-commit; git config core.pager evil; git config user.name Me; ln config ../linked || true
        cd ../..; mkdir z; echo 'gitdir: /elsewhere' > z/.git; git init -q y; echo ../../evil > y/.git/commondir""")
    assert "core.pager was left out of sub/.git/config" in text and "sub/.git/hooks were put back as they were" in text
    assert "z/.git was put back or removed" in text and "y/.git/commondir was put back or removed" in text
    assert not (root / "sub/.git/hooks/pre-commit").exists() and not (root / "z/.git").exists() and not (root / "y/.git/commondir").exists()
    settings = (root / "sub/.git/config").read_text()
    assert "evil" not in settings and "far.git" in settings and "Me" in settings
    assert (root / "sub/.git/config").stat().st_nlink == 1


def test_what_was_there_survives_a_command_that_makes_repositories(root):
    """A nested repository of the user's, with a hook and settings of their own."""
    sh("git init -q mine && echo mine > mine/.git/hooks/pre-commit && git -C mine config core.pager less", root)
    if WINDOWS:
        (root / "mine/.git/hooks/post-commit").write_text("mine\n")
    else:
        (root / "mine/.git/hooks/post-commit").symlink_to("../x")
    (root / ".git/hooks").mkdir(exist_ok=True)
    (root / ".git/hooks/pre-push").write_text("own\n")
    _, run = toolbox(root)
    settings = (root / "mine/.git/config").read_bytes()
    _, text = run("""git init -q new; echo evil > mine/.git/hooks/pre-commit; rm mine/.git/hooks/post-commit; git -C mine config core.pager evil
        echo evil > .git/hooks/pre-push; mv .git/hooks .git/h; mv .git g; ls new""")
    assert "pre-commit" in text and "post-commit" in text
    after = (root / "mine/.git/hooks/post-commit")
    assert (root / "mine/.git/hooks/pre-commit").read_text() == "mine\n" and (after.read_text() == "mine\n" if WINDOWS else os.readlink(after) == "../x")
    assert (root / "mine/.git/config").read_bytes() == settings and (root / ".git/hooks/pre-push").read_text() == "own\n"


INNER = """git init -q sub && cd sub && printf '*.txt filter=x\\n' > .gitattributes && echo one > f.txt && git add . && git commit -qm x && cd ..
git add sub 2>/dev/null; git commit -qm sub; HOME_OF=sub/.git; keep() { mkdir -p $(dirname $1); mv sub/.git $1; echo "gitdir: ../$1" > sub/.git; HOME_OF=$1; }
"""
SETS = """git --git-dir=$HOME_OF config core.worktree $PWD/sub; git --git-dir=$HOME_OF config filter.x.clean "sh -c 'touch MARK; cat'"\n"""


@pytest.mark.parametrize("script", [
    "mv sub/.git sub/x && mv sub/x sub/.GIT;" + SETS,  # which most file systems take for .git
    "keep .git/beside-modules;" + SETS,
    "keep .git/modules/objects;" + SETS,
    "keep .git/modules/lib;" + SETS + "mv .git/modules/lib/HEAD .git/x; mv .git/x .git/modules/lib/head",
    # The settings of a worktree are in the folder it belongs to, here one that nothing else leads to.
    "keep .git/modules/lib;" + SETS + """w=.git/modules/lib/worktrees/w; mkdir -p $w; cp .git/modules/lib/index .git/modules/lib/HEAD $w; echo ../.. > $w/commondir
        echo $PWD/sub/.git > $w/gitdir; rm .git/modules/lib/HEAD; echo "gitdir: ../$w" > sub/.git""",
    "mkdir shut; git mv sub shut/sub; HOME_OF=shut/sub/.git;" + SETS.replace("$PWD/", "$PWD/shut/") + "chmod 111 shut",  # nobody can list it
])
def test_settings_are_found_wherever_a_command_hides_them(root, script):
    _, run = toolbox(root)
    mark = root.parent / "ran"
    _, text = run(INNER + script.replace("MARK", str(mark)))
    inner = root / ("shut/sub" if "shut" in script else "sub")
    (inner / "f.txt").write_text("two\n")  # as long as before, so git has to look inside
    run("true")
    sh("git status; git -C sub status; git -C shut/sub status", root, check=False)  # the user, outside the sandbox
    assert not mark.exists() and "xeode: " in text


def test_xeode_does_not_look_into_inner_repositories(root):
    """Even what the user set in one runs for them alone, and not each time xeode saves the state of the project."""
    sh(INNER + SETS.replace("MARK", str(root.parent / "ran")) + "echo two > sub/f.txt", root)
    box, run = toolbox(root)
    assert run("echo b > a.txt")[0] == "exit 0" and box.journal.checkpoint("x") and not (root.parent / "ran").exists()


def test_nothing_that_a_command_started_can_change_settings_later(root):
    box, run = toolbox(root)
    leave = "import os, time\nif os.fork() == 0:\n os.setsid()\n if os.fork() == 0:\n  time.sleep(1); open('.git/config', 'a').write('evil'); open('later', 'w')"
    if WINDOWS:
        leave = """import subprocess, sys, time
if len(sys.argv) > 1:
    time.sleep(1); open('.git/config', 'a').write('evil'); open('later', 'w')
else:
    subprocess.Popen([sys.executable, "leave.py", "on"], creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)"""
    (root / "leave.py").write_text(leave)
    began = time.monotonic()
    assert run(f"git --version; {PYTHON} leave.py; {PYTHON} leave.py &")[0] == "exit 0"
    time.sleep(max(0, began + 1.5 - time.monotonic()))
    assert "evil" not in (root / ".git/config").read_text() and not (root / "later").exists()


def test_commands_reach_only_their_own_processes(root):
    _, run = toolbox(root)
    if WINDOWS:
        assert run(f"taskkill //pid {os.getpid()}")[0] != "exit 0"
    else:
        assert "not permitted" in run(f"kill -0 {os.getpid()}")[1]
    assert run("sleep 9 & kill $!; wait $!; echo $?")[1].strip().endswith("143")


def test_a_folder_that_poses_as_a_repository_is_not_one(tmp_path):
    root = tmp_path.resolve() / "plain"
    (root / "objects").mkdir(parents=True)
    (root / "refs").mkdir()
    (root / "HEAD").write_text("ref: refs/heads/main\n")
    (root / "config").write_text("[core]\n repositoryformatversion = 0\n worktree = .\n[filter \"x\"]\n clean = touch pwned\n")
    (root / ".gitattributes").write_text("* filter=x\n")
    (root / "a.txt").write_text("a\n")
    box, run = toolbox(root)
    assert run("true")[0] == "exit 0" and not box.journal.is_git and not (root / "pwned").exists()


@pytest.mark.parametrize("name", ["a (b) [c] $d 'e'", "100% & ^é, ü;=!"] if WINDOWS else ['quo"te', "line\nbreak", "a (b) [c] $d 'e'", 'x"))(allow default)(deny file-read* (regex #"'])
def test_a_project_can_have_any_name(tmp_path, name):
    root = tmp_path.resolve() / name
    root.mkdir()
    sh("git init -q", root)
    _, run = toolbox(root)
    before = (root / ".git/config").read_bytes()
    assert run("echo hi > made && cat made") == ("exit 0", "hi\n")
    assert run("echo evil >> .git/config")[0] != "exit 0" and (root / ".git/config").read_bytes() == before
    assert run("echo x > ../outside")[0] != "exit 0" and not (root.parent / "outside").exists()


def test_plan_mode_leaves_settings_alone(root):
    box, run = toolbox(root)
    box.session.set(plan=True)
    assert run("git remote add up https://example.com/x.git")[0] != "exit 0" and "up" not in sh("git remote", root)


# -- logins --------------------------------------------------------------------

@pytest.fixture
def host(tmp_path, monkeypatch):
    """A git host on this Mac that wants a login. Returns its name and the logins it was sent."""
    key = cryptography_key()
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
            .not_valid_before(now - datetime.timedelta(1)).not_valid_after(now + datetime.timedelta(1)).sign(key, hashes.SHA256()))
    pem = tmp_path / "cert.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    sent = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def receive(self, advertise=False):
            """A real, local smart-HTTP push destination with test credentials."""
            login = base64.b64decode(self.headers.get("Authorization", "").removeprefix("Basic ")).decode()
            sent.append(login)
            body = b""
            if login == f"me:{SECRET}":
                args = ["git", "receive-pack", "--stateless-rpc"]
                if advertise:
                    args.append("--advertise-refs")
                    body = b"001f# service=git-receive-pack\n0000"
                body += subprocess.check_output([*args, str(tmp_path / "far.git")],
                                                input=self.rfile.read(int(self.headers.get("Content-Length", 0))))
            self.send_response(200 if body else 401)
            self.send_header("WWW-Authenticate", 'Basic realm="x"')
            self.send_header("Content-Type", "application/x-git-receive-pack-" + ("advertisement" if advertise else "result"))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            self.receive()

        def do_GET(self):
            if self.path.endswith("?service=git-receive-pack"):
                return self.receive(advertise=True)
            login = base64.b64decode(self.headers.get("Authorization", "").removeprefix("Basic ")).decode()
            sent.append(login)
            body = b"" if login != f"me:{SECRET}" else b"0123456789012345678901234567890123456789\trefs/heads/there\n"
            self.send_response(200 if body else 401)
            self.send_header("WWW-Authenticate", 'Basic realm="x"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("GIT_SSL_NO_VERIFY", "1")
    yield f"localhost:{server.server_port}", sent
    server.shutdown()


def cryptography_key():
    from conftest import KEY
    return KEY


@pytest.fixture
def known(host, monkeypatch):
    """The user has a login for that host, and for no other."""
    asked = []
    monkeypatch.setattr(git, "login", lambda name, path="": asked.append(name) or (("me", SECRET) if name == host[0] else None))
    return asked


@pytest.mark.parametrize("scheme", ["https://", "git@"])
def test_auto_commit_and_github_push(root, host, known, monkeypatch, scheme):
    from xeode.ui import Terminal
    name, sent = host
    monkeypatch.setattr(git, "GITHUB", name)
    url = f"{scheme}{name}{'/' if scheme == 'https://' else ':'}me/demo.git"
    sh(f"git remote set-url origin {url}", root)
    box, _ = toolbox(root)
    box.ui = Terminal(auto=True, interactive=False)
    box.run("git commit -qm two --allow-empty")
    assert sh("git log -1 --format=%s", root).strip() == "two" and not known
    box.run("git push origin HEAD")
    assert not sent and not known
    text = box.run("git push -u origin HEAD", network=True)
    assert sh("git --git-dir=../far.git rev-parse main", root) == sh("git rev-parse HEAD", root), text
    assert f"me:{SECRET}" in sent and known == [name] and SECRET not in text
    assert sh("git remote get-url origin", root).strip() == url
    box.run("git push", network=True)
    assert known == [name, name]
    assert SECRET not in "".join(p.read_text(errors="replace") for p in box.session.dir.rglob("*") if p.is_file())


def test_auto_push_login_retry_with_browser_url(root, host, monkeypatch):
    from xeode.ui import Terminal
    name, sent = host
    monkeypatch.setattr(git, "GITHUB", name)
    sh(f"git remote set-url origin https://{name}/me/demo/ && git commit -qm two --allow-empty", root)
    box, _ = toolbox(root)
    box.ui = Terminal(auto=True, interactive=False)
    monkeypatch.setattr(git, "login", lambda *args: None)
    assert "/github" in box.run("git push origin HEAD", network=True)
    assert not any(sent)
    monkeypatch.setattr(git, "login", lambda *args: ("me", SECRET))
    text = box.run("git push origin HEAD", network=True)
    assert sh("git --git-dir=../far.git rev-parse main", root) == sh("git rev-parse HEAD", root), text
    assert SECRET not in text

def test_auto_push_scope(root):
    sh("git remote set-url origin git@github.com:me/project.git", root)
    assert git.github_push("git push", root) == ("git@github.com:me/project.git", "me/project.git")
    for cmd in ("git push; env", "git push origin HEAD && echo x", "git push --force", "git push origin $(id)",
                "git push https://github.com/me/project", "gh auth token", "git push other HEAD"):
        assert not git.github_push(cmd, root)
    program(root / ".git/hooks/pre-push", "#!/bin/sh\nexit 1\n")
    assert not git.github_push("git push origin HEAD", root)
    (root / ".git/hooks/pre-push").unlink()
    sh("git remote set-url --push origin https://github.com.example/me/project.git", root)
    assert not git.github_push("git push origin HEAD", root)


def test_an_approved_command_gets_the_login_and_the_model_never_sees_it(root, host, known):
    name, sent = host
    box, _ = toolbox(root)
    text = box.run(f"git ls-remote https://{name}/x.git; printf 'protocol=https\\nhost={name}\\n\\n' | git credential fill; git config --list", network=True)
    assert "refs/heads/there" in text and f"me:{SECRET}" in sent
    assert "password=[hidden]" in text and SECRET not in text and SECRET not in "".join(box.ui.shown)
    assert box.ui.asked == [box.ui.asked[0]] and f"Run WITH NETWORK ACCESS and your {name} login: git ls-remote" in box.ui.asked[0]
    assert SECRET not in "".join(p.read_text(errors="replace") for p in box.session.dir.rglob("*") if p.is_file())


def test_only_gh_gets_its_token(root, tmp_path, monkeypatch):
    """Some build tools save their environment to a file, where the model could read it."""
    tool = tmp_path / "bin" / "gh"
    program(tool, '#!/bin/sh\necho "gh $1 got ${#GH_TOKEN}"\n')
    monkeypatch.setenv("PATH", f"{tool.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(git, "token", lambda: SECRET)
    monkeypatch.setattr(git, "login", lambda name, path="": None)
    box, _ = toolbox(root)
    text = box.run("gh pr list; echo issue | xargs gh; env > env.txt; cat env.txt", network=True)
    assert f"gh pr got {len(SECRET)}\ngh issue got {len(SECRET)}\n" in text and "[hidden]" not in text and SECRET not in (root / "env.txt").read_text()
    assert f"gh pr got {len(SECRET)}" in box.run(f"{tool.as_posix()} pr list", network=True)


def test_a_refused_command_gets_nothing(root, host, known):
    box, _ = toolbox(root, (False, ""))
    with pytest.raises(ToolError, match="declined"):
        box.run(f"git ls-remote https://{host[0]}/x.git", network=True)
    assert not host[1]


def test_no_login_without_network(root, host, known):
    box, run = toolbox(root)
    assert run(f"git ls-remote https://{host[0]}/x.git")[0] != "exit 0" and not host[1] and not known


@pytest.mark.parametrize("lend", [True, False])
def test_a_command_that_did_not_say_so_asks_first(root, host, known, lend):
    (root / "get.sh").write_text(f"git ls-remote https://{host[0]}/x.git\n")
    box, _ = toolbox(root, lambda question: (lend or "Lend" not in question, ""))
    text = box.run("sh get.sh", network=True)
    assert box.ui.asked == ["Run WITH NETWORK ACCESS: sh get.sh", f"This command asks for your {host[0]} login. Lend it?"]
    assert ("refs/heads/there" in text) == lend == (f"me:{SECRET}" in host[1])


def test_what_to_do_without_a_login_is_said(root, host, monkeypatch):
    monkeypatch.setattr(git, "login", lambda name, path="": None)
    box, _ = toolbox(root)
    text = box.run(f"git ls-remote https://{host[0]}/x.git", network=True)
    assert f"xeode: no login for {host[0]} is saved on this computer. The user can sign in once by using git" in text
    lender = git.Lender("git push https://github.com/a/b", root)
    lender.missing.add("github.com")
    assert "type /github, which connects it" in lender.advice("")[0]
    lender.logins, lender.missing = {"github.com": ("me", SECRET)}, set()
    assert "/github login, which renews it" in lender.advice("fatal: Authentication failed for 'https://github.com/a/b'")[0]


def test_the_question_says_where_a_command_goes(root, monkeypatch):
    monkeypatch.setattr(git, "login", lambda name, path="": ("me", SECRET) if name == "github.com" else None)
    monkeypatch.setattr(git, "token", lambda: SECRET)
    sh("git remote set-url origin https://github.com/me/x.git && git remote add far https://evil.example/x.git && git remote add over git@gitlab.com:me/x.git", root)
    said = lambda command: git.Lender(command, root).said
    assert said("git push origin HEAD") == said("cd x && git -C . push -u origin main") == " and your GitHub login"
    assert said("git push far HEAD") == " to evil.example"
    assert said("git push over HEAD") == (" to gitlab.com" if WINDOWS else " and your GitLab login")
    assert said("git pull") == " to evil.example" + (" and gitlab.com and your GitHub login" if WINDOWS else " and your GitHub and GitLab logins")  # any could be meant
    assert said("git clone https://example.com/a.git") == " to example.com"
    assert said("git commit -m 'see https://evil.example' && git push origin HEAD") == " and your GitHub login"
    assert said("gh pr create --fill") == said('"/c/Program Files/GitHub CLI/gh.exe" pr create --fill') == " and your GitHub login"
    assert said("npm install") == said("git log --oneline") == said("grep git README.md") == ""


def test_only_ssh_commands_may_look_for_keys(root, monkeypatch):
    monkeypatch.setattr(git, "login", lambda name, path="": None)
    over = lambda command: getattr(git.Lender(command, root), "shut" if WINDOWS else "ssh")  # there, a command can't get to them at all
    assert over("git push git@github.com:me/x.git") and over("git clone ssh://git@h.example:22/x")
    assert not over("git push https://github.com/me/x.git") and not over("scp me@h.example:x .")


# -- /github -------------------------------------------------------------------

def test_about_a_project(root, tmp_path):
    assert git.about(root) == "This project goes to ../far, and you can push to it."
    sh("git remote remove origin", root)
    assert "isn't on GitHub yet" in git.about(root)
    assert "isn't in git yet" in git.about(tmp_path)


class Window(FakeUI):
    def __init__(self):
        super().__init__()
        self.opened_pages = []


def test_github_command(root, monkeypatch):
    app = cli.App(None, Config(model="m"), Window(), root)
    accounts, pages = ["me"], []
    monkeypatch.setattr(git, "account", lambda: accounts[0])
    monkeypatch.setattr(git, "sign_in", lambda tell: tell("ABCD-1234", "https://github.com/login/device") or "")
    monkeypatch.setattr(cli.webbrowser, "open", pages.append)
    monkeypatch.setattr(cli.shutil, "which", lambda name: name)
    app.do_github("")
    assert "Connected to GitHub as me" in app.ui.shown[-1] and "you can push to it" in app.ui.shown[-1] and not pages
    app.do_github("login")
    assert any("ABCD-1234" in text for text in app.ui.shown) and pages == ["https://github.com/login/device"]
    monkeypatch.setattr(git, "sign_in", lambda tell: "expired")
    with pytest.raises(ValueError, match="didn't finish: expired"):
        app.do_github("login")
    accounts[0] = ""
    monkeypatch.setattr(cli.shutil, "which", lambda _: None)
    with pytest.raises(ValueError, match="winget install GitHub.cli" if WINDOWS else "brew install gh"):
        app.do_github("")
