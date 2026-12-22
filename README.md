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

    xeode                     open the app in the current project
    xeode -c                  open it on the latest chat
    xeode --plain             a plain scrolling prompt instead of the full-screen app
    xeode -p "fix the test"   handle one request and exit
    xeode --auto              don't ask before project edits and sandboxed commands
    xeode probe               check which token-saving options your account accepts

xeode fills the terminal window. This project's chats are on the left, the open chat is on
the right, and the message box is at the bottom. Click anything, or use the keys:

| | |
|---|---|
| Enter, Ctrl-J | send, new line. Messages sent while it works wait their turn |
| Esc | stop the work, or close a menu |
| Tab | go to the chat list: type to search, Enter to open, Ctrl-X to delete |
| Ctrl-N, Ctrl-B | new chat, hide or show the list |
| Page Up, Page Down, mouse wheel | scroll. Click "more" to unfold a long result |
| drag | select text and copy it |
| Y, A, N | answer a question: yes, always, no. Or type what to do instead |
| Ctrl-Q | quit |

The model and effort at the top right are menus. Narrow windows hide the chat list; Tab
shows it.

Type `/` for commands. The ones worth knowing first:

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
| `/rename NAME` | name the open chat |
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
- `/rewind` can't go back past a summary, or past a break of over 30 minutes in a longer
  chat: old output and code are then left out to save tokens. The full log is still kept.
- Whether images work depends on the model. A refused image is removed from the session.
- Session logs in `~/.xeode` contain your prompts and tool output, readable only by you.

## Compared with Codex

Averages for the same prompts, model and effort (`gpt-6.3-astra`, medium), December 2026.
Credits are worked out from OpenAI's [rate card](https://help.openai.com/en/articles/20001106-codex-rate-card):
200 per million uncached input tokens, 10 cached and 1,000 output. "New" is uncached input
plus output.

| Task | Runs (Codex / xeode) | Codex credits | xeode credits | Saved | Codex new tokens | xeode new tokens | Saved |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Fix a bug | 2 / 2 | 3.0 | 1.2 | 59% | 7,870 | 4,162 | 47% |
| Add a feature | 2 / 2 | 2.6 | 0.8 | 68% | 6,275 | 2,307 | 63% |
| Fix a failing test, noisy output | 2 / 2 | 2.2 | 1.0 | 53% | 6,012 | 3,925 | 35% |
| Rename an option across a package | 2 / 2 | 2.5 | 0.8 | 70% | 6,274 | 2,729 | 57% |
| Split a long file into three | 2 / 2 | 4.1 | 2.0 | 50% | 9,819 | 6,678 | 32% |
| Fix four bugs in Django's source | 2 / 3 | 7.8 | 3.3 | 58% | 16,932 | 10,539 | 38% |
| Add a field type across Django | 2 / 3 | 6.9 | 3.7 | 46% | 15,036 | 8,618 | 43% |
| Write a spreadsheet engine | 2 / 2 | 11.1 | 6.3 | 43% | 19,656 | 7,333 | 63% |
| Write a room booking web service | 2 / 2 | 11.8 | 8.7 | 27% | 21,752 | 15,922 | 27% |
| Write a small programming language | 2 / 2 | 9.8 | 7.4 | 24% | 17,672 | 8,577 | 51% |
| Write a small version control tool | 2 / 2 | 12.5 | 6.3 | 49% | 21,447 | 7,464 | 65% |

Over all eleven tasks that is 44% fewer credits and 47% fewer new tokens. In these runs
xeode's most expensive run of each task cost less than Codex's cheapest, and every run
passed its hidden checks. Neither is guaranteed: runs of the same task can differ by half,
and there are only a few of each.

Savings are smallest when most of the work is writing new code. These are single messages.
xeode saves part of its tokens by ending a turn without sending the last code back, and pays
for that code if you send another message.

A cheaper model saves more than any of this. `gpt-6.1-terra` costs an eighth as much per
token, and used in xeode it also passed the hidden checks in all 29 runs of these tasks.
Harder work may show a difference that these don't. OpenAI doesn't say whether what's included in a plan is counted at the same rates.
Repeat this with `bench/compare.py`; it uses your allowance.

## Develop

    .venv/bin/pytest
    .venv/bin/python bench/offline.py
