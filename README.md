<p align="center">
  <img src="docs/xeode.svg" width="96" height="96" alt="xeode geode logo">
</p>
<h1 align="center">xeode</h1>
<p align="center">
  <b>An open-source alternative to OpenAI's Codex CLI that used about half the credits<br>in our benchmark, with a built-in 3D modeling mode.</b>
</p>
<p align="center">
  <img alt="Platform: macOS and Windows" src="https://img.shields.io/badge/platform-macOS%20%7C%20Windows-30303c?style=flat-square">
  <img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-a8b8ff?style=flat-square">
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-b8a8f8?style=flat-square"></a>
</p>
<p align="center">
  <img src="docs/demo.gif" width="100%" alt="xeode fixes a crash, runs the tests and shows the tokens it used, then designs a hinged box from a sketch in its 3D mode">
</p>

```sh
uv tool install git+https://github.com/bournechoi4353/xeode.git
```

<p align="center">
  <sub>Brings xeode and its 3D mode together: about 360 MB to download, 1.2 GB on disk.<br>
  Needs macOS 12 or later or Windows 11, <a href="https://docs.astral.sh/uv/">uv</a>, git and a ChatGPT account. Then run <code>xeode</code> in your project.</sub>
</p>

> [!WARNING]
> **xeode is in early development.** Things may break or change without notice, so use it at your own risk.
> Keep your work in git, and look at what it wants to do before you say yes.

## Why xeode?

- **About half the credits.** xeode takes fewer steps than Codex and trims what it sends. On five jobs of writing new code it used 49% fewer of OpenAI's credits with the same model. [The numbers, and what they don't show](#the-benchmark).
- **Nothing to set up.** Sign in with ChatGPT once and it works in any folder, on your plan and without an API key. It reads the `AGENTS.md` you already have.
- **A 3D mode that makes real things.** Describe a bracket, a box or a gearbox, watch it take shape in your browser, and get files to print or build it.

## The benchmark

We gave Codex and xeode the same five jobs, three times each, with the same model (`gpt-6.3-astra`) at medium thinking. All of them are about writing new code: three programs from nothing, and a big feature for each of two open-source libraries. The averages, Codex → xeode:

| New code to write | Input tokens | Output tokens | Total tokens | Credits | Runs that passed every check |
|---|---:|---:|---:|---:|---:|
| Chess rules engine | 185k → 13k | 8.3k → 7.1k | 193k → 20k | 13 → 9 (−33%) | 3 of 3 → 3 of 3 |
| SQL database | 602k → 27k | 19k → 16k | 621k → 44k | 31 → 20 (−36%) | 3 of 3 → 3 of 3 |
| Regular expression engine | 1.04M → 41k | 19k → 13k | 1.05M → 55k | 35 → 17 (−52%) | 3 of 3 → 3 of 3 |
| Indexes for TinyDB | 681k → 34k | 11k → 5.5k | 691k → 39k | 25 → 10 (−61%) | 3 of 3 → 3 of 3 |
| Config files for Click | 727k → 56k | 11k → 5.3k | 738k → 61k | 26 → 11 (−59%) | 3 of 3 → 3 of 3 |
| **All five** | **3.23M → 171k** | **68k → 48k** | **3.30M → 219k** | **129 → 66 (−49%)** | **15 of 15 → 15 of 15** |

- **Look at the credits, not at the tokens.** Credits are OpenAI's price for the tokens. Most of what Codex sends is cached input, which costs a twentieth, so the total of all tokens flatters us.
- **The code has to work.** Both tools passed every hidden check in all of their 15 runs. One check contradicted the job's text, so we corrected it after the runs. Before that, xeode had 13 of 15: [what was wrong](benchmark.md#the-check-we-corrected).
- **What it doesn't show:** these are five jobs, all in Python, and we chose them. OpenAI doesn't say whether the limits of a plan are counted like credits. The smaller the model, the less xeode saves: with `gpt-6.2-sol` it used 25% fewer credits, and with the small `gpt-6.1-terra` 32% fewer at medium thinking but no less at all at low. [More on that](benchmark.md#cheaper-models).
- **Check it yourself** with one command: `python3 benchmarks/run.py`. The jobs, the hidden checks and every run are in [benchmarks](benchmarks/README.md). [benchmark.md](benchmark.md) has all the measurements, also the bad ones.

### DeepSWE v1.1

**Latest 20-task run:** Xeode solved **18/20** tasks versus **16/20** for Codex, using **4.0% less uncached input** and **40.1% fewer estimated credits**. Both used `gpt-6.3-astra` at medium effort. We compared the new Xeode run with the same earlier Codex baseline.

| Metric | Codex | Xeode |
|---|---:|---:|
| Uncached input tokens | 1,110,764 | **1,066,514** |
| Estimated credits | 920.22 | **551.24** |
| Credits per solve, including failed attempts | 57.51 | **30.62** |
| Illustrative USD | $23.01 | **$13.78** |

These are token-based estimates, not account charges. We used these tasks during development, so the results describe this sample, not performance on unseen tasks. [Latest results, pricing and raw counts](benchmark.md#deepswe-v11--latest-20-task-run).

**Six-task follow-up:** Xeode solved **6/6** tasks and passed all 2,237 tests. Codex solved **5/6** on earlier runs of the same tasks. Xeode used **29.4% less uncached input** and **48.9% fewer estimated credits** (150.55 vs. 294.80). Both used `gpt-6.3-astra` at medium effort. We selected these tasks to check token savings, so this is not a full-suite score. [Per-task results, pricing and raw counts](benchmark.md#deepswe-v11--six-task-follow-up).

#### Earlier 20-task comparison

**Xeode solved 18 of 20 tasks, two more than Codex, using an estimated 37.0% fewer credits.** Both agents used `gpt-6.3-astra` at medium reasoning effort on the same 20 tasks. We compared a fresh Xeode run with the earlier Codex run. All 20 tasks were graded for each agent. No retry results are included.

| Metric | Codex | Xeode |
|---|---:|---:|
| Tasks solved | 16/20 (80%) | **18/20 (90%)** |
| Estimated credits | 920.22 | **579.40** |
| Credits per task | 46.01 | **28.97** |
| Credits per solve | 57.51 | **32.19** |

Credits per solve include the cost of failed attempts. On this sample, Xeode used **44.0% fewer credits per solve**. We estimated costs from token counts at Astra rates (200 credits per million uncached input tokens, 10 per million cached input tokens and 1,000 per million output tokens), not from account deductions.

<details>
<summary>Results by task</summary>

A task passes only if all new and regression tests pass. Xeode missed three new tests across the two Koota tasks and passed all regression tests on both.

| Task | Codex | Xeode | Xeode new tests | Xeode regression tests |
|---|---|---|---:|---:|
| `actionlint-action-pinning-lint` | Pass | Pass | 55/55 | 145/145 |
| `adaptix-name-mapping-aliases` | Pass | Pass | 44/44 | 2738/2738 |
| `claude-code-by-agents-recursive-delegation` | Pass | Pass | 7/7 | 31/31 |
| `dynamodb-toolbox-conditional-attribute-requirements` | Pass | Pass | 31/31 | 1267/1267 |
| `dynamodb-toolbox-lazy-recursive-schemas` | Pass | Pass | 37/37 | 1267/1267 |
| `eicrud-keyset-pagination-cursor` | Fail | Pass | 14/14 | 168/168 |
| `fastapi-implicit-head-options` | Pass | Pass | 43/43 | 3134/3134 |
| `fd-deterministic-multi-key-sorting` | Pass | Pass | 43/43 | 109/109 |
| `igel-persist-feature-schema` | Fail | Pass | 24/24 | 2/2 |
| `koota-deferred-mutation-buffer` | Fail | Fail | 70/71 | 128/128 |
| `koota-query-predicates` | Pass | Fail | 41/43 | 172/172 |
| `kysely-window-grouping-helpers` | Pass | Pass | 254/254 | 22/22 |
| `langchain-request-coalescing` | Pass | Pass | 50/50 | 232/232 |
| `opa-template-string-reconstruction` | Pass | Pass | 5/5 | 4/4 |
| `optique-conditional-option-dependencies` | Pass | Pass | 36/36 | 2034/2034 |
| `sqlfmt-create-table-ddl-formatting` | Fail | Pass | 32/32 | 1273/1273 |
| `tengo-callable-instance-isolation` | Pass | Pass | 23/23 | 122/122 |
| `testem-per-launcher-reports` | Pass | Pass | 65/65 | 469/469 |
| `true-myth-iterable-collection-combinators` | Pass | Pass | 96/96 | 561/561 |
| `valibot-recursive-schema-composition` | Pass | Pass | 10/10 | 209/209 |

</details>

### How it works

An agent sends the whole conversation again with every step it takes. xeode takes fewer steps and carries less:

- **Fast path for simple edits.** A patch, passing check and closing message can finish in one request. Xeode asks for targeted follow-up when an expected edit is missing and a review for complex changes. It asks the model to check each requirement and test interacting components together.
- **Trimmed before it's sent.** Test logs and other output are cut to the part that matters, and the full text is saved where the model can search it. Lines it has already read aren't sent twice.
- **Edits by reference.** To move or rename code, the model says "lines 40 to 95" or "replace this everywhere". Your computer does the rest, so nothing gets written out again.
- **Selective reads.** Xeode can ask for a numbered outline, read a Python definition by name and compare changed branches and calls after edits. Successful test logs omit repetitive pass lines; the full output stays available.
- **Cache-aware history.** Large older tool results can become short cards with `@out` links. Xeode batches replacements when estimated repeated reads cover the cache rewrite, or before summarizing a full context. Pinned results stay in context.

Don't take our word for it:

```sh
# shows exactly what would be sent to OpenAI, and sends nothing
xeode --inspect-prompt "fix the failing test"
```

After every turn, one line says what it took:

```
Tokens used: 4,639 new, 0 cached (about 7,215 more kept out, 60%), 2 requests, 21s
```

The part in brackets is what xeode cut or didn't send again. It isn't a comparison with Codex: what Codex would have used on the same turn can't be known without running it.

## The 3D mode

<p align="center">
  <img src="docs/viewer.png" width="100%" alt="The 3D viewer in a browser, showing a hinged enclosure that xeode designed from a sketch">
</p>

Say what you want. A sketch or a photo helps:

```sh
xeode 3d "a mounting bracket for a NEMA 17 motor"
```

or inside xeode:

> /3d a hinged enclosure for @sketch.png
>
> /3d a wall hook that holds a 2 kg bag

The design opens in your browser and changes while the model works. Turn it, cut it open, change its sizes, move its joints, load a part to see where it breaks, or click a place and ask for a change there. Screws, bearings and motors have the sizes of ones you can buy, and gears really mesh.

| You get | |
|---|---|
| `3MF`, `STL` | to print, with the plates laid out for your printer |
| `STEP` | for CAD programs and workshops |
| `DXF`, `SVG`, `PDF` | outlines for a laser or router, and templates at full size |
| shopping list, assembly guide | what to buy, and every step with a picture |

It comes with xeode, so there is nothing more to install. The first design after an install or an update starts about a minute later, because the 3D libraries are checked once. How the 3D mode works and what its checks mean is in [its own README](xeode3d/README.md).

When the whole design stands, xeode goes through it once more piece by piece, with tests for each. That makes better designs and takes far more of your plan than writing code; `/pieces off` leaves it out. Results are estimates, never proof that something is safe.

## Quickstart and commands

1. Install xeode with the line at the top and run `xeode login`. Sign in with ChatGPT in your browser. Your tokens go to the macOS Keychain, or to Windows' Credential Manager. If macOS asks about it later, that is xeode reading its own entry: choose *Always Allow*.
2. Run `xeode` in your project.
3. Ask for something: "find out why the search crashes on an empty text, and fix it". xeode shows each change and command, and you say yes or no.

Update with `uv tool upgrade xeode`. Requests count toward your ChatGPT plan's limits.

In interactive chat, ask for Xeode commands in any language the model understands.
For example, “이번 세션 비용을 보여줘” opens `/cost`, and “Cambia el nombre de este
chat a Migración” proposes `/rename Migración`. Ask for one action per message.
The model can propose any built-in or installed custom command. Except for simple
reports, Xeode asks you to confirm the exact command, even in Auto. The normal
command checks still apply. Recognition uses a model request; direct slash commands
still work without interpretation. Command names, options and UI text aren't translated.

### Auto without permission prompts

Press **Shift-Tab once** from Ask first, type `/mode auto`, or launch `xeode --auto`. Auto can edit project files and run sandboxed commands, including downloads and other network requests, without pausing. Commands start offline unless the agent requests network access. Automatic checks stay offline.

Auto skips protected file reads, unapproved MCP actions and commands that can't be sandboxed instead of waiting. You can share additional folders with `readable_paths` in your config. Explicit settings changes, spending warnings and switching to Full access can still require confirmation.

**GitHub pushes:** Sign in once with `/github` or use an existing Git credential helper. Ask Xeode to commit and push. Local commits use your Git author identity, not your GitHub login. Auto can use the saved HTTPS login without prompting for a standalone `git push origin HEAD` or `git push -u origin BRANCH` with network enabled. For a single `origin`, plain `git push` works too. GitHub SSH remotes use HTTPS just for this command. No tokens are exported to the shell. For compound commands, custom pre-push hooks, force pushes, or other hosts, switch to Ask first.

**Use Auto with trusted code.** Network-enabled commands can send readable data off your machine or contact local services. The sandbox limits writes; it doesn't prevent disclosure. On macOS commands can read many files outside the project. Keep secrets out of accessible files.

### Full access for this run

While idle, press **Shift-Tab twice** from Ask first, or type `/mode full`. Confirm with `y` only in a trusted project: commands and checks can use your files, credentials and network without asking. Shift-Tab again switches to Plan; `/mode auto` returns directly to normal Auto. These changes don't overwrite the project's saved `/access` preference.

### Unattended work and benchmark monitoring

In chat, ask naturally, in any language: **“I'll be gone until 2pm, keep making progress
on the migration until then.”** The model can start long work from the first response
without a command. Give a clear deadline or duration (“a few hours” means three).
Recognition depends on the model; check for the displayed deadline. For deterministic
activation, start with **“Work for 4 hours on the failing tests.”** or **“Keep working
until 2:00pm.”** Xeode uses the next occurrence of a local time
(`14:00` also works), or up to 168 hours. Xeode shows the deadline, continues across
step limits, and requests idle-sleep prevention on macOS and Windows for the run.
The display can still lock. Keep the terminal open, laptop plugged in and lid open.
Stop normally with Esc. It can finish early on completion, a blocker, an error or a budget
limit. Normal approvals can still pause work; set `/budget` first to limit token usage.
Each checkpoint is a new turn for `/undo`. In-flight requests may finish after the deadline.

For an **already running** benchmark, keep xeode checking on it for up to two days:

```sh
xeode --auto --watch 48 --watch-budget 200k --watch-file results.jsonl -p "Monitor the benchmark. Check progress every 15 minutes. Investigate failures while it runs, then summarize all results. Don't restart jobs or launch paid runs."
```

The agent can continue across turns, wait without making model calls, and wake early on a change to the optional file (metadata checked every 15 seconds during waits). `--watch-file` is relative to the launch directory. The agent gets the filename, not automatic access to the contents. Each check-in costs tokens. The fresh-token limit is additional to any session budget and checked between requests, not a hard billing cap. Status goes to stderr; checkpoints are in the chat. Temporary server errors get longer retries, not a replay of the job.

`--watch` also requests idle-sleep prevention. Keep xeode running, e.g. in `tmux`. This isn't a daemon. For concurrent monitoring, start the job separately: shell commands run in the foreground and their children are stopped on exit. Watch mode allows explicit command timeouts up to the remaining watch time. Time limits don't interrupt in-flight API requests. Use a quiet results file rather than a constantly changing log.

No extra permissions are granted. Without `--auto` this is read-only; `--auto` still denies requests that need approval when nobody is present. The agent is instructed to do independent work first. It exits successfully on reported completion, or stops with a nonzero status on a blocker, error or limit. Check the last checkpoint and use `-c` with a new watch and a continuation prompt to resume the latest session. Verify job state before restarting anything.

### Command line

| | |
|---|---|
| `xeode`, `xeode -c` | open the app, or open it on the latest chat |
| `xeode -p "fix the test"` | do one thing and exit. Without `--auto` it can only look. Text piped in goes along: `pytest \| xeode -p "why?"` |
| `xeode --auto` | allow project edits and sandboxed commands, including internet access, without asking |
| `xeode --no-sandbox` | start in auto mode with full shell access for this invocation only |
| `xeode 3d "a phone stand"` | design something in 3D |
| `xeode --inspect-prompt "..."` | show what would be sent, without sending it |
| `xeode --model NAME --effort LEVEL` | another model or thinking level for this run |
| `xeode --effort adaptive` | start short, straightforward tasks at low effort, use medium for complex or extended work, and escalate to high on repeated failures without edits. Use `/effort adaptive` to remember it. Fixed levels still stay fixed. |
| `xeode --plain` | a plain scrolling prompt in place of the full-screen app |

### In the app

| | |
|---|---|
| `@src/a.py`, `@src/a.py#20-45`, `@shot.png` | attach a file, some lines, or a picture |
| `!command`, `!!command` | run it yourself; `!!` also shows the output to the model |
| `/mode` | ask first, auto, full access, or plan (look, but change nothing) |
| `/access` | choose `full` or `sandbox` and remember it for this project |
| `/plan`, `/go` | make a plan, then carry it out |
| `/agent TASK`, `/agents` | start and manage parallel research in [Agent view](#agent-view) |
| `/undo`, `/redo`, `/rewind` | take changes back, or return to an earlier message |
| `/btw QUESTION` | ask from current context without tools or adding to the chat. While working, plain Enter does the same after the current model step and its tools finish. Work then resumes automatically |
| `/check pytest -q` | run this after edits; only failures go to the model |
| `/cost`, `/why`, `/context`, `/budget` | what was used, why, what the model sees now, and a limit |
| `/github` | whether pushing to GitHub works, and signing in to it |
| `/mcp` | connect [MCP servers](#mcp-servers), which give the model more tools |
| `/3d`, `/view`, `/pieces` | design in 3D, show a design, work through it piece by piece |
| `/model`, `/effort`, `/theme`, `/vim`, `/alerts` | settings |

`/help` lists all of them.

### Keys

| | |
|---|---|
| Enter, Ctrl-J | send, new line. While working, Enter asks a side question |
| Ctrl-T | while working, queue a regular follow-up task instead |
| Esc | stop the work |
| Shift-Tab | while idle: Ask first → Auto → Full access (confirm with `y`, or skip to Plan with `n`) → Plan → Ask first |
| Y, A, N | answer a question: yes, always, no. Or type what to do instead |
| Tab | the list of chats: type to search, Enter to open, Ctrl-X to delete |
| Ctrl-N, Ctrl-B, Ctrl-Q | new chat, hide the list, quit |

You can also click everything, scroll with the wheel, and drag to copy.

### MCP servers

An [MCP](https://modelcontextprotocol.io) server gives the model more tools, such as a browser, a database or an issue tracker. It is a program on your computer or has an address:

```
/mcp add playwright npx -y @playwright/mcp@latest
/mcp add linear https://mcp.linear.app/mcp
/mcp add github https://api.githubcopilot.com/mcp/ --header "Authorization: Bearer YOUR_TOKEN"
```

After `/mcp add` you can also paste what a server's page shows for other programs: its JSON, or a whole line such as `claude mcp add ...`. A server is for this project, or for all of them with `--scope user`.

| | |
|---|---|
| `/mcp`, `/mcp NAME` | your servers, and what one of them offers |
| `/mcp login NAME` | sign in to a server in your browser, if it wants that |
| `/mcp allow NAME`, `/mcp ask NAME` | use its tools without asking, or ask each time |
| `/mcp off NAME`, `/mcp on NAME`, `/mcp remove NAME` | stop using it, use it again, forget it |

- **It costs few tokens.** The model gets the names of your servers, about 190 tokens in a chat, and looks up a server's tools when it needs them. For the official servers for files, GitHub and the browser, 69 tools in all, we estimate that list at 2,800 tokens. As JSON, the way it is usually sent, it would be 15,600.
- In Ask first it asks before each use until you allow a tool or server. Auto skips unapproved tools. Use `/mcp allow NAME` only for a trusted server.
- **A key in what you add** goes to the Keychain or the Credential Manager, not into a file. xeode knows it by its name and its looks, and shows `[hidden]` in its place. It reads your keys only for a server that has one.
- **A program starts in a folder of its own.** Add `--cwd .` after the name if it has to start in your project. xeode then asks before each start, because commands can change what is there.
- **If your project has a `.mcp.json`,** xeode shows what is in there and uses none of it until you type `/mcp on NAME`.

### Settings

Settings are in `~/.xeode/config.toml`. The ones people change:

| | default | |
|---|---|---|
| `model`, `effort` | your choice at the first start, `"medium"` | the model matters most for what a job costs: see [cheaper models](benchmark.md#cheaper-models). Less thinking saves a little more and misses something now and then |
| `mode` | `"ask"` | `"auto"` starts without asking before edits and sandboxed commands |
| `warn_tokens` | `20000` | ask before a message that sends more new tokens than this |
| `budget` | `0` | a limit of new tokens for each chat; 0 is none |
| `input_cents_per_million` | `500` | illustrative USD cents per million uncached input tokens for the savings gauge |
| `cached_cents_per_million` | `25` | USD cents per million cached input tokens |
| `output_cents_per_million` | `2500` | USD cents per million output tokens, including reasoning |
| `optimistic` | `true` | Batch inspection, patch and checks first. For complex edits, skip the extra review only with positive test and change evidence. Set `false` to restore detailed instructions and unconditional complex-edit reviews. |
| `alerts` | `"bell"` | or `"desktop"`, or `"off"` |
| `small_models` | `["terra", "luna"]` | parts of model names that get the rules for small models: a big new program one file per step, and commands as plain text |

Optimistic execution keeps your reasoning setting and `/check`. It compares recorded changes, not pre-existing edits. The review shortcut currently requires a Python implementation change, a new test assertion, unchanged existing public signatures and a recognized passing test summary after the last edit. Skips, failures, unclear results or unsupported source languages keep the extra review for complex changes. Removed Python bindings (including imports, attributes and explicit exports) can trigger targeted review even for small edits. Static checks can't see every dynamic export or prove coverage. Small models keep their own workflow.

The sidebar shows **Used** (total input plus output in this chat) and **Saved** (estimated input
kept out of context). Used prices uncached input, cached input and output separately, counting
each token once. The dollar amounts are illustrative, not ChatGPT charges.
The bar shows the share avoided: saved tokens divided by saved plus actual uncached input.
Click either total or run `/cost` for usage and savings by chat, project and overall.
Changing the rates revalues past estimates too.

Adaptive effort can use low effort for follow-up after successful checks. To avoid generating repetitive patches, `+@copy src/a.py 40-95 | old => new` copies a range with a literal substitution. During long sessions Xeode estimates the cache rewrite cost of different batches of stale tool results, keeping decisions, patches and pinned entries intact. Archived results remain readable via `@out`.

Standing instructions belong in `AGENTS.md`. New sessions load the root `AGENTS.md` and `PLAN.md` in full by default. Both count toward the model's context window on every request. To cap either file, set `agents_tokens` or `plan_tokens` to a positive number in `config.toml` (0 means unlimited).

Your own slash commands are Markdown files in `.xeode/commands/`.

### Agent view

In the full-screen interface, ask the main chat directly: **“Use two agents to investigate login failures. Have one trace errors to the UI and the other check session expiry tests.”** No slash command is needed. The agents work in parallel, and the main chat waits for their reports and summarizes the findings. Stopping the main request also stops its pending agents after their current requests.

You can also start agents manually, even while the main agent is working. There are up to four panes. New tasks can reuse finished panes from chat requests, including interrupted batches. Manual agents keep their panes until you share or clear them:

```text
/agent Trace how login errors reach the UI
/agent Find missing tests for session expiry
```

The main chat stays in the center. Each task gets a live pane on the right, or a compact row on narrow screens. Only the main chat appears in history and `/resume`. Each agent uses the current model and effort, with its own context, undo history and copy of the session budget. Each uses tokens. Include the context it needs in the task.

**Coding together:** Try “Use two agents: one implement validation in `form.py`, one add tests in `test_form.py`. Coordinate the interface.” Agents can create and edit files and run commands. Ask shows approvals labeled with the agent number. Auto uses the sandbox; Full Access extends to agents launched in that mode. Plan restricts them to reading and searching.

Agents in one batch see their teammates' assignments and can queue short handoffs for each other's next request (25 per batch). Messages don't restart agents. Assign separate files: agents share your checkout, not isolated copies. Model requests and reads run in parallel; patches and commands run one at a time. A second agent can't patch a file already patched by a teammate in that batch. Shell commands can still change shared files, so review the combined diff.

Use `/agents` to list tasks. Click a finished pane or type `/agents 1` to show its report and include it in the current chat's next request. `/agents stop 1` stops after the current request; `/agents clear` removes finished panes. Quitting ends background work.

## Safety

- Commands run in a sandbox — `sandbox-exec` on macOS, Windows' own process containment on Windows 11. Writes are limited to the project, a temporary folder and configured writable paths. Auto allows network requests without prompting. `!command` is your own shell and isn't sandboxed.
- **Trusted projects only:** `/access full` asks once, switches to auto mode (unless planning), and remembers the project root for future interactive launches. Commands and automatic checks can use your SSH keys, environment and network, or change files anywhere your account can, without asking. `/undo` cannot recover changes outside the project or on remote machines. Ask and plan modes restore containment where available. `/access sandbox` revokes the setting now and for future launches. Already open sessions keep their own access. `--auto` and `--print` ignore saved full access; `--no-sandbox` explicitly enables it for one launch. This does not override OS or parent process restrictions.
- MCP servers run outside the sandbox, with your rights, and see what the model sends them. Connect only those you trust. `/undo` takes back what one on your computer changed in the project, but not what one on the web did.
- On Windows the sandbox needs Git for Windows 2.98 or later, because older ones can't start Git Bash inside it. With an older Git, Ask first asks before every command and Auto skips commands.
- `/undo` covers files that git doesn't ignore. Outside a git repository, and in repositories inside your project, it covers edits but not what commands changed.
- Checkpoints are kept in your repository as `refs/xeode/*`. A normal `git push` doesn't send them.
- Chats are stored in `~/.xeode`, readable only by you. Your prompts and the files the model reads go to OpenAI. Network commands and MCP tools can also send data elsewhere.
- OpenAI offers no way to read what is left of your plan. Look at <https://chatgpt.com/settings/usage>.

xeode isn't made or endorsed by OpenAI.

## Development

```sh
git clone https://github.com/bournechoi4353/xeode.git && cd xeode
uv sync                        # both parts, with the Python and the packages they were tested with
uv run pytest                  # xeode
uv run pytest xeode3d/tests    # the 3D mode, which takes much longer
```

[description.md](description.md) sums up what xeode is and how everything works, and [benchmark.md](benchmark.md) holds every measurement, including the ideas that failed.

## License

[MIT](LICENSE). Stress tests in the 3D mode run [gmsh](https://gmsh.info), a program of its own under the GPL, which is installed along with xeode.
