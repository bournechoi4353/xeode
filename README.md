<p align="center">
  <img src="docs/xeode.svg" width="108" height="108" alt="xeode geode logo">
</p>
<h1 align="center">xeode</h1>
<p align="center">
  Plan changes, review diffs and run tests in your terminal using your ChatGPT plan.
</p>
<p align="center">
  <img alt="Platform: macOS" src="https://img.shields.io/badge/platform-macOS-30303c?style=flat-square">
  <img alt="Python 3.12 or later" src="https://img.shields.io/badge/python-3.12%2B-a8b8ff?style=flat-square">
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-b8a8f8?style=flat-square"></a>
</p>
<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#command-reference">Commands</a> ·
  <a href="#safety-and-privacy">Safety</a> ·
  <a href="#benchmarks">Benchmarks</a> ·
  <a href="#development">Development</a>
</p>

<p align="center">
  <img src="docs/session.svg" width="100%" alt="xeode terminal showing project chats, a Python diff for blank searches, and passing pytest results">
</p>
<p align="center">
  <sub>Example session · Review a fix and its test results without leaving the terminal.</sub>
</p>

## Features

- **Plan before editing.** Ask xeode to trace a bug, review its proposed fix, then let it edit files and run tests.
- **Choose what the model sees.** Attach specific lines, files or screenshots. Set a test command so only failures go back to the model.
- **Track token usage.** Inspect the current context, see which steps used tokens and get a warning before large requests.
- **Organize project chats.** Search conversations, resume a session or ask a side question without changing the main conversation.
- **Recover from mistakes.** Undo file changes or rewind to an earlier message. See [checkpoint limits](#safety-and-privacy).

## Quick start

You'll need **macOS**, **Python 3.12 or later**, **Git** and a **ChatGPT account**. Requests count toward your plan's usage limits.

### 1. Install from source

```sh
git clone https://github.com/bournechoi4353/xeode.git
cd xeode
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
xeode login
```

Sign in with ChatGPT in your browser. xeode stores authentication tokens in macOS Keychain.
In a new terminal, run `source /path/to/xeode/.venv/bin/activate` with the path to your clone.

### 2. Open your project

```sh
cd /path/to/your/project
xeode
```

### 3. Try a first task

Enter `/plan`, then ask a question such as:

> Find where the CLI handles invalid options. Suggest a clearer error message and a regression test.

Review the plan and enter `/go` to start making changes. Press **Esc** to stop work or type `/help` to explore commands.

## Launch options

    xeode                     open the app in the current project
    xeode -c                  open it on the latest chat
    xeode --plain             a plain scrolling prompt instead of the full-screen app
    xeode -p "fix the test"   handle one request and exit
    xeode --auto              don't ask before project edits and sandboxed commands
    xeode probe               check which token-saving options your account accepts

With `-p`, anything needing approval is refused unless you add `--auto`.

## Keyboard and mouse controls

xeode fills the terminal window. This project's chats are on the left, the open chat is on
the right, and the message box is at the bottom. Click anything, or use the keys:

| Shortcut | Action |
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

## Command reference

Type `/` to browse the command menu. You can also mention files directly in a message.

| Input | Action |
|---|---|
| `@src/a.py`, `@src/a.py#20-45`, `@shot.png` | attach a file, some lines, or an image |
| `!command`, `!!command` | run it yourself; `!!` also shows the output to the model |
| `/plan`, `/go` | look without changing files, then carry out the plan (Shift-Tab toggles) |
| `/undo`, `/redo`, `/rewind` | reverse file changes, or go back to an earlier message |
| `/btw question` | ask something without adding it to the conversation |
| `/check pytest -q` | run after edits; only failures are sent to the model |
| `/why`, `/cost`, `/context` | what used the tokens, totals, and what is in context |
| `/map` | show a map of the code; `/map on` adds about 1,000 tokens to new sessions |
| `/model` | list models available to your account |
| `/rename NAME` | name the open chat |
| `/theme`, `/vim`, `/alerts` | colours, vim keys, and a bell or notification when work finishes |

## Configuration

xeode asks before a message that would send over 20,000 uncached tokens
(`warn_tokens` in the config).

Your own commands are Markdown prompts in `.xeode/commands/NAME.md` (shared with the
project) or `~/.xeode/commands/NAME.md`. `$ARGUMENTS` and `$1` to `$9` are filled in, and
a `description:` header is shown in the menu. Custom themes go in
`~/.xeode/themes/NAME.toml`, for example `accent = "1;35"`.

Put standing instructions in `AGENTS.md` and keep it short, since it is part of every
request. Settings are in `~/.xeode/config.toml`.

## Safety and privacy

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

## Benchmarks

Across 11 single-message coding tasks, xeode used **44% fewer estimated credits**
and **47% fewer new tokens** than Codex. The sample was small, and these estimates
do not measure your remaining ChatGPT allowance.

<details>
<summary>Task results, methodology and limitations</summary>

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

</details>

## Development

From the repository root with the virtual environment active:

```sh
python -m pip install -e '.[dev]'
python -m pytest
python bench/offline.py
```

See the [benchmark results](bench/results.jsonl) for individual runs.

## License

xeode is available under the [MIT License](LICENSE).
