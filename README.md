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

Type `/` inside for commands. The ones worth knowing first:

| | |
|---|---|
| `@src/a.py`, `@src/a.py#20-45`, `@shot.png` | attach a file, some lines, or an image |
| `!command`, `!!command` | run it yourself; `!!` also shows the output to the model |
| `/plan`, `/go` | look without changing files, then carry out the plan (Shift-Tab toggles) |
| `/undo`, `/redo`, `/rewind` | reverse file changes, or go back to an earlier message |
| `/btw question` | ask something without adding it to the conversation |
| `/check pytest -q` | run after edits; only failures are sent to the model |
| `/why`, `/cost`, `/context` | what used the tokens, totals, and what is in context |
| `/map` | show a map of the code; `/map on` adds about 1,000 tokens to new sessions |
| `/theme`, `/vim`, `/alerts` | colours, vim keys, and a bell or notification when work finishes |

xeode asks before a message that would send over 20,000 uncached tokens
(`warn_tokens` in the config).

Your own commands are Markdown prompts in `.xeode/commands/NAME.md` (shared with the
project) or `~/.xeode/commands/NAME.md`. `$ARGUMENTS` and `$1` to `$9` are filled in, and
a `description:` header is shown in the menu. Custom themes go in
`~/.xeode/themes/NAME.toml`, for example `accent = "1;35"`.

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
- `!command` runs in your own shell: it isn't sandboxed, and `/undo` doesn't cover it.
- `/rewind` can't go back past a summary. The full log is still kept.
- Whether images work depends on the model. A refused image is removed from the session.
- Session logs in `~/.xeode` contain your prompts and tool output, readable only by you.

## Compared with Codex

Averages for the same prompts and model (`gpt-6.2-sol`, medium effort), December 2026.
"New" is uncached input plus output.

| Task | Runs each | Codex total input | xeode total input | Codex new | xeode new | Fewer new tokens |
| --- | --- | --- | --- | --- | --- | --- |
| Fix a bug | 2 | 158,084 | 27,315 | 16,546 | 7,124 | 57% |
| Add a feature | 2 | 159,306 | 14,273 | 14,634 | 4,890 | 67% |
| Fix a failing test, noisy output | 2 | 126,915 | 24,714 | 16,740 | 5,972 | 64% |
| Fix four bugs in Django's source | 2 | 1,038,679 | 173,262 | 47,155 | 22,478 | 52% |
| Add a field type across Django | 2 | 994,672 | 146,990 | 59,544 | 22,265 | 63% |
| Write a spreadsheet engine | 2 | 263,462 | 102,215 | 33,498 | 24,578 | 27% |
| Write a small programming language | 4 | 226,552 | 72,224 | 28,600 | 22,926 | 20% |
| Write a room booking web service | 4 | 411,326 | 142,879 | 44,716 | 29,550 | 34% |
| Write a small version control tool | 4 | 498,928 | 136,474 | 40,632 | 31,328 | 23% |

In these runs xeode's most expensive run of each task used fewer new tokens than Codex's
cheapest. That isn't guaranteed: an earlier version lost one run, and the model takes a
different path each time. Savings are smallest when most of the work is writing new code.

Hidden checks: Codex passed them all. One of xeode's four language runs failed 1 of 35; it
refused to add a new key to a map, which the prompt left open.

OpenAI doesn't publish how tokens map to plan limits. Repeat this with `bench/compare.py`;
it uses your allowance.

## Develop

    .venv/bin/pytest
    .venv/bin/python bench/offline.py
