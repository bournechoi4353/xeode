# xeode

A terminal coding agent for macOS that runs on your ChatGPT plan and is built to use
few tokens.

## Install

Needs Python 3.12 or later and git.

    python3 -m venv .venv
    .venv/bin/pip install -e '.[dev]'
    .venv/bin/xeode login

`login` opens your browser to continue with ChatGPT. Tokens are kept in macOS Keychain.

## Use

    xeode                     work in the current project
    xeode -c                  reopen the latest session
    xeode -p "fix the test"   handle one request and exit
    xeode --auto              don't ask before project edits and sandboxed commands
    xeode probe               check which token-saving options your account accepts

Type `/help` inside for commands. `/context` shows what is using space, `/cost` shows
tokens used, and `/undo` reverses the last turn's file changes.

With `-p`, anything needing approval is refused unless you add `--auto`.

Put standing instructions in `AGENTS.md` and keep it short, since it is part of every
request. Settings are in `~/.xeode/config.toml`.

## Limits worth knowing

- OpenAI provides no way to read your remaining allowance. Check
  <https://chatgpt.com/settings/usage>.
- `/undo` covers project files that git doesn't ignore. Outside a git repo it covers
  edits, but not changes made by commands.
- In a git repo, checkpoints are kept as `refs/xeode/*`. They can include untracked files
  that aren't ignored, and are not pushed by a normal `git push`.
- Session logs in `~/.xeode` contain your prompts and tool output, readable only by you.

## Develop

    .venv/bin/pytest
    .venv/bin/python bench/offline.py
