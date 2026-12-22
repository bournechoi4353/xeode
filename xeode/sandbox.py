"""Isolation for commands. macOS uses sandbox-exec; other systems need their own version."""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|API_?KEY|PRIVATE_?KEY|AUTH_SOCK", re.I)

PRIVATE_DIRS = (
    ".ssh", ".aws", ".gnupg", ".kube", ".docker", ".azure", ".codex", ".claude", ".config/gh",
    ".config/gcloud", "Library/Keychains", "Library/Cookies", "Library/Mail", "Library/Messages",
    "Library/Safari", "Library/Application Support/Google", "Library/Application Support/Firefox",
    "Library/Application Support/com.apple.TCC",
)
PRIVATE_FILES = (".netrc", ".npmrc", ".pypirc", ".git-credentials", ".claude.json")

# macOS's mktemp ignores TMPDIR when it isn't given a template, and would fail in the sandbox.
MKTEMP = """() { local a; for a in "$@"; do case "$a" in -d|-q|-u|-dq|-qd|-du|-ud) ;; *) command mktemp "$@"; return;; esac; done
command mktemp "$@" "${TMPDIR}tmp.XXXXXXXXXX"; }"""


class SandboxUnavailable(Exception):
    pass


def _quote(path: str | Path) -> str:
    return json.dumps(str(path), ensure_ascii=False)


def _real(path: str | Path) -> str:
    return os.path.realpath(os.path.expanduser(path))


def profile(root: Path, tmp: Path, *, private: Path, network: bool, writable=(),
            readonly: bool = False) -> str:
    """Later rules win, so exceptions come last."""
    writes = [f"(subpath {_quote(_real(p))})" for p in ((tmp,) if readonly else (root, tmp, *writable))]
    secrets = [f"(subpath {_quote(_real(Path.home() / p))})" for p in PRIVATE_DIRS]
    secrets += [f"(literal {_quote(_real(Path.home() / p))})" for p in PRIVATE_FILES]
    secrets.append(f"(subpath {_quote(_real(private))})")
    git = re.escape(_real(root)) + r"/(.*/)?\.git"
    return "\n".join([
        "(version 1)",
        "(allow default)",
        "" if network else "(deny network*)",
        # Keychain, and ways to have another process do the work outside the sandbox.
        '(deny mach-lookup (global-name "com.apple.SecurityServer") (global-name "com.apple.securityd")'
        ' (global-name "com.apple.securityd.xpc") (global-name "com.apple.secd")'
        ' (global-name "com.apple.pasteboard.1"))',
        "(deny appleevent-send)",
        "(deny lsopen)",
        "(deny process-exec (literal \"/bin/launchctl\") (literal \"/usr/bin/open\")"
        " (literal \"/usr/bin/crontab\") (literal \"/usr/bin/at\"))",
        "(deny file-write*)",
        f"(allow file-write* {' '.join(writes)})",
        '(allow file-write-data (literal "/dev/null") (literal "/dev/zero") (literal "/dev/tty")'
        ' (literal "/dev/stdout") (literal "/dev/stderr") (subpath "/dev/fd"))',
        # A changed hook or config would run later, outside the sandbox.
        f'(deny file-write* (regex #"^{git}/(hooks|config)(/|$)") (regex #"^{git}/(modules|worktrees)/.*/(hooks|config)(/|$)")'
        f' (literal {_quote(_real(root) + "/.git")}))',
        f"(deny file-read* {' '.join(secrets)})",
        f"(allow file-read* file-write* (subpath {_quote(_real(tmp))}))",
    ])


def command(script: str, root: Path, tmp: Path, *, private: Path, network=False, writable=(),
            readonly=False) -> list[str]:
    if sys.platform != "darwin" or not os.path.exists("/usr/bin/sandbox-exec"):
        raise SandboxUnavailable("Commands need the macOS sandbox, which isn't available here.")
    rules = profile(root, tmp, private=private, network=network, writable=writable, readonly=readonly)
    return ["/usr/bin/sandbox-exec", "-p", rules, "/bin/bash", "-c", script]


def environment(tmp: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not SECRET_NAME.search(k)}
    return env | {
        "TMPDIR": f"{tmp}/", "BASH_FUNC_mktemp%%": MKTEMP, "XDG_CACHE_HOME": f"{tmp}/cache", "npm_config_cache": f"{tmp}/npm",
        # Plain, quiet output costs fewer tokens.
        "NO_COLOR": "1", "TERM": "dumb", "CI": "1", "PAGER": "cat", "GIT_PAGER": "cat",
        "GIT_TERMINAL_PROMPT": "0", "PIP_DISABLE_PIP_VERSION_CHECK": "1", "npm_config_fund": "false",
        "npm_config_audit": "false",
    }
