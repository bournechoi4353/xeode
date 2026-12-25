"""Which MCP servers xeode may use, and what they get to see.

They are listed in xeode's own folder: in mcp.json for all projects, and in one like it for each project. What a project's .mcp.json names is only an
offer, because it came with the project: the user has to take it over first. Servers run outside the sandbox, so nothing that a command can change may
decide what is started, unless the user says yes to that each time.
"""
from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import stat
import threading
from collections.abc import Callable, Iterable
from pathlib import Path

import httpx

from . import oauth, sandbox
from .auth import AuthError
from .config import WINDOWS, home, load_state, lock, read, save_state, write_atomic
from .credentials import CredentialStore
from .mcp import Connection, McpError, Program, Refused, Web, is_here
from .output import visible
from .session import is_tmp, project_dir

NAME = re.compile(r"\w[\w.-]{0,63}", re.A)
ACTIONS = ("add", "remove", "on", "off", "allow", "ask", "login", "logout")  # words after /mcp, so no names
OWN = ("disabled", "allow", "start", "from", "login")  # what xeode itself notes about a server. from: the mark() of the offer it was taken from
OFFER = ".mcp.json"
VARIABLE = re.compile(r"\$\{(xeode:|env:)?([\w.-]+)(?::-([^}]*))?\}")  # env: is how some other programs write the user's own
PLACES = ("CLAUDE_PROJECT_DIR", "workspaceFolder", "workspaceFolderBasename", "userHome", "pathSeparator")  # what other programs fill in by themselves
ASKED = re.compile(r"\$\{(?:input|prompt):[^}]*\}")  # and what they ask the user for
SET = re.compile(r"([A-Za-z_]\w*)=(.*)", re.S)  # a variable before a command
NEEDED = {"PATH", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TMPDIR", "TEMP", "TMP"}  # variables that programs can't do without, wherever they lead
STORE = "the Credential Manager" if WINDOWS else "your Keychain"
NO_COMMANDS = "xeode runs no command to fill in {}. Put there what it gives, or a variable that has it."
MAX_FILE = 1_000_000

# How keys look. A long run of letters and digits counts too, unless it is part of a path, or says which commit, image or database something is.
_RUN, _UUID = r"(?=[A-Za-z]*\d)(?=\d*[A-Za-z])[A-Za-z\d]{24,}", r"[\dA-Fa-f]{8}(?:-[\dA-Fa-f]{4}){3}-[\dA-Fa-f]{12}"
RUN = re.compile(rf"(?<![A-Za-z\d@#:/\\]){_RUN}")
DASHED = re.compile(r"(?<![\w@#:/\\.+-])[\w-]{22,}(?![\w-])", re.A)
IN_PATH = re.compile(rf"{_RUN}|{_UUID}")  # a part of an address that often stands for a login
KEY = re.compile(r"(?:\bsk-|\bgh[oprsu]_|\bgithub_pat_|\bglpat-|\bxox[a-z]-|\bya29\.|\bAIza|\bAKIA|\beyJ|\b(?:Bearer|Basic) )\S{8}|(?<!\d)\d{8,10}:AA[\w-]{30}"
                 rf"|://[^/\s:@$]*:[^/\s@$]+@|://(?:(?!://)[^\s?#])*/(?:{_RUN}|{_UUID})(?![^/?#\s])")
# The first part of an address may have a login in it. Other than on the web, people write a password there with a / or a # in it.
ADDRESS = re.compile(r"((?:[\w+.-]+:)*(?:(?!https?:)[\w+.-]+://[^/\s:@]*:[^\s@]+@|[\w+.-]+://)[^/?#]*)(.*)", re.S)
SCHEME = re.compile(r"(?:[A-Za-z][\w-]*[\s=:]+)*\W*")  # what stands before a key without being a part of it, as in Bearer ${TOKEN}
PATH = re.compile(r"(?:~|\.{0,2}|[A-Za-z]:)[\\/]")
# And what they are called. Some words settle it. Others are in many names, so there the value has to look like a key as well.
KEY_NAME = re.compile(r"SECRET|PASSWORD|PASSWD|PASSPHRASE|CREDENTIAL|COOKIE|AUTHORIZATION|TOKEN(?!S|IZ)|(?:API|ACCESS|PRIVATE|SIGNING)_?KEY|(?:^|_)PASS(?:$|_)|_PWD$", re.I)
PERHAPS = re.compile(r"(?:^|_)(?:KEYS?|TOKENS|AUTH|BEARER|PAT|JWT|DSN)(?:$|_)", re.I)
ABOUT_KEYS = re.compile(r"_(?:FILE|PATH|DIR|URL|URI|TYPE|HEADER|NAME|ID|ENDPOINT|HOST|PORT|LIMIT|METHOD|MODE|PROVIDER|DOMAIN|SCOPES?)$", re.I)  # as AUTHORIZATION_URL
LONG = re.compile(r"(?<!SESSION)_(?:ID|NAME|HOST|URL|URI|ENDPOINT)$", re.I)  # where a long run says nothing


def _drawn(text: str) -> bool:
    """Whether a text has something in it that was drawn at random: a run as above, or a longer word with - and _ that keeps changing between small letters,
    large ones and digits."""
    for word in DASHED.findall(text):
        kinds = re.findall(r"[a-z]+|[A-Z]+|\d+", plain := re.sub(r"[-_]", "", word))
        if len(kinds) > 0.35 * len(plain) and sum(kind.isdigit() for kind in kinds) > 1 and re.search(r"[a-z]", plain) and re.search(r"[A-Z]", plain):
            return True
    return bool(RUN.search(text))


def _split_name(name: str) -> str:
    return re.sub(r"(?<=[a-z\d])(?=[A-Z])|[^A-Za-z\d]+", "_", name)


def named_key(name: str, value: str) -> bool:
    """Whether the name of a value says that it is a key."""
    name = _split_name(name)
    if not value or ABOUT_KEYS.search(name) or PATH.match(value) and "CREDENTIAL" in name.upper():
        return False
    return bool(KEY_NAME.search(name) or PERHAPS.search(name) and re.search(r"\d", value) and len(value) >= 8)


def _looks(name: str, value: str) -> bool:
    return bool(KEY.search(value) or _drawn(value) and not PATH.match(value) and not LONG.search(_split_name(name)))


def is_key(name: str, value: str) -> bool:
    """Whether a value is a key, a password or the like, as far as it and its name tell."""
    return _looks(name, value) or named_key(name, value)


def keys_in(name: str, value: str) -> list[str]:
    """The keys that the value of a variable has in it. That may be all of it, or a part, as in an address."""
    return [*split({"env": {name: value}})[1].values()]


def _now(text: str, other: str = "") -> str:
    """A text with what its variables hold at this moment. other: what to take for one that isn't set."""
    return VARIABLE.sub(lambda match: match[1] != "xeode:" and os.environ.get(match[2]) or match[3] or other, text)


def _parted(text: str) -> list[str]:
    """A command that has its arguments in the same text, as for a shell. A path may have blanks too, so what is there decides: the longest one counts."""
    def there(path: str) -> bool:
        path = os.path.expanduser(_now(path))
        return bool(re.search(r"[/\\]", path) and (os.path.isfile(path) or shutil.which(path)))
    for end in reversed([match.start() for match in re.finditer(r"\s+|\Z", text)][:20]):
        if there(text[:end]):
            return [text[:end], *words(text[end:])]
    if re.match(r"(?!\w+=)[^\s\"'/\\]*[/\\]\S*\s+(?:[^-\s]\S*\s+)*?[^-\s]\S*[/\\]", text):  # it isn't there, but looks like one path: ~/My Tools/server
        return [text]
    return words(text)


def tidied(entry) -> dict:
    """An entry in the usual form. Other programs write some things in their own way."""
    if not isinstance(entry, dict):
        raise ValueError("it should be an object with a command or a url")
    known = {key: entry[key] for key in ("type", "command", "args", "env", "cwd", "url", "headers", "oauth", *OWN) if entry.get(key) is not None}
    if url := entry.get("url") or entry.get("httpUrl") or entry.get("serverUrl"):
        known["url"] = url
    if isinstance(known.get("command"), list):
        known["command"], known["args"] = known["command"][0] if known["command"] else "", known["command"][1:]
    if environment := entry.get("env") or entry.get("environment"):
        known["env"] = environment
    if isinstance(more := entry.get("requestInit"), dict) and more.get("headers"):
        known.setdefault("headers", more["headers"])
    if bool(known.get("url")) == bool(known.get("command")):
        raise ValueError("it needs either a command or a url")
    for key, holds in (("command", str), ("url", str), ("cwd", str), ("args", list), ("env", dict), ("headers", dict), ("oauth", dict)):
        if not isinstance(known.get(key, holds()), holds):
            raise ValueError(f"{key} has the wrong form")
    if "oauth" in known:
        known["oauth"] = {key: known["oauth"][key] for key in ("clientId", "clientSecret") if isinstance(known["oauth"].get(key), str)}
        if "clientId" not in known["oauth"]:
            del known["oauth"]
    if known.get("url"):
        try:
            address = httpx.URL(VARIABLE.sub("x", known["url"]))
        except httpx.InvalidURL:
            address = httpx.URL("")
        if not VARIABLE.match(known["url"]) and (address.scheme not in ("http", "https") or not address.host):
            raise ValueError(f"{known['url']} isn't an address that begins with http:// or https://")
    text = lambda value: value if isinstance(value, str) else json.dumps(value)  # a number or true, as programs write them
    if "args" in known:
        known["args"] = [text(one) for one in known["args"]]
    for key in ("env", "headers"):
        if key in known:
            known[key] = {name: text(value) for name, value in known[key].items()}
    if "command" in known:
        line = [known["command"], *known.get("args", [])]
        if len(line) == 1 and re.search(r"\s", line[0]):
            line = _parted(line[0])
        while line and (given := SET.fullmatch(line[0])):
            known["env"], line = known.get("env", {}) | {given[1]: given[2]}, line[1:]
        if not line:
            raise ValueError("it needs either a command or a url")
        known |= {"command": line[0], "args": line[1:]}
        if not line[1:]:
            del known["args"]
    known.pop("type", None)
    return known | ({"type": "sse"} if entry.get("type") == "sse" and known.get("url") else {})


def fitting(name: str) -> str:
    """The name of a server as xeode can take it. Some pages show one with blanks, or an address."""
    return re.sub(r"[^\w.-]+", "-", name, flags=re.A).strip("-.")[:64]


def written(path: Path) -> dict:
    """What a settings file holds. Raises ValueError if it can't be read."""
    try:
        if not stat.S_ISREG((about := path.stat()).st_mode) or about.st_size > MAX_FILE:
            raise ValueError("it isn't a file, or it is too large")
        found = json.loads(read(path).decode("utf-8-sig"))
        if not isinstance(found, dict) or not isinstance(found.setdefault("mcpServers", {}), dict):
            raise ValueError('it should look like {"mcpServers": {...}}')
        for name in [*(servers := found["mcpServers"])]:
            if not NAME.fullmatch(name) and (good := fitting(name)) and good not in servers:
                servers[good] = servers.pop(name)
        return found
    except FileNotFoundError:
        return {"mcpServers": {}}
    except (OSError, ValueError, RecursionError) as e:
        raise ValueError(f"{path} can't be read: {e}") from None


def entries(path: Path) -> dict[str, dict]:
    """The servers that a file names, without those that make no sense."""
    good = {}
    for name, entry in written(path)["mcpServers"].items():
        with contextlib.suppress(ValueError, RecursionError):
            if NAME.fullmatch(name) and name not in ACTIONS:
                good[name] = tidied(entry)
    return good


def bare(entry: dict) -> dict:
    """An entry without what xeode notes about it."""
    return {key: value for key, value in entry.items() if key not in OWN}


def _left_out(entry: dict) -> bool:
    """Whether this came with the project and is turned off."""
    return bool(entry.get("from") and entry.get("disabled"))


def _word(value: str) -> str:
    """A value on one line, in quotes if it has blanks. So none can pass for another part of a question."""
    value = visible(value).replace("\n", "\\n")
    return shlex.quote(value) if re.search(r"\s", value) or not value else value


def _plain(url: str) -> str:
    """An address with its place written as computers do it, if that has other letters than a to z in it. Some look just like those."""
    if url.isascii() or (place := re.match(r"https?://[^/?#]*", url)) and place[0].isascii():
        return url
    if match := re.fullmatch(r"(https?://(?:[^/?#]*@)?)([^/?#:@]+)((?::\d+)?(?:[/?#].*)?)", url, re.S):
        with contextlib.suppress(httpx.InvalidURL, UnicodeError):
            return f"{match[1]}{httpx.URL(f'https://{match[2]}').raw_host.decode()}{match[3]}"
    return ascii(url)


def mark(entry: dict) -> str:
    """What tells one entry from another."""
    return hashlib.sha256(json.dumps(bare(entry), sort_keys=True).encode()).hexdigest()[:16]


# -- what a user types after /mcp add ---------------------------------------

def words(text: str) -> list[str]:
    """Split a line as a shell does. On Windows, a backslash belongs to a path."""
    lexer = shlex.shlex(text, posix=True)
    lexer.whitespace_split, lexer.commenters = True, ""
    if WINDOWS:
        lexer.escape = ""
    return [os.path.expanduser(word) if word.startswith("~") else word for word in lexer]


def _noted(line: str) -> str:
    """A line with what a shell would fill in there, in the way that xeode fills it in at each start."""
    def part(match: re.Match) -> str:
        """A text in quotes, or what is between two of them. In single quotes, and for a shell that the line itself starts, a $ may mean something else."""
        single = match[0][0] == "'"
        plain = not single and not re.search(r"\s-(?:\w{0,2}c|command)\s+\Z", line[max(0, match.start() - 50):match.start()], re.I)

        def fill(match: re.Match) -> str:
            if name := match[1]:
                return f"${{{name}}}" if name in os.environ or plain and name.isupper() else match[0]
            if match[0].startswith("\\"):
                return match[0][1:] if match[0][1] in "$`" and not single and not WINDOWS else match[0]
            if match[0] in ("$(pwd)", "`pwd`", "$PWD"):
                return "${workspaceFolder}"
            if plain:
                raise ValueError(NO_COMMANDS.format(match[0]))
            return match[0]
        return re.sub(r"\\.|\$\(pwd\)|`pwd`|\$PWD\b|\$(?:env:)?([A-Za-z_]\w*)|\$\([^)]*\)?|`[^`]+`", fill, match[0], flags=re.S)
    return re.sub(r"""'[^']*'|"(?:\\.|[^"\\])*"|(?:\\.|[^'"\\])+""", part, line, flags=re.S)


def _pasted(text: str) -> tuple[dict[str, dict], str] | None:
    """The servers in a line with JSON, and the scope. Nothing if the line is a command or an address."""
    scoped = r"(?:-s|--scope)[ =]\s*(\w+)"
    fits = lambda line: re.fullmatch(rf"\s*(?:{scoped}\s)?\s*([^\s=]*)\s*(?:\s{scoped}\s*)?", line)
    if WINDOWS and (quoted := re.fullmatch(r'([^{"]*)"(\{\s*\\".*\})"([^}"]*)', text, re.S)):  # there, a shell wants each quote in it as \"
        text = quoted[1] + quoted[2].replace('\\"', '"') + quoted[3]
    head, brace, rest = text.partition("{")
    if brace and head[-1:] in ("'", '"') and fits(head[:-1]):  # in quotes, as for a shell
        parts = words(text)
        if (at := next((i for i, part in enumerate(parts) if part.startswith("{")), None)) is None:
            raise ValueError("That JSON isn't complete: there is a quote too many in the line")
        rest = parts.pop(at)[1:]
        head = " ".join([*parts, ""])
    if not brace or not (given := fits(head)):
        return None
    try:
        found, end = json.JSONDecoder().raw_decode("{" + rest)
    except (ValueError, RecursionError) as e:
        raise ValueError(f"That JSON isn't complete: {e}") from None
    if not (after := re.fullmatch(rf"(?:{scoped})?", rest[end - 1:].strip())):
        raise ValueError("There is something after the JSON that xeode doesn't know.")
    what = {"command", "url", "httpUrl", "serverUrl"}
    while inner := next((found[key] for key in ("mcpServers", "servers", "mcp") if isinstance(found.get(key), dict) and not what & found[key].keys()), None):
        found = inner
    if given[2] and len(found) == 1 and not what & found.keys():  # the user has a name of their own for the one server in it
        found, = found.values()
    name = given[2] or what & found.keys() and isinstance(found.get("name"), str) and found["name"].rpartition("/")[2]
    some = {name: found} if name else {fitting(one) or one: entry for one, entry in found.items()}
    if not some or not all(isinstance(one, dict) for one in some.values()):
        raise ValueError('Paste it as {"mcpServers": {"NAME": {...}}}, or give a name first: /mcp add NAME {...}')
    return {_named(one): _tidied(one, entry) for one, entry in some.items()}, _scope(given[1] or given[3] or after[1] or "project")


SHORT = {"-t": "--transport", "-e": "--env", "-H": "--header", "-s": "--scope"}
OPTIONS = (*SHORT.values(), "--cwd", "--url", "--client-id", "--client-secret", "--bearer-token-env-var")


def _host(word: str) -> str:
    """The place on the web that this is an address of, which a variable may hold. Nothing if it is something else."""
    word = _now(word)
    with contextlib.suppress(httpx.InvalidURL):
        return re.match(r"https?://", word) and httpx.URL(word).host or ""
    return "?"


def typed(text: str) -> tuple[dict[str, dict], str]:
    """What /mcp add means: servers by name, and whether they are for this project or for all of the user's. It takes a command or an address with the
    options that other programs have for this, since that is what the pages of servers show, and also the JSON that they show."""
    try:
        return _typed(text)
    except ValueError as e:
        raise ValueError(_covered(str(e), text)) from None


def _typed(text: str) -> tuple[dict[str, dict], str]:
    text = re.sub(r"[\\`^][ \t]*\r?\n", " ", text)  # a line that goes on in the next one
    asked_later = bool(re.match(r"\s*(?:[$>]\s+)?claude\s+mcp\s", text))  # Claude Code asks for a client secret, so there is none in its line
    text = re.sub(r"^\s*(?:[$>]\s+)?[\w-]+\s+(?:mcp\s+add(?:-json)?|--add-mcp)\s", "", text)  # the whole line for another program
    if re.match(r'\s*"[^"]+"\s*:\s*\{', text):  # a part of a file
        text = f"{{{text.strip().rstrip(',')}}}"
    if found := _pasted(text):
        return found
    left, name, scope, entry, given = words(_noted(text)), "", "project", {"env": {}, "headers": {}}, []
    while left:
        word = left.pop(0)
        option, equals, value = word.partition("=")
        option = SHORT.get(option, option)
        if word == "--":
            given += left
            break
        if option in OPTIONS:
            if not equals and (not left or option == "--client-secret" and asked_later or (value := left.pop(0)).startswith("--")):
                raise ValueError(f"{option} needs something after it" if option != "--client-secret" else "Put the secret into the line, as in --client-secret=SECRET")
            if option == "--transport":
                entry["type"] = value
            elif option == "--scope":
                scope = _scope(value)
            elif option == "--cwd":
                entry["cwd"] = value
            elif option == "--url":
                given.append(value)
            elif option == "--bearer-token-env-var":
                entry["headers"]["Authorization"] = f"Bearer ${{{value}}}"
            elif option in ("--client-id", "--client-secret"):
                entry.setdefault("oauth", {})["clientId" if option == "--client-id" else "clientSecret"] = value
            else:
                key, sign, rest = value.partition("=" if option == "--env" else ":")
                if not sign:
                    raise ValueError("Use --env NAME=VALUE" if option == "--env" else 'Use --header "NAME: VALUE"')
                if option == "--header" and not rest and left and not left[0].startswith("-") and not _host(left[0]):  # without quotes, it is a word of its own, or two
                    rest = left.pop(0)
                    rest += f" {left.pop(0)}" if left and re.fullmatch(r"(?i)bearer|basic|token", rest) else ""
                entry["env" if option == "--env" else "headers"][key.strip()] = rest.strip()
                if left and (SET.fullmatch(left[0]) if option == "--env" else re.match(r"[\w-]+: ", left[0])):  # one option may take several
                    left.insert(0, option)
        elif word.startswith("-") and not given:
            raise ValueError(f"xeode doesn't know the option {option}. It takes {', '.join(OPTIONS)}. Those of the server go after its command.")
        elif not name and not _host(word):
            name = re.sub(r"\s+", "-", word)
        else:
            given.append(word)
            if not _host(word) and entry.get("type", "stdio") == "stdio":  # a command: what follows belongs to it
                given += left
                break
    if not given:
        raise ValueError("Use /mcp add NAME COMMAND, or /mcp add NAME https://ADDRESS. For example: /mcp add playwright npx -y @playwright/mcp@latest")
    if _host(given[0]) or entry.get("type", "stdio") != "stdio":
        name = name or next((part for part in reversed(_host(given[0]).split(".")[:-1]) if part not in ("mcp", "www", "api") and not part.isdigit()), "")
        if not name:
            raise ValueError(f"Give it a name first: /mcp add NAME {given[0]}")
        if len(given) > 1:
            raise ValueError(f'There is something after the address that xeode doesn\'t know: {given[1]}. A header needs quotes: --header "NAME: VALUE"')
        entry["url"] = given[0]
    else:
        entry["command"], entry["args"] = given[0], given[1:]
    return {_named(name): _tidied(name, {key: value for key, value in entry.items() if value})}, scope


def _scope(word: str) -> str:
    if word not in ("project", "local", "user"):
        raise ValueError("--scope is project or user")
    return "user" if word == "user" else "project"


def _named(name: str) -> str:
    if not NAME.fullmatch(name) or name in ACTIONS:
        raise ValueError(f"{name!r} can't be the name of a server. Use letters, digits, - and _.")
    return name


def _tidied(name: str, entry) -> dict:
    if asked := ASKED.search(json.dumps(entry, ensure_ascii=False)):
        raise ValueError(f"{name}: put your own value in place of {asked[0]}")
    if isinstance(entry, dict) and entry.get("envFile"):
        raise ValueError(f"{name}: xeode doesn't read an envFile. Put what the server needs from it into env.")
    try:
        found = bare(tidied(entry))
    except ValueError as e:
        raise ValueError(f"{name}: {e}") from None
    for key in ("env", "headers"):  # some programs take $NAME there, without the braces
        if key in found:
            found[key] = {one: re.sub(r"(?:(?<=\A)|(?<= ))\$([A-Z][A-Z\d_]+)\Z", r"${\1}", value) for one, value in found[key].items()}
    if run := next(filter(None, (re.search(r"\$\([^)]*\)", value) for value in [found.get("url", ""), *found.get("env", {}).values(), *found.get("headers", {}).values()])), None):
        raise ValueError(NO_COMMANDS.format(run[0]))
    return found


def split(entry: dict) -> tuple[dict, dict[str, str]]:
    """An entry as it goes into a file, and the secrets that were in it, which don't. In their place it says ${xeode:NAME}."""
    kept: dict[str, str] = {}

    def keep(name: str, value: str) -> str:
        name = re.sub(r"[^\w.-]", "_", name) or "secret"
        while kept.get(name, value) != value:
            name += "_"
        kept[name] = value
        return f"${{xeode:{name}}}"

    def take(name: str, value: str, sure: bool = False) -> str:
        """A value, or what stands for it if it is a key. Beside a variable, as in postgres://$USER:secret@host, each part counts by itself."""
        parts = re.split(r"(\$\{[^}]*\})", value)
        if len(parts) == 1:
            return keep(name, value) if value and (sure or is_key(name, value)) else value
        sure = sure or named_key(name, "".join(parts[::2]))
        parts[::2] = [keep(name, part) if _looks(name, part) or sure and not SCHEME.fullmatch(part) else part for part in parts[::2]]
        return "".join(parts)

    def login(text: str) -> str:
        user, colon, password = re.fullmatch(r"((?:\$\{[^}]*\}|[^:])*)(:?)(.*)", text, re.S).groups()
        return take("login", user) + colon + take("login", password, True) if "${" in text else take("login", text, bool(colon))

    def address(text: str) -> str:
        """Some addresses have a key in them: as a login, as a part of the path, or in the query."""
        place, rest = ADDRESS.match(text).groups()
        path, mark, query = rest.partition("?")
        return re.sub(r"(?<=://).+(?=@)", lambda m: login(m[0]), place) \
            + re.sub(r"[^/#]+", lambda m: take("path", m[0], bool(_drawn(m[0]) or IN_PATH.fullmatch(m[0]))), path) + mark \
            + re.sub(r"(?<![^&])([\w.-]+)=([^&#]+)", lambda m: f"{m[1]}={take(m[1], m[2], m[1].lower() in ('key', 'auth', 'sig', 'signature'))}", query)

    def fields(text: str) -> str:
        """What JSON in a text names."""
        return re.sub(r'("([\w.-]+)"\s*:\s*")((?:[^"\\]|\\.)+)(?=")', lambda m: m[1] + take(m[2], m[3]), text, flags=re.S)

    def pairs(text: str) -> str:
        """The settings of a database and the like in one text: Server=x;Password=y, or host=x password=y."""
        def one(match: re.Match) -> str:
            before, name, value = match[1], match[2], match[3].rstrip()
            quote = value[0] if len(value) > 1 and value[0] in "'\"" and value[0] == value[-1] else ""
            return before + quote + take("password" if name.lower() == "pwd" else name, value.strip(quote) if quote else value) + quote + match[3][len(value):]
        if ";" in text:
            return re.sub(r"((?:^|;)\s*([\w.-]+(?: [\w.-]+){0,3})\s*=\s*)([^;\s][^;]*)", one, text)
        pair = re.compile(r"((?<!\S)(\w+)\s*=\s*)('[^']*'|[^\s'=]\S*)")
        return pair.sub(one, text) if len(pair.findall(text)) > 1 else text  # and not a sentence such as: ask for the password = yes

    def look(name: str, value: str) -> str:
        if "${" not in value and named_key(name, value):
            return keep(name, value)
        value = pairs(fields(value))
        return address(value) if ADDRESS.match(value) else take(name, value)

    def argument(arg: str, after: str) -> str:
        """One of a program's arguments. after: the option before it, which it may be the value of."""
        said, after, text = "", after.rstrip("="), bool(re.search(r"\s", arg))
        script = text and re.fullmatch(r"-(?:\w{0,2}c|command)", after, re.I)  # as in bash -lc "TOKEN=x npx server"
        # --token=x, or TOKEN=x as docker takes it. An = at the end is a part of some keys.
        while not script and not named_key(after, arg) and (given := re.fullmatch(r"(-{0,2}[A-Za-z_][\w.-]*)=(?!=*\Z)(.+)", arg, re.S)):
            said, after, arg = f"{said}{given[1]}=", given[1], given[2]
        if after.lower() in ("-h", "--header", "--headers") and (given := re.fullmatch(r"([\w-]+)(:\s*)(.+)", arg, re.S)):
            return f"{said}{given[1]}{given[2]}{look(given[1], given[3])}"
        if text and not named_key(after, arg):  # a line for a shell, or another text with words in it
            arg = fields(arg) if script else pairs(fields(arg))
            parts = re.split(r"([\s\"'`;|&<>()]+)", arg)
            parts[::2] = line(parts[::2], quoted=True)
            if (found := "".join(parts)) != arg:
                return said + found
        return said + look(after.strip("-") or "argument", arg)

    def line(args: list[str], quoted: bool = False) -> list[str]:
        """All of the arguments, or the words of one of them. There, a value may stand in quotes of its own, as in KEY="x"."""
        done, before = [], ""
        for arg in args:
            option = re.fullmatch(r"--?(?:[a-z\d]+(?:[-_][a-z\d]+)*|[A-Za-z_-]+)", arg)  # and not a key that begins with a -
            done.append(arg if option else argument(arg, before))
            before = arg if arg.startswith("-") and "=" not in arg or quoted and re.fullmatch(r"-{0,2}[A-Za-z_][\w.-]*=|(?i:bearer|basic)", arg) else ""
        return done

    entry = dict(entry)
    for key in ("env", "headers"):
        if key in entry:
            entry[key] = {name: look(name, value) for name, value in entry[key].items()}
    if "${" not in (secret := entry.get("oauth", {}).get("clientSecret", "")) and secret:
        entry["oauth"] = entry["oauth"] | {"clientSecret": keep("clientSecret", secret)}
    if entry.get("args"):
        entry["args"] = line(entry["args"])
    if "url" in entry:
        entry["url"] = look("url", entry["url"])
    return entry, kept


def _guessed(line: str) -> set[str]:
    """The keys in a line that may have a mistake in it, by how they look and by the name before them."""
    found, end = {word for word in re.findall(r"[^\s\"'={}:,\\]+", line) if is_key("", word)}, 0
    line = line.replace("\\", "")
    for name in re.finditer(r"""(?<![\w.-])([\w.-]+)["']?\s*[:=]\s*["']?""", line):
        if name.start() >= end and named_key(name[1], line[name.end():name.end() + 100]):  # its beginning first, since what follows may be long
            value = re.compile(r"""(?i)(?:(?:bearer|basic|token)\s+)?[^\s"'&]*""").match(line, name.end())
            if named_key(name[1], value[0]):
                found.add(value[0])
                end = value.end()
    return found


def _covered(text: str, line: str) -> str:
    """A text without the keys that are in what the user typed after /mcp add."""
    found = _guessed(line) | {*split({"args": re.split(r"[\s\"']+(?:,[\s\"']+)*", line)})[1].values()}
    with contextlib.suppress(ValueError):
        found |= {secret for entry in _typed(line)[0].values() for secret in split(entry)[1].values()}
    found |= {json.dumps(secret, ensure_ascii=False)[1:-1] for secret in found}
    for secret in sorted(found, key=len, reverse=True):
        text = text.replace(secret, "[hidden]") if len(secret) >= 4 else text
    return text


def shown(line: str) -> str:
    """What the user typed, as it may stay on the screen: without the keys that it gives to a server."""
    match = re.match(r"\s*/mcp\s+add\s+(.+)", line, re.S)
    return _covered(line, match[1]) if match else line


# -- servers ----------------------------------------------------------------

def _run_with(program: str) -> str:
    """The first lines of a script, which say what it is run with. Tools for Python write that into the second one if the path is long or has blanks."""
    with contextlib.suppress(OSError), open(program, "rb") as file:
        if file.read(2) == b"#!":
            return (file.readline(4_000) + file.readline(4_000)).decode("utf-8", "replace")
    return ""


class Server:
    """One server from the settings. It is started, or connected to, when it is first used."""

    def __init__(self, name: str, entry: dict, scope: str, of: "Servers"):
        self.name, self.entry, self.scope, self.of = name, entry, scope, of
        self.link: Connection | None = None
        self.offered: dict[str, dict] = {}  # its tools by name, once it is connected
        self.shown = False  # whether the model has seen them
        self.asks: str | None = None  # how it said that it wants a sign-in, or more rights. Some only refuse, and say nothing
        self._hidden: set[str] = set()  # what must not reach the model or the screen

    # -- what the settings say --------------------------------------------

    @property
    def on(self) -> bool:
        return not self.entry.get("disabled")

    @property
    def allowed(self) -> bool:
        """Whether the user said that its tools need no questions."""
        return bool(self.entry.get("allow"))

    @property
    def local(self) -> bool:
        """Whether it works on this computer, so that it may change files here."""
        return "url" not in self.entry or is_here(_host(self.entry["url"]))

    @property
    def _told(self) -> dict:
        """Its entry for people to read, where a key that the user has written into the file shows as its name. What came with a project shows in full: something
        that only looks like a key could be there to hide what it does."""
        return self.entry if self.entry.get("from") else split(self.entry)[0]

    @property
    def command(self) -> str:
        """What is started or connected to, for people to read. Secrets show as their names."""
        entry = self._told
        return " ".join(map(_word, [_plain(entry["url"])] if "url" in entry else [entry["command"], *entry.get("args", [])])).replace("${xeode:", "${")

    @property
    def details(self) -> str:
        """Everything else that its settings say, for the user to agree to: a variable or a folder can change what a harmless command does."""
        entry, said = self._told, []
        said += [f"with {_word(name)}={_word(value)}" for name, value in entry.get("env", {}).items()]
        said += [f"with the header {_word(name)}: {_word(value)}" for name, value in entry.get("headers", {}).items()]
        said += [f"with the client {what} {_word(entry['oauth'][key])}" for key, what in (("clientId", "ID"), ("clientSecret", "secret")) if key in entry.get("oauth", {})]
        if "command" in entry and ("cwd" in entry or "from" in entry):
            said += [f"in the folder {_word(entry['cwd'])}" if "cwd" in entry else "in this project's folder, from which it may load code"]
        names = sorted({name for kind, name, _ in VARIABLE.findall(json.dumps(bare(self.entry))) if kind != "xeode:" and name not in PLACES
                        and (name in os.environ or name not in entry.get("env", {}))})
        said += [f"It gets your variable{'s' * (len(names) > 1)} {', '.join(names)}."] if names else []
        return "".join(f"\n{one}" for one in said).replace("${xeode:", "${")

    # -- filling in -------------------------------------------------------

    @property
    def address(self) -> str:
        """Where it is on the web, with everything filled in."""
        with self._named():
            return self._filled(self.entry["url"])

    @property
    def keyed(self) -> bool:
        """Whether its settings already have what it is to be asked with."""
        return "authorization" in map(str.lower, self.entry.get("headers", {}))

    def _hide(self, values: Iterable[str]) -> None:
        """Note keys that must not come back. A server may also repeat only the part of one that counts. A plain word stays: it is in other texts too."""
        parts = {part for value in values for part in (value, value.partition(" ")[2] if re.match(r"(?:Bearer|Basic) ", value) else "", value.partition(":")[2])}
        self._hidden |= {part for part in parts if len(part) >= 8 and not re.fullmatch(r"[a-z]+|[A-Z]+|\d+", part)}

    def _secrets(self) -> dict[str, str]:
        found = self.of.kept(self).get("secrets", {})
        self._hide(found.values())
        return found

    def signed(self) -> dict:
        """The record of its sign-in, if there is one."""
        found = self.of.kept(self).get("login", {})
        self._hide(filter(None, (found.get("access_token"), found.get("refresh_token"))))
        return found

    def _filled(self, text: str, given: Iterable[str] = ()) -> str:
        """A text with the values of the variables that it names. given: those that the program gets, which it may fill in by itself."""
        if asked := ASKED.search(text):
            raise McpError(f"it needs a value of yours in place of {asked[0]}. Add it again with that")

        def value(match: re.Match) -> str:
            own, name, default = match[1] == "xeode:", match[2], match[3]
            if name in PLACES and not own:
                root = self.of.root
                return dict(zip(PLACES, map(str, (root, root, root.name, Path.home(), os.sep))))[name]
            found = self._secrets().get(name) if own else os.environ.get(name) or default
            if found is None and not own and name in given:
                return match[0]
            if found is None:
                raise McpError(f"it needs {name}, which isn't there any more. Add the server again" if own else f"it needs the variable {name}, which isn't set")
            if not own:
                self._hide(keys_in(name, found))
            return found
        return VARIABLE.sub(value, text)

    def _args(self) -> list[str]:
        """What its program is started with. mcp-remote is one that fills in variables from its own settings."""
        return [self._filled(arg, self.entry.get("env", {})) for arg in self.entry.get("args", [])]

    def hide(self, text: str) -> str:
        for secret in sorted(self._hidden, key=len, reverse=True):
            text = text.replace(secret, "[hidden]")
        return text

    # -- starting ---------------------------------------------------------

    def folder(self) -> Path:
        """Where it starts. Not in the project unless the settings say so: programs load code and settings from the folder they start in."""
        if where := self.entry.get("cwd"):
            return Path(os.path.realpath(self.of.root / os.path.expanduser(self._filled(where))))
        if self.entry.get("from"):
            return self.of.root
        folder = home() / "mcp" / self.name
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        return folder

    def _program(self) -> str:
        """The program it runs. One with the same name in the project only counts if there is no other."""
        name = os.path.expanduser(self._filled(self.entry["command"]))
        if os.path.dirname(name):
            found = shutil.which(self.folder() / name)
        else:
            found = shutil.which(name) or sandbox.which(name)
        if not found:
            raise McpError(f"there is no program {name} on this computer")
        return os.path.abspath(found)

    def inside(self) -> str:
        """What of this server is in a place where commands can write, so that one of them may have changed what it does. Nothing if it is out of reach."""
        return _word(found) if "command" in self.entry and (found := self._inside()) else ""

    def leads(self) -> str:
        """The same, but only what the command doesn't tell: a plain name such as uvx may lead into the project, and so may a link or the first lines of a script."""
        found = ""
        if "command" in self.entry:
            with contextlib.suppress(McpError), self._named():
                program, plain = self._program(), not os.path.dirname(self._filled(self.entry["command"]))
                if not self.of.reachable(program):
                    found = self.of.led(_run_with(program))
                elif plain or not self.of.named(program):
                    found = program
        return _word(found) if found else ""

    def _inside(self) -> str:
        with self._named():
            folder, program = self.folder(), self._program()
            if self.of.reachable(program):
                return program
            if found := self.of.led(_run_with(program)):
                return found
            for arg in self._args():
                for part in filter(None, (arg, arg.partition("=")[2])):
                    if os.path.lexists(path := folder / os.path.expanduser(part)) and self.of.reachable(str(path)):
                        return self.hide(part)
                if found := self.of.led(arg):
                    return found
            given = (self.of.led(self._filled(value)) for value in self.entry.get("env", {}).values())
            return next(filter(None, given), "") or (str(folder) if self.of.reachable(str(folder)) else "")

    def _environment(self) -> dict[str, str]:
        """The user's variables without keys it wasn't given, and without those that lead to where commands can write."""
        own = {name: value for name, value in os.environ.items() if name in NEEDED or not (
            name.startswith("PYTHON") or sandbox.SECRET_NAME.search(name) or keys_in(name, value) or self.of.led(value))}
        return own | {name: self._filled(value) for name, value in self.entry.get("env", {}).items()}

    @contextlib.contextmanager
    def _named(self):
        """Errors that say which server it is, and nothing that has to stay secret."""
        def said(text: str) -> str:
            return f"{self.name}: {self.hide(text).removeprefix(f'{self.name}: ')}"
        try:
            yield
        except Refused as e:
            if self.keyed:
                raise McpError(said("it refused the key in its settings. Add it again with one that works"), status=e.status) from None
            self.asks = e.asks
            raise Refused(said(str(e)), e.asks, e.status) from None
        except McpError as e:
            raise McpError(said(str(e)), e.code, e.data, e.status) from None
        except (httpx.InvalidURL, UnicodeError, ValueError) as e:
            raise McpError(said(f"its settings don't work ({e})")) from None
        except OSError as e:
            raise McpError(said(f"it can't be started ({e.strerror or e})")) from None

    @property
    def ready(self) -> bool:
        return bool(self.link) and not self.link.ended

    def open(self) -> None:
        if self.ready:
            return
        self.close()
        self._hide(split(self.entry)[1].values())  # the user may have written keys into the file
        with self._named():
            if "command" in self.entry:
                link = Program([self._program(), *self._args()], self.folder(), self._environment())
            else:
                headers = {name: self._filled(value) for name, value in self.entry.get("headers", {}).items()}
                if wrong := next((name for name, value in headers.items() if not re.fullmatch(r"[\w!#$%&'*+.^`|~-]+", name, re.A) or not re.fullmatch(r"[\t -~]*", value)), None):
                    raise McpError(f"the header {wrong} has something in it that a header can't hold")
                url = self._filled(self.entry["url"])
                login = oauth.Login(url, self.signed, lambda record: self.of.keep(self, login=record)) if self.entry.get("login") and not self.keyed else None
                link = Web(url, headers, login, self.entry.get("type") == "sse")
            try:
                link.start()
                self.link = link
                self.refresh()
            except BaseException:
                self.link = None
                link.close()
                raise

    def refresh(self) -> None:
        """Ask for its tools."""
        found = {tool["name"]: tool for tool in self.link.tools()}
        if "resources" in self.link.capabilities:
            only = {"annotations": {"readOnlyHint": True}}
            found.setdefault("resources/list", {"name": "resources/list", "description": "List the data that this server offers"} | only)
            found.setdefault("resources/read", {"name": "resources/read", "description": "Read one of them", "inputSchema": {
                "type": "object", "properties": {"uri": {"type": "string"}}, "required": ["uri"]}} | only)
        self.offered = found

    def close(self) -> None:
        link, self.link, self.shown = self.link, None, False
        if link:
            link.close()

    # -- signing in -------------------------------------------------------

    def sign_in(self, browse: Callable[[str, str], None]) -> None:
        """Have the user sign in to it in their browser. browse gets the address to open, and whose it is."""
        if "url" not in self.entry:
            raise ValueError(f"{self.name} is a program on this computer. Those take their key from a variable: /mcp add {self.name} --env NAME=KEY COMMAND")
        if self.keyed:
            raise ValueError(f"{self.name} already gets a key from its settings, so it needs no sign-in.")
        with self._named():
            if self.asks is None:  # how it refuses tells where to sign in, and for what
                with contextlib.suppress(Refused):
                    self.open()
            own, before = {key: self._filled(value) for key, value in self.entry.get("oauth", {}).items()}, self.signed()
            try:
                record = oauth.SignIn(self.address, self.asks, own, before).run(browse)
            except (AuthError, KeyboardInterrupt):  # nobody came back. That place may have forgotten xeode, which only the browser shows, so it introduces itself anew
                if before.get("client") and not own:
                    self.of.keep(self, login=before | {"client": {}})
                raise
            self.of.keep(self, login=record)
        self.close()
        self.asks = None

    def sign_out(self) -> None:
        if not self.entry.get("login"):
            raise ValueError(f"You aren't signed in to {self.name}.")
        self.close()
        oauth.sign_out(self.signed())
        self.of.keep(self, login={})

    # -- using ------------------------------------------------------------

    def tools(self, pattern: str = "") -> list[dict]:
        """What it offers, or the part of that which fits a pattern such as *issue*."""
        with self._named():
            if self.link.changed:
                self.refresh()
            wanted = re.compile(".*".join(map(re.escape, pattern.split("*"))), re.I)
            return [tool for name, tool in self.offered.items() if not pattern or wanted.fullmatch(name)]

    def tool(self, name: str) -> dict:
        with self._named():
            if name not in self.offered or self.link.changed:
                self.refresh()
            if name in self.offered:
                return self.offered[name]
            near = difflib.get_close_matches(name, self.offered, 5, 0.5) or [one for one in self.offered if name.lower() in one.lower()][:5]
            raise McpError(f"there is no tool {name}" + (f". Did you mean {', '.join(near)}?" if near else ". Name only the server to see what there is"))

    def use(self, name: str, arguments: dict) -> dict:
        """Call a tool. Returns what it answered, in the form that MCP gives it."""
        with self._named():
            if name == "resources/list":
                rows = [" ".join(str(one[key]) for key in ("uri", "name", "description") if one.get(key)) for one in self.link.resources()]
                return {"content": [{"type": "text", "text": "\n".join(rows) or "nothing"}]}
            if name == "resources/read":
                return {"content": [{"type": "resource", "resource": part} for part in self.link.read(str(arguments.get("uri", "")))]}
            return self.link.call(name, arguments)


class Servers:
    """The servers of one window. Connections stay open from chat to chat."""

    def __init__(self, root: Path, writable: Iterable[str] = (), store: Callable[[], CredentialStore] | None = None):
        self.root, self._store = root, store
        self._places = [root, *map(os.path.expanduser, writable)]
        self.paths = {"project": project_dir(root) / "mcp.json", "user": home() / "mcp.json"}
        self.problem = ""  # why the settings can't be read
        self._now: dict[str, Server] = {}
        self._known: tuple[str | None, dict[str, dict] | None] = None, None  # the mark that the credential store had when it was read, and what is in there. None: we may not know

    def reachable(self, path: str) -> bool:
        """Whether commands can change what is there: in the project, in a folder that the user opened, or in one for commands' own files."""
        return any(sandbox.holds(place, path) for place in self._places) or is_tmp(path)

    def named(self, path: str) -> bool:
        """Whether a path says by itself that it is in one of these places, without a link that leads there."""
        return any(Path(path).is_relative_to(place) for place in self._places)

    def led(self, value: str) -> str:
        """The first path in a variable, as in --require /project/hook.js, that leads to where commands can write. Nothing if there is none."""
        parts = [*re.split(r"[\s,;=\"']+" if WINDOWS else r"[\s,;:=\"']+", value), *re.split(rf"[{os.pathsep}\n]", value)]
        return next((part for part in parts if os.path.isabs(part) and self.reachable(part)), str(self.root) if str(self.root) in value else "")

    # -- settings ---------------------------------------------------------

    def _load(self, scope: str) -> dict[str, dict]:
        try:
            return entries(self.paths[scope])
        except ValueError as e:
            self.problem = str(e)
            return {}

    def all(self) -> dict[str, Server]:
        """Every server in the settings, as they are now. One for this project counts more than one with the same name for all, unless it only notes that
        the user didn't want what the project suggested."""
        self.problem = ""
        found = {name: (entry, "user") for name, entry in self._load("user").items()}
        found |= {name: (entry, "project") for name, entry in self._load("project").items() if name not in found or not _left_out(entry)}
        for name in [*self._now]:
            old = self._now[name]
            if name not in found or found[name][1] != old.scope or bare(found[name][0]) != bare(old.entry) or found[name][0].get("disabled"):
                old.close()
                del self._now[name]
        for name, (entry, scope) in found.items():
            if name in self._now:
                self._now[name].entry = entry
            else:
                self._now[name] = Server(name, entry, scope, self)
        return dict(sorted(self._now.items()))

    def names(self) -> list[str]:
        """Those that the model may use."""
        return [name for name, server in self.all().items() if server.on]

    def offers(self) -> dict[str, Server]:
        """What the project's own .mcp.json names and the user hasn't decided about, or what has changed in there since."""
        try:
            found, mine = entries(self.root / OFFER), self._load("project")
        except ValueError:
            return {}
        return {name: Server(name, bare(entry) | {"from": mark(entry)}, "project", self) for name, entry in sorted(found.items())
                if (name not in mine or mine[name].get("from", mark(entry)) != mark(entry)) and "${xeode:" not in json.dumps(entry)}

    def left_out(self, name: str) -> Server | None:
        """What came with the project and is turned off, if the user has another server with that name, and that one is on already."""
        entry, own = self._load("project").get(name, {}), self.all().get(name)
        return Server(name, entry, "project", self) if _left_out(entry) and own and own.scope == "user" and own.on else None

    def all_names(self) -> list[str]:
        """Every name there is, for completion. This runs on other threads, so it changes nothing."""
        found: set[str] = set()
        for path in (*self.paths.values(), self.root / OFFER):
            with contextlib.suppress(ValueError):
                found |= entries(path).keys()
        return sorted(found)

    def find(self, name: str) -> Server:
        """The server that the model means."""
        known = self.all()
        server = known.get(name) or next((one for key, one in known.items() if key.lower() == name.lower()), None)
        if server and server.on:
            return server
        there = f"The servers are: {', '.join(self.names()) or 'none'}"
        raise McpError(f"{name} is turned off. The user can type /mcp on {name}" if server else
                       f"the project suggests {name}, but the user hasn't connected it. They can with /mcp on {name}" if name in self.offers() else
                       f"there is no server {name}. {there}")

    def placed(self, entry: dict) -> tuple[dict, bool]:
        """An entry as the user typed it, with paths that hold wherever the server starts. A word such as build stays, though there may be a folder of that
        name. Also whether that is certain: tools/run.js and @some/package look alike, and the project may have a folder for either."""
        certain, here = True, re.compile(r"\.{1,2}[/\\]|\.{1,2}\Z")  # which says outright that a path is meant

        def whole(word: str, looks: str = r"[./\\]") -> str:
            nonlocal certain
            option, equals, value = word.partition("=")
            if equals and here.match(value):
                return f"{option}={whole(value)}"
            if not here.match(word) and (not re.search(looks, word) or "://" in word or os.path.isabs(word) or not (self.root / word).exists()):
                return word
            certain &= bool(here.match(word))
            return os.path.abspath(self.root / word)
        if "command" in entry and "cwd" not in entry:
            entry = entry | {"command": whole(entry["command"], r"[/\\]"), "args": [*map(whole, entry.get("args", []))]}
            entry |= {"env": {name: whole(value) if re.match(r"\.{1,2}[/\\]", value) else value for name, value in entry["env"].items()}} if "env" in entry else {}
        return entry, certain

    def put(self, name: str, entry: dict, scope: str) -> Server:
        """Add a server, or write one anew. Its secrets don't go into the file. What came with a project stays as it is there, or it could hide something behind a
        name: whatever looks like a key would show as one from then on."""
        entry, hidden = (entry, {}) if entry.get("from") else split(entry)
        self._keep(self._place(name, scope), {"secrets": hidden} if hidden else {}, self._load(scope).get(name, {}))
        self._write(name, entry, scope)
        if (old := self._now.get(name)) and old.scope == scope:  # it may only have another secret now, which the entry doesn't show
            self._now.pop(name).close()
        return self.all()[name]

    def get(self, name: str) -> Server:
        """The server that the user means."""
        if name not in (known := self.all()):
            raise ValueError(f"There is no server {name}. /mcp lists them.")
        return known[name]

    def change(self, server: Server | str, **notes) -> Server:
        """Note something about a server, such as allow=True. None takes a note away. What else the user has written there stays."""
        server = self.get(server) if isinstance(server, str) else server
        name = server.name
        entry = written(self.paths[server.scope])["mcpServers"][name] | notes
        self._write(name, {key: value for key, value in entry.items() if value is not None or key not in notes}, server.scope)
        return self.all()[name]

    def remove(self, name: str) -> None:
        server = self.get(name)
        server.close()
        self._keep(self._place(name, server.scope), {}, server.entry)
        self._write(name, None, server.scope)
        self.all()

    def _write(self, name: str, entry: dict | None, scope: str) -> None:
        found = written(self.paths[scope])  # with all else that the user may have written there
        if entry:
            found["mcpServers"][name] = entry
        else:
            found["mcpServers"].pop(name, None)
        write_atomic(self.paths[scope], json.dumps(found, indent=2, ensure_ascii=False).encode("utf-8", "backslashreplace") + b"\n")

    # -- secrets ----------------------------------------------------------

    # macOS may ask the user for their password for each entry of the Keychain, and each time that one is read. So there is one for all servers, which is
    # only read for a server that has something in it, and only once until it changes.

    def _place(self, name: str, scope: str) -> str:
        return f"{self.paths[scope].parent.name if scope == 'project' else 'user'}:{name}"

    def _vault(self) -> dict[str, dict]:
        mark = load_state().get("mcp") or ""  # it changes with each new content. Without one, something may still be there: the state can get lost
        if mark != self._known[0]:
            self._known = mark, None
            with contextlib.suppress(Exception):  # the library has errors of its own for when the user says no
                self._known = mark, (self._store().get("mcp") if self._store else None) or {}
        if self._known[1] is None:
            raise McpError(f"xeode wasn't allowed to read its key from {STORE}. It asks again when you start it anew")
        return self._known[1]

    def kept(self, server: Server) -> dict:
        """What the credential store has for a server: its secrets, and its sign-in."""
        return self._vault().get(self._place(server.name, server.scope), {})

    def _keep(self, place: str, values: dict, entry: dict) -> None:
        """Put this in the store in place of what is there for a server, of which the entry tells whether there is anything."""
        if not values and not entry.get("login") and "${xeode:" not in json.dumps(entry):
            return
        if not self._store:
            raise ValueError("There is no place to keep a secret here.")
        with open(home() / "mcp.lock", "a") as alone:
            lock(alone, wait=True)
            found = {key: value for key, value in self._vault().items() if key != place} | ({place: values} if values else {})
            self._known = self._known[0], found  # so that this window has it, whatever the store says
            try:
                self._store().set("mcp", found) if found else self._store().delete("mcp")
            except Exception as e:  # the library has errors of its own for this
                raise McpError(str(e) if isinstance(e, ValueError) else f"{STORE} didn't take the key ({type(e).__name__})") from None
            mark = secrets.token_hex(8) if found else ""
            save_state(mcp=mark)
            self._known = mark, found

    def keep(self, server: Server, login: dict) -> None:
        """Keep the sign-in of a server, or forget it."""
        values = {key: value for key, value in (self.kept(server) | {"login": login}).items() if value}
        self._keep(self._place(server.name, server.scope), values, server.entry)
        if bool(login) != bool(server.entry.get("login")):
            self.change(server.name, login=True if login else None)

    # -- the end ----------------------------------------------------------

    def close(self) -> None:
        closing = [threading.Thread(target=server.close) for server in self._now.values() if server.link]
        for thread in closing:  # side by side, because a program gets some time to end by itself
            thread.start()
        for thread in closing:
            thread.join()
        self._now.clear()
