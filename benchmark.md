# Benchmarks

## DeepSWE v1.1 — latest 20-task run

Xeode solved **18/20** tasks versus **16/20** for Codex. Xeode used **4.0% less uncached input**, **40.1% fewer estimated credits** overall and **46.8% fewer credits per solve**, including failed attempts. Most of the credit difference came from sending fewer cached tokens.

| Metric | Codex | Xeode |
|---|---:|---:|
| Tasks solved | 16/20 (80%) | 18/20 (90%) |
| Uncached input tokens | 1,110,764 | 1,066,514 |
| Cached input tokens | 45,189,797 | 12,091,334 |
| Output tokens | 246,173 | 217,023 |
| Estimated credits | 920.22 | 551.24 |
| Estimated credits per solve | 57.51 | 30.62 |
| Illustrative USD | $23.01 | $13.78 |
| Illustrative USD per solve | $1.44 | $0.77 |

Both agents solved 15 tasks. The other five are below. A solve requires passing every new and regression test.

| Task | Codex | Xeode | Xeode new tests | Xeode regression tests |
|---|---|---|---:|---:|
| `eicrud-keyset-pagination-cursor` | Fail | Fail | 8/14 | 168/168 |
| `igel-persist-feature-schema` | Fail | Pass | 24/24 | 2/2 |
| `koota-deferred-mutation-buffer` | Fail | Pass | 71/71 | 128/128 |
| `koota-query-predicates` | Pass | Fail | 41/43 | 172/172 |
| `sqlfmt-create-table-ddl-formatting` | Fail | Pass | 32/32 | 1273/1273 |

We compared [20 new Xeode runs](benchmarks/results/deepswe/full20b.jsonl) with the [20 earlier Codex runs](benchmarks/results/deepswe/fresh20.jsonl) on the same tasks. Both used `gpt-6.3-astra` at medium effort. We used these tasks during development. This is neither a held-out evaluation nor the full 113-task suite.

Per million uncached input, cached input and output tokens, respectively, we estimated 200, 10 and 1,000 credits or an illustrative $5, $0.25 and $25. Neither estimate measures account charges. Percentages use unrounded totals.

## DeepSWE v1.1 — six-task follow-up

Xeode solved **6/6** tasks and Codex solved **5/6**. Xeode used **29.4% less uncached input** and **48.9% fewer estimated credits**. Including the failed Codex attempt, Xeode used **57.4% fewer credits per solve**.

| Metric | Codex | Xeode |
|---|---:|---:|
| Uncached input tokens | 338,827 | 239,184 |
| Cached input tokens | 14,617,166 | 3,569,232 |
| Output tokens | 80,864 | 67,016 |
| Estimated credits | 294.80 | 150.55 |
| Estimated credits per solve | 58.96 | 25.09 |
| Illustrative USD | $7.37 | $3.76 |

The two input columns below count **uncached tokens**. A task passes only if all new and regression tests pass. Xeode passed 2,237 of 2,237 tests. Codex missed two new tests and two regression tests on `sqlfmt`.

| Task | Codex input | Xeode input | Codex | Xeode |
|---|---:|---:|---|---|
| `mnamer-daemon-watch-lifecycle` | 31,163 | 29,601 | Pass | Pass |
| `ytt-jsonpath-query-api` | 32,472 | 23,451 | Pass | Pass |
| `boa-hierarchical-evaluation-cancellation` | 66,008 | 45,096 | Pass | Pass |
| `valibot-recursive-schema-composition` | 67,613 | 54,120 | Pass | Pass |
| `sqlfmt-create-table-ddl-formatting` | 67,296 | 34,624 | Fail | Pass |
| `koota-query-predicates` | 74,275 | 52,292 | Pass | Pass |

We compared one new Xeode run per task (`focus63`) with earlier Codex runs (`match63` for the first three rows, `fresh20` for the last three). Both used `gpt-6.3-astra` at medium effort. [All 12 grades and token counts](benchmarks/results/deepswe/focus63.jsonl). We selected these tasks to check token savings. Three overlap with the 20-task sample, so the results should not be pooled or treated as a score on all 113 tasks.

We estimated credits at 200 per million uncached input tokens, 10 per million cached input tokens and 1,000 per million output tokens. The dollar example independently uses the sidebar defaults of $5, $0.25 and $25 per million, respectively. Neither estimate measures account deductions or subscription savings. Percentages use unrounded totals.

## DeepSWE v1.1 — 20-task smoke test

The [README's 20-task comparison](README.md#earlier-20-task-comparison) uses a later Xeode run (18/20) against the same Codex baseline. The original paired run below is preserved separately.

Xeode solved **17 of 20 tasks** and Codex solved **16**. Xeode used **20.67% fewer credits** overall and **25.34% fewer credits per solve**, counting the cost of unsuccessful runs too.

| Agent | Solved | Pass rate | Total credits | Credits per solve |
|---|---:|---:|---:|---:|
| Xeode | 17/20 | 85% | 729.98 | 42.94 |
| Codex | 16/20 | 80% | 920.22 | 57.51 |

Both agents used `gpt-6.3-astra` at medium reasoning effort. Each ran once per task in this fresh comparison. [All 40 grades and token counts](benchmarks/results/deepswe/fresh20.jsonl) are included. Both agents solved 14 tasks, only Xeode solved three, only Codex solved two, and neither solved one.

We used these tasks to improve Xeode before this run. The one-task lead is not evidence of an advantage on unseen tasks. This is not the full 113-task benchmark.

## Original Python benchmarks

Does xeode really use less of your ChatGPT plan than OpenAI's own Codex, and is its code as good? Here is everything we measured,
including what went wrong. To check it yourself, run [one command](benchmarks/README.md).

For work on existing projects, see the [18-task DeepSWE comparison](#5-deepswe-v11). The five jobs below measure writing new code.

**In short:** On five jobs of writing new code, xeode used about half the credits that Codex used with the same model: 66 instead of 129 for one round of all five, or 49% less. Every single run of xeode was cheaper than every run of Codex on the same job. Both tools passed every hidden check in all of their 15 runs. That is after we had corrected [one check that was wrong](#the-check-we-corrected): before, xeode had 13 of 15.

The smaller the model, the less is saved. With `gpt-6.2-sol` xeode used 25% fewer credits. With the small `gpt-6.1-terra`, at medium thinking, it used 32% fewer credits and
passed 93% of the checks, Codex 94%. At low thinking it saved nothing: see [cheaper models](#cheaper-models).

What to keep in mind:

- We make xeode, and we wrote the jobs. All of them are in Python.
- Two or three runs per job show the direction, not an exact percentage. Models work differently every time.
- Credits are OpenAI's price for the tokens. OpenAI doesn't say whether the limits of a ChatGPT plan are counted the same way.

### The words in the tables

- **Input** is everything sent to the model, over all steps. An agent sends the whole conversation again with each step.
- **Cached** is the part of the input that OpenAI has seen a moment ago. It costs a twentieth.
- **Output** is everything the model writes, including its thinking.
- **Credits** put these together with [OpenAI's rates](https://help.openai.com/en/articles/20001106-codex-rate-card). A million tokens of `gpt-6.3-astra`
  cost 200 credits as new input, 10 as cached input and 1,000 as output.
- **Checks** test what the finished program does. The agents never get them.

We compare credits, because a sum of tokens would flatter us: in the runs below, xeode used 93% fewer tokens in all. But most of Codex's tokens are cached input, which costs next to nothing.
By credits, it is 49%.

## 1. Five new jobs

Every job is about writing new code: three programs from nothing, and a big feature for each of two open-source libraries.
We wrote the jobs on 22 December 2026, when xeode's token saving was finished, and their checks before the first run that counts.
The jobs weren't changed afterwards, and of the checks only [one that was wrong](#the-check-we-corrected). (xeode itself did change: see [the first set of runs](#the-first-set-of-runs).) Both tools got the same text, model (`gpt-6.3-astra`), thinking level (medium) and Python, with
their default settings, and had to finish without help. The texts, the checks and the script are in [benchmarks](benchmarks), every run is in
[benchmarks/results](benchmarks/results).

| Job | | Input | of it cached | Output | Credits, average and each run | Minutes | Checks passed in each run |
|---|---|---:|---:|---:|---|---:|---|
| Chess rules engine | Codex | 185,069 | 170,575 | 8,334 | **12.9** (12.3, 13.9, 12.6) | 3.2 | 84, 84, 84 of 84 |
|  | xeode | 12,820 | 5,684 | 7,132 | **8.6** (7.5, 9.1, 9.2) | 2.5 | 84, 84, 84 of 84 |
| SQL database | Codex | 601,648 | 571,961 | 18,923 | **30.6** (27.8, 29.0, 34.9) | 7.3 | 80, 80, 80 of 80 |
|  | xeode | 27,316 | 12,369 | 16,496 | **19.6** (19.2, 21.1, 18.4) | 5.7 | 80, 80, 80 of 80 |
| Regular expression engine | Codex | 1,035,073 | 1,001,146 | 18,524 | **35.3** (28.6, 38.6, 38.8) | 7.9 | 189, 189, 189 of 189 |
|  | xeode | 41,464 | 24,192 | 13,289 | **17.0** (15.3, 19.1, 16.5) | 4.9 | 189, 189, 189 of 189 |
| Indexes for TinyDB | Codex | 680,767 | 642,529 | 10,659 | **24.7** (26.0, 25.2, 23.1) | 4.5 | 77, 77, 77 of 77 |
|  | xeode | 33,725 | 13,144 | 5,467 | **9.7** (9.2, 10.9, 9.1) | 2.0 | 77, 77, 77 of 77 |
| Config files for Click | Codex | 726,769 | 687,690 | 11,140 | **25.8** (28.1, 24.4, 25.1) | 4.7 | 32, 32, 32 of 32 |
|  | xeode | 55,528 | 30,186 | 5,330 | **10.7** (10.0, 11.9, 10.3) | 2.0 | 32, 32, 32 of 32 |
| **All five** | Codex | 3,229,325 | 3,073,902 | 67,580 | **129.4** | 27.5 | 15 of 15 runs passed every check |
|  | xeode | 170,853 | 85,575 | 47,715 | **65.6** | 17.0 | 15 of 15 runs passed every check |

- xeode used 49% fewer credits: 33% on the chess engine, 36% on the database, 52% on the regular expressions, 61% on TinyDB and 59% on Click.
  It saves more on work in an existing project, where an agent looks around a lot, than on programs from nothing, which are mostly code that has to be written either way.
- The main reason is the number of steps, because every step sends the whole conversation again. By the logs, Codex took about 21 steps for a job, xeode 3.5 on average.
- xeode was also faster: 17 minutes for one round of all five, Codex 27.
- Not in these numbers: when we made the runs, the 3D mode was a separate install. Now it comes with xeode, and a hint about it adds 72 tokens to the start of every chat.
  By the rates above that makes about 0.1 credits more for one round of all five. We worked this out and didn't measure it.

### The check we corrected

One of the 189 checks for the regular expressions was wrong, and we saw it only after the runs. It tries the replacement `\g<b>` when the pattern has no group `b`. The job says that every
replacement that `re` refuses raises `rex.error`. But here Python's own `re` raises an `IndexError`, and the check took nothing else. So a program that did what the job says failed it.

Now the check takes both errors. The text of the job is still the same. We ran all 189 checks again on the saved programs of both tools, from every run after [the trial](#the-trial), and no other
result changed. This is how many runs passed everything before and now:

| | Codex | xeode |
|---|---:|---:|
| `gpt-6.3-astra`, the table above | 15 → 15 of 15 | 13 → 15 of 15 |
| `gpt-6.3-astra`, [the first set of runs](#the-first-set-of-runs) | the same runs | 12 → 14 of 15 |
| `gpt-6.3-astra`, two later rounds and one with [less thinking](#cheaper-models) | no runs | 12 → 15 of 15 |
| `gpt-6.2-sol`, under [cheaper models](#cheaper-models) | 13 → 15 of 15 | 12 → 15 of 15 |

In the main table the correction helps only xeode. With `gpt-6.1-terra` some runs of both tools have one more check, but none passes everything because of it.
The old scores are still in the [saved runs](benchmarks/results), as `before_correction`.

### The first set of runs

On 23 December 2026 both tools did the five jobs three times each. xeode needed 47% fewer credits than Codex, and 14 of its 15 runs
passed every check:

| Job | | Input | of it cached | Output | Credits, average and each run | Minutes | Checks passed in each run |
|---|---|---:|---:|---:|---|---:|---|
| Chess rules engine | xeode | 12,961 | 3,009 | 7,790 | **9.8** (9.5, 9.5, 10.4) | 2.7 | 84, 84, 84 of 84 |
| SQL database | xeode | 29,840 | 19,527 | 15,372 | **17.6** (17.8, 20.6, 14.5) | 5.4 | 80, 80, 80 of 80 |
| Regular expression engine | xeode | 34,320 | 17,542 | 13,626 | **17.2** (17.9, 16.3, 17.3) | 4.9 | 189, 189, 189 of 189 |
| Indexes for TinyDB | xeode | 73,424 | 48,771 | 7,926 | **13.3** (13.0, 9.2, 17.8) | 2.9 | 77, 76, 77 of 77 |
| Config files for Click | xeode | 55,762 | 32,649 | 5,235 | **10.2** (9.0, 11.5, 10.1) | 2.0 | 32, 32, 32 of 32 |
| **All five** | xeode | 206,307 | 121,499 | 49,949 | **68.1** | 18.0 | 14 of 15 runs passed every check |

Then we read xeode's 15 runs step by step and found three flaws. None is specific to these jobs:

- A check such as `pytest | tail -5` counted as passed although tests had failed, because only the end of the pipe was looked at. One run of TinyDB
  ended too early because of it and failed a hidden check.
- `cat tinydb/{table,queries}.py` wasn't recognized as reading because of the braces. Its output was cut, and the model had to ask again.
- A patch was refused because one of its lines stands in the file twice, though the order of the changes left only one place for it. The model
  wrote the whole patch again.

We fixed them and gave xeode the jobs again. Those are its runs in the table above. Codex's runs are the same in both comparisons. A repeat that we had started before the last fixes was stopped before any of its runs had finished.

After the runs in the main table, xeode changed again: first for [small models](#cheaper-models), then in small things such as `/undo`, keys and line endings. To see whether that
changed anything here, two later versions did the five jobs once more each. The first took 62 credits, the second 66, and all ten runs
passed every check. The second is the version we published, except for two messages at the very first start,
and for log files with names like `/tmp/test-$$.log`: the sandbox refused one in the Click job, which cost a step, and now they work.

### The trial

Before the runs that count, we tried the script once with a cheap model, `gpt-6.1-terra` at low thinking. xeode did badly:

| Job, one run each | Checks passed by Codex | Checks passed by xeode | Credits, Codex | Credits, xeode |
|---|---:|---:|---:|---:|
| Chess rules engine | 84 of 84 | 84 of 84 | 1.3 | 0.9 |
| SQL database | 50 of 80 | 8 of 80 | 1.2 | 0.4 |
| Regular expression engine | 113 of 188 | 3 of 188 | 1.8 | 0.2 |
| Indexes for TinyDB | 77 of 77 | 2 of 77 | 1.3 | 0.2 |
| Config files for Click | 30 of 32 | 2 of 32 | 2.1 | 0.2 |

xeode had left out most of the work and said so, or not even that. That led to three changes in xeode, described [below](#what-we-made-more-expensive-on-purpose).
They have nothing to do with these five jobs in particular, and they make xeode more expensive, not cheaper. But it means that xeode wasn't
completely new to the jobs. How the small model does now is under [cheaper models](#cheaper-models).

The trial also showed mistakes of ours. A few checks asked for more than the text did, and we corrected them, except for [one that we saw only later](#the-check-we-corrected). And Codex passed 30 checks of the
Click job with a library that it had copied from a folder of pip, so the texts now say "write it yourself".

## 2. The jobs xeode was developed with

These are the jobs we watched while building xeode, so it is tuned to them. That makes them a weaker proof than the new jobs above.
We publish them because they show what kind of work saves how much.

`gpt-6.3-astra`, medium thinking, December 2026, single messages, hidden checks. The numbers in brackets are the single runs.

| Job | Codex | xeode before 0.2.0 | xeode 0.2.0 | 0.2.0 against Codex |
|---|---|---|---|---:|
| Fix a bug in HTTPX | 3.0 (3.2, 2.8) | 1.2 (1.1, 1.4) | 1.2 (1.3, 1.1, 1.2) | −61% |
| Add a property to HTTPX | 2.6 (2.6, 2.6) | 0.8 (0.8, 0.8) | 1.0 (0.9, 1.3, 0.9) | −61% |
| Find one failure in 1,500 noisy tests | 2.2 (2.1, 2.2) | 1.0 (1.1, 0.9) | 1.0 (0.9, 1.2, 0.9) | −54% |
| Rename an option across HTTPX | 2.5 (2.9, 2.1) | 0.7 (0.8, 0.7) | 0.8 (0.7, 0.7, 1.0) | −68% |
| Split a long module | 4.1 (4.2, 4.1) | 2.0 (1.7, 2.4) | 2.9 (3.1, 3.0, 2.5) | −31% |
| Four regressions in Django | 7.8 (8.8, 6.8) | 3.3 (2.5, 3.5, 3.9) | 3.6 (3.7, 3.9, 3.3) | −53% |
| Colour fields for Django | 6.9 (6.7, 7.1) | 3.7 (3.9, 3.4, 3.9) | 4.6 (4.8, 4.4, 4.6) | −33% |
| Spreadsheet engine | 11.1 (10.7, 11.5) | 6.3 (6.1, 6.4) | 7.3 (6.3, 8.7, 6.8) | −34% |
| Room booking web service | 11.8 (12.5, 11.2) | 8.7 (8.0, 9.4) | 9.7 (9.9, 10.1, 9.0) | −18% |
| Interpreter for a small language | 9.8 (10.0, 9.6) | 7.4 (7.1, 7.7) | 7.5 (7.2, 7.6, 7.9) | −23% |
| Small version control tool | 12.5 (12.4, 12.7) | 6.3 (5.9, 6.8) | 7.0 (6.8, 7.1, 7.1) | −44% |
| **All** | **74.4** | **41.6** | **46.6** | **−37%** |

Version 0.2.0 needs a little more than the one before it. That is on purpose: see [what changed on purpose](#what-we-made-more-expensive-on-purpose).

- **Editing saves most, writing least.** A fix or a rename is mostly looking around, and that is where an agent wastes tokens. A new
  program is mostly code that has to be written either way.
- With `gpt-6.2-sol`, nine of these jobs (all but the rename and the split) took 44% fewer credits in xeode than in Codex, with 24 runs each.
  That was an early xeode, of 21 December 2026, and we haven't repeated it. One of its runs failed one of 35 checks. All of Codex's runs passed.
- Every run is in [results.jsonl](benchmarks/tuning/results.jsonl), and the jobs are in [benchmarks/tuning](benchmarks/tuning).

### Two big jobs with public test suites

We used these to find out whether xeode finishes big jobs. The checks are the 652 examples of the
[CommonMark specification](https://spec.commonmark.org/0.31.2/) and 1,205 cases of the
[official JSON Schema tests](https://github.com/json-schema-org/JSON-Schema-Test-Suite).

| Job | Codex | xeode 0.2.0 | 0.2.0 against Codex |
|---|---|---|---:|
| Markdown to HTML, 652 checks | 22.6 (23.8, 21.4) | 15.4 (14.8, 15.9) | −32% |
| JSON Schema validator, 1,205 checks | 19.8 (20.0, 19.5) | 11.8 (11.4, 12.1) | −41% |
| **All** | **42.3** | **27.1** | **−36%** |

For the Markdown job Codex fetched those 652 examples from the web and tested its program with them, in both runs. xeode's commands have
no network unless you allow it, so it worked from what the model knows and missed one or two.

### Cheaper models

The model matters more than the tool. In the night of 22 December 2026 we gave the 11 practice jobs to cheaper models, all in xeode:

| Model, medium thinking | Runs that passed all checks | Credits compared with `gpt-6.3-astra` |
|---|---|---:|
| `gpt-6.2-sol` | 25 of 25 | about −60% |
| `gpt-6.1-terra` | 29 of 29 | about −85% |

These jobs were easy enough for all three. The five new jobs aren't. Both tools did them three times with each of the two cheaper models.
The tables show the passed checks of each run and the average credits.

**`gpt-6.2-sol`**, medium thinking, with the published version of xeode:

| Job | Checks passed by Codex | Checks passed by xeode | Credits, Codex | Credits, xeode |
|---|---|---|---:|---:|
| Chess rules engine | 84, 84, 84 of 84 | 84, 84, 84 of 84 | 5.5 | 3.7 |
| SQL database | 80, 80, 80 of 80 | 80, 80, 80 of 80 | 10.8 | 10.3 |
| Regular expression engine | 189, 189, 189 of 189 | 189, 189, 189 of 189 | 13.5 | 12.9 |
| Indexes for TinyDB | 77, 77, 77 of 77 | 77, 77, 77 of 77 | 12.9 | 8.3 |
| Config files for Click | 32, 32, 32 of 32 | 32, 32, 32 of 32 | 13.4 | 6.9 |
| **All five** | **100%**, 15 of 15 runs passed all | **100%**, 15 of 15 runs passed all | **56.1** | **42.2** |

xeode used 25% fewer credits: 33% on the chess engine, 36% on TinyDB and 48% on Click, but only 4% on the database and on the regular
expressions. With this model xeode wrote as much as Codex did, about 118,000 tokens in one round, and writing is most of the price.

In xeode, one round of the five jobs took 42 credits with `gpt-6.2-sol` and 66 with `gpt-6.3-astra`, and with both, every program passed all checks. So this is the model to try first.

**`gpt-6.1-terra`**, the smallest of the three, medium thinking:

| Job | Checks passed by Codex | Checks passed by xeode | Credits, Codex | Credits, xeode |
|---|---|---|---:|---:|
| Chess rules engine | 84, 84, 84 of 84 | 84, 84, 84 of 84 | 1.6 | 1.0 |
| SQL database | 74, 70, 74 of 80 | 72, 59, 75 of 80 | 2.0 | 1.4 |
| Regular expression engine | 185, 178, 147 of 189 | 170, 159, 168 of 189 | 2.4 | 1.5 |
| Indexes for TinyDB | 77, 77, 77 of 77 | 77, 77, 77 of 77 | 2.0 | 1.7 |
| Config files for Click | 32, 32, 32 of 32 | 32, 32, 32 of 32 | 1.6 | 0.9 |
| **All five** | **94%**, 9 of 15 runs passed all | **93%**, 9 of 15 runs passed all | **9.5** | **6.5** |

xeode used 32% fewer credits and passed 25 checks fewer out of 1,386. At low thinking the two come out level:

| Job | Checks passed by Codex | Checks passed by xeode | Credits, Codex | Credits, xeode |
|---|---|---|---:|---:|
| Chess rules engine | 84, 84, 84 of 84 | 84, 84, 84 of 84 | 1.3 | 1.0 |
| SQL database | 74, 19, 46 of 80 | 75, 8, 12 of 80 | 1.3 | 1.4 |
| Regular expression engine | 165, 127, 128 of 189 | 182, 179, 165 of 189 | 1.5 | 1.7 |
| Indexes for TinyDB | 77, 77, 77 of 77 | 77, 77, 75 of 77 | 1.7 | 2.0 |
| Config files for Click | 32, 32, 32 of 32 | 32, 32, 32 of 32 | 1.5 | 1.2 |
| **All five** | **82%**, 9 of 15 runs passed all | **86%**, 8 of 15 runs passed all | **7.3** | **7.2** |

#### Why the small model used to cost more

Until this version `gpt-6.1-terra` got the same rules as the big models, and in the first published runs it used 51% more credits than Codex
at medium thinking and 61% more at low. Two things caused almost all of it:

- **"One patch with the whole change."** The rules ask every model to look once and then send the whole change as a single patch. The small
  model answered that this was too much for one response, or wrote a small part of it and said so. xeode then asked for the rest, up to eight
  times, and every one of those rounds sends the whole conversation again. It was needed in 17 of 30 runs. The rounds did bring more of the
  job, but the last ones bought a handful of checks for a full round's price.
- **Commands wrapped in JSON.** This model writes its files with shell commands rather than patches, and those went through the same JSON
  arguments as every other tool, where every line break and quote is escaped. Over our runs that is about 9% more tokens for the same command,
  and the model also wrote shorter, weaker files inside the escaping.

So models named in `small_models` now get rules and a `run` tool of their own (`SMALL_RULES` in `prompts.py`):

- A change to a project that already has code, or something small and new, is still one patch with its tests.
- A big new program is written one file per step with `cat > FILE <<'EOF'`, starting with the files the request is mostly about, and with no
  tests until all of it is written. That is close to how the same model works in Codex, and it stops the "this is too much" answers.
- Commands reach the model as plain text instead of JSON arguments.

Asking for the rest is kept, because it still pays: it costs 0.2 to 0.35 credits and brings 5 to 21 more checks. It is now needed in 3 of the
15 runs instead of more than half of them. The bigger models never needed it and their rules did not change, so their tables above still hold.

**How far to trust this.** We read the weak runs of these same five jobs to find the two causes above, so the jobs are not independent of the
fix. The new wording was worked out on eight other jobs before we ran these five again: on those it came out about 6% cheaper than Codex on
big new packages with 6% more checks passed, cheaper on a change inside an existing project, and about half the price on small jobs. Codex's
runs in the medium table are from the same afternoon and were not run again. So this comparison is weaker than the main one. Every version we
tried, the worse ones included, is in [more](benchmarks/results/more).

**Where it still loses.** At low thinking xeode is level with Codex rather than cheaper: the model gives up sooner there, so more rounds go on
asking for the rest. The SQL job goes badly for both tools at low thinking, and worse for xeode: 8 and 12 of 80 checks in two runs, against
Codex's 19 and 46. At medium the one weak run is the middle SQL run, 59 of 80.

**Less thinking** saves little with the big model. One round of the five jobs with `gpt-6.3-astra` at low thinking took 57 credits in xeode instead of 66, and all five
passed every check.

## 3. What saves tokens, and what doesn't

In the night of 22 December 2026 we tried 53 ideas in 508 runs with `gpt-6.3-astra` at medium thinking. Most did nothing. A single run
can be 50% cheaper by luck alone, so an idea needed several runs, or a replay from the same saved state, before we believed it.
The runs are in [ideas.jsonl](benchmarks/tuning/ideas.jsonl); the names in brackets are the ones used there. Two starts that failed on
a typing mistake of ours are left out.

### Kept

| Idea | What happened |
|---|---|
| The model sends its change, the test command and its closing message in one step. If the tests pass, the turn ends without another request (`ending`) | −33% on small jobs, between +8 and −25% on larger ones, measured with `gpt-6.2-sol` |
| Shorter built-in rules, 760 tokens instead of 1,100 (`short`) | −14%. A first version also dropped the words "tests for each requirement", and then a build failed 3 of 34 checks, so they came back |
| One edit for many files (`many`) | −88% on a rename across a package |
| Code is moved by its line numbers and not written again (`copy`, `moves`) | −50% on splitting a file |
| Patches that differ from the file only in blank lines are accepted (`forgive`) | 26 of 636 patches had been refused for this, at about 1,700 tokens each. Too rare to show in the averages |
| After a break of 30 minutes, when OpenAI's cache is gone, a short record made by code replaces the history (`break-record`) | −27% in one project, −4% in another |
| The model is told which `AGENTS.md` files exist (`quiet`) | It had searched for them in 250 of 791 commands. Now it doesn't |
| The model is told that commands can't open network ports | −25% on a web service |
| Tests for edge cases only for new features, one short test for a fix (`aim`) | No clear difference, and all 24 runs passed |

### No effect that we could measure

- **What the model writes:** new files without `+` signs (`bare`), less context in patches (`thin`), tests as one table (`tables`), all actions as plain lines without JSON (`line`), no optional arguments (`sparse`), a closing message of 12 words (`brief`), sending only the correction of a failed patch (`keep`), patches that say "after this function" (`places`), adding missing imports by code (`imports`).
- **What the model is told:** the price of a token (`price`), a running count of its tokens (`meter`), a list of files and versions at the start (`facts`), which common tools are missing (`machine`), "look twice at most" (`once`), "nothing changed since your last step" (`still`).
- **What it gets back:** no line twice (`dedupe`), a shorter list of passing tests (`tests`), the code at failing lines (`wound`), new files as an outline (`outline`, `echo2`), a longer fixed start so that new chats hit the cache (`warm`).

### Worse

| Idea | What happened |
|---|---|
| Low thinking (`low`) | −6 to −20%, but one of 7 runs failed a hidden check |
| Code in a shorthand that a cheap model writes out (`shorthand`) | Failed 3 of 3 |
| Tests that were just written go back as names only (`echo`) | The model forgot what its code did: both runs failed |
| Asking for the design with the least code (`lean`) | More expensive |
| The code of names in the request is attached (`located`), an index of where they are defined (`index`), search results with their function (`where`) | Nothing, or more expensive |
| More room for the output of commands that only read (`roomy`) | 5.8 credits instead of 3.5 on fixing bugs in Django: the model asks for more |
| Code goes back as an outline at the next message (`fold`) | +6% over four pairs from the same saved state: the model reads its files again |
| An outline in place of code right after it was written | +8% |

### Saves, but isn't built in

Letting `gpt-6.3-astra` plan and a cheaper model write halved the credits at best. With `gpt-6.1-terra` as the writer, 3 of 69 runs failed (`writer-terra`, `hand-terra`
and others), one of them with a tool that could overwrite a user's file. With the still smaller `gpt-6-luna`, 8 of 25 failed. And `gpt-6.1-terra` alone is cheaper still.

### What we made more expensive on purpose

Version 0.2.0 gives up some of these savings, because finishing the job matters more. In the [trial](#the-trial) with a small model, xeode left out most
of four jobs that Codex did much better, for three reasons:

- File contents were cut to about 1,000 tokens, and the model gave up on code that it couldn't see. Commands that only show files may now fill 10,000 tokens.
- The built-in rules asked for few steps and few words, and the model took that as leave to do only a part. They now ask for everything first.
- Nothing noticed when the model itself wrote that something was missing. xeode now asks for the rest, for as long as the answers bring more of it, at most four times.
  Small models have since got rules of their own and need the asking far less often: see [cheaper models](#cheaper-models).

On the eleven practice jobs this costs about 12% more credits than before. All 33 runs passed, as they did before.

## 4. How much trimming does by itself

[offline.py](benchmarks/tuning/offline.py) replays a fixed list of seven steps, among them two test runs and three reads of files, without a model. With xeode's limits, 44,358 tokens
are sent over all steps. Without them it's 229,159. That is 81% less, for this list. It says nothing about Codex, which has limits of its own.

## 5. DeepSWE v1.1

In an earlier run of [DeepSWE](https://deepswe.datacurve.ai/), both tools received grades on **18 of 113 tasks** using `gpt-6.3-astra` at medium reasoning effort. These are all 18 paired results from that run, not a full-suite score.

| Tool | Solved | Pass rate | Total credits | Credits per solve |
| --- | ---: | ---: | ---: | ---: |
| Codex | 15/18 | 83.33% | 899.47 | 59.96 |
| xeode | 12/18 | 66.67% | 342.00 | 28.50 |

xeode used **61.98% fewer credits** (557.47 fewer) and solved **three fewer tasks**. Its cost per solve was **52.47% lower**, counting credits spent on failed attempts.

We estimated credits from token counts: 200 per million uncached input tokens, 10 per million cached input tokens and 1,000 per million output tokens. These are not measured plan deductions. Totals use unrounded costs.

On the **12 tasks both tools solved**, xeode used **59% fewer credits**. This comparison leaves out tasks where xeode was cheaper but failed.

<details>
<summary>Every task</summary>

| Round | Task | Codex | xeode | Cheaper by | Solved by |
| ---: | --- | ---: | ---: | ---: | --- |
| 1 | true-myth | 17.3 | 16.1 | 7% | both |
| 1 | testem | 30.2 | 10.5 | 65% | both |
| 1 | tengo | 30.5 | 12.2 | 60% | both |
| 1 | adaptix | 25.5 | 13.5 | 47% | both |
| 1 | igel | 20.6 | 8.5 | 59% | neither |
| 1 | koota | 56.0 | 42.4 | 24% | neither |
| 1 | opa | 81.8 | 1.8 | 98% | Codex |
| 1 | dynamodb conditional | 87.2 | 27.8 | 68% | both |
| 1 | fd | 20.3 | 8.4 | 59% | both |
| 1 | eicrud | 37.7 | 10.8 | 71% | Codex |
| 2 | valibot | 52.1 | 33.2 | 36% | both |
| 2 | sqlfmt | 57.0 | 28.2 | 50% | neither |
| 2 | dynamodb lazy schemas | 167.3 | 50.4 | 70% | both |
| 2 | optique | 100.1 | 27.8 | 72% | Codex |
| 2 | langchain | 39.5 | 18.6 | 53% | both |
| 2 | claude-code-by-agents | 15.8 | 6.2 | 61% | both |
| 2 | kysely | 32.0 | 13.6 | 58% | both |
| 2 | fastapi | 28.7 | 12.2 | 58% | both |

</details>
