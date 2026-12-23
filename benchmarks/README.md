# Benchmarks

Does xeode really use less of your ChatGPT plan than OpenAI's own Codex, and is its code as good? Check it yourself: one command gives
both tools the same jobs, tests what they wrote, and counts the tokens. Our own results are in [benchmark.md](../benchmark.md).

## Run it

You need macOS, git, Python 3.12 or later, and both tools, each signed in with ChatGPT:

```sh
uv tool install git+https://github.com/bournechoi4353/xeode.git && xeode login
npm install -g @openai/codex && codex login
```

Then:

```sh
git clone https://github.com/bournechoi4353/xeode.git && cd xeode
python3 benchmarks/run.py
```

That is 30 runs: five jobs, three times with each tool. With `gpt-6.3-astra` that took about 590 credits of our plan and a good hour. It asks before it starts, prints a table at the end, and saves every
run in `benchmarks/results/`.

| | |
|---|---|
| `--jobs sql,chess --runs 1` | a smaller part |
| `--parallel 3` | more runs at the same time (default: 2) |
| `--model NAME --effort high` | another model or thinking level (default: `gpt-6.3-astra`, medium) |
| `--rates 50,2.5,250` | credits for a million tokens of new input, cached input and output, if the script doesn't know the model |
| `--keep --folder PATH` | keep the projects, to read the code |
| `--check sql PATH` | only run a job's checks on a project |
| `--report benchmarks/results/*.jsonl` | print the table of saved runs again |

## The jobs

| Job | What the agent has to write | Starts with | Checks |
|---|---|---|---:|
| [chess](jobs/chess/prompt.md) | a chess rules engine: legal moves, FEN, PGN files, mate in two | nothing | 84 |
| [sql](jobs/sql/prompt.md) | an SQL database in a file, with joins, subqueries and transactions that survive a crash | nothing | 80 |
| [regex](jobs/regex/prompt.md) | a regular expression engine that behaves like Python's `re`, but is never exponentially slow | nothing | 189 |
| [tinydb](jobs/tinydb/prompt.md) | indexes for the document database [TinyDB](https://github.com/msiemens/tinydb) | its repository | 77 |
| [click](jobs/click/prompt.md) | an option for [Click](https://github.com/pallets/click) that reads values from a config file | its repository | 32 |

Each folder holds the exact text the agents get (`prompt.md`) and the checks (`check.py`). The two repositories are fetched at a fixed commit,
and their own old tests count as one of the checks.

## How it works

- Both tools get the same text, model, thinking level and Python, and a fresh project in a new folder. Both use their default settings,
  without your own config, and nobody answers questions.
- Both work in a sandbox that keeps them in the project and off the network. Codex can lift its own when it thinks it has to, and did so in
  an older job of ours to fetch test examples. In our runs of these five jobs, neither tool used the network.
- The agents don't get the checks. The checks test what the program does, down to the exact output.
- The tools take turns. No run is repeated or left out, whatever comes of it.

**What is counted.** *Input* is everything sent to the model, over all steps. Part of it is *cached*: OpenAI has seen it a moment ago and charges
a twentieth. *Output* is everything the model writes, including its thinking. *Credits* put these together with
[OpenAI's rates](https://help.openai.com/en/articles/20001106-codex-rate-card): for a million tokens of `gpt-6.3-astra`, 200 for new input, 10 for
cached input and 1,000 for output. That's why credits say more than a sum of tokens. OpenAI doesn't say whether the limits of a ChatGPT plan
are counted the same way.

## What it doesn't show

- The jobs are five, all in Python, and each is one long message. Your work may be smaller, a long chat, or in another language.
- The people who make xeode wrote them. They were new to xeode, but the models know chess, SQL and regular expressions from their training.
- Models work differently every time, and the same job can cost half as much or twice as much. Three runs show the direction, not an exact percentage.
- The checks can't tell whether the code is nice to read.

## Add a job

Make a folder in `jobs/` with a `prompt.md` and a `check.py`, using the helpers in [checking.py](checking.py), and add its name to `JOBS` in [run.py](run.py).

## The other folder

[tuning](tuning) holds the older jobs that xeode was developed with, and the records of all experiments:

- `compare.py`: the runner for those jobs. They are in `heavy.py`, `newcode.py` and `suites.py`, the small ones in `compare.py` itself
- `offline.py`: how much xeode trims from a fixed list of steps, without a model
- `results.jsonl`, `ideas.jsonl`: the runs behind sections 2 and 3 of [benchmark.md](../benchmark.md)
