# Every run

Each line of these files is one run: the job, the tool, the tokens, the time, and which checks failed. [benchmark.md](../../benchmark.md) is made
from them. One check was wrong and was [corrected after the runs](../../benchmark.md#the-check-we-corrected). Where that changed a score, the old one is still in the line, as
`before_correction`. To print the tables:

```sh
python3 benchmarks/run.py --report benchmarks/results/*.jsonl
```

The files in this folder hold the runs that count:

| File | Runs |
|---|---|
| `2026-12-23-0150-gpt-6.3-astra-medium.jsonl` | Codex, three times each job |
| `2026-12-23-0248-gpt-6.3-astra-medium.jsonl` | xeode, three times each job |
| `2026-12-23-0344-gpt-6.3-astra-low.jsonl` | xeode at low thinking, once each job |
| `2026-12-23-0607-gpt-6.2-sol-medium.jsonl` | the middle model in both tools, three times each job, with the published version of xeode |
| `2026-12-23-1528-gpt-6.1-terra-medium.jsonl` | the small model in Codex, medium thinking |
| `2026-12-23-1601-gpt-6.1-terra-medium.jsonl` | the small model in xeode, medium thinking, with the rules small models now get |
| `2026-12-23-1615-gpt-6.1-terra-low.jsonl` | the small model in both tools, low thinking |

## The other runs

While we measured, xeode still changed: we read how the runs went, found flaws and fixed them. All of these versions call themselves 0.2.0, because none of them was
released. Their runs are in [more](more), and none is left out:

| File in `more/` | Runs | What was wrong |
|---|---|---|
| `2026-12-23-0101-gpt-6.1-terra-low.jsonl` | the trial: both tools, once each job, with the checks as they were then | xeode left out most of the work |
| `2026-12-23-0150-gpt-6.3-astra-medium.jsonl` | xeode, three times each job | three flaws: see [the first set of runs](../../benchmark.md#the-first-set-of-runs) |
| `2026-12-23-0248-gpt-6.1-terra-low.jsonl` | xeode with the small model | it gave up on big jobs, and took a refusal of the sandbox for the user's no |
| `2026-12-23-0313-gpt-6.1-terra-low.jsonl`, `...-medium.jsonl` | the same with those refusals explained to the model | it still gave up on big jobs |
| `2026-12-23-0349-gpt-6.1-terra-low.jsonl`, `...-medium.jsonl` | the same, asked again after it had given up; stopped after four runs | xeode didn't ask again if the model blamed the sandbox |
| `2026-12-23-0353-gpt-6.1-terra-low.jsonl`, `...-medium.jsonl` | the same without that mistake | asking again helped only now and then |
| `2026-12-23-0406-gpt-6.1-terra-low.jsonl`, `...-medium.jsonl` | the same with other words for asking, which helped a lot | two runs lost all their work because the sandbox refused a script in `/tmp`, and one ended with a half-finished program that xeode took for finished |
| `2026-12-23-0425-gpt-6.1-terra-low.jsonl`, `2026-12-23-0426-gpt-6.1-terra-medium.jsonl` | the same with both of that fixed; stopped after eight runs | scripts in `/tmp` were still refused, because the folder of our test projects has `/tmp` in its name |
| `2026-12-23-0440-gpt-6.1-terra-low.jsonl`, `2026-12-23-0441-gpt-6.1-terra-medium.jsonl` | the same with that fixed too; stopped after seven runs | one run ended with nothing after three refusals in a row, and another try would have cost next to nothing |
| `2026-12-23-0428-gpt-6.3-astra-medium.jsonl` | a late version once more with the big model, once each job | nothing: this was to see whether it still does as well as in the main table |
| `2026-12-23-0553-gpt-6.3-astra-medium.jsonl` | the published version except for the last small things, once each job | nothing much: the same question again |
| `2026-12-23-0604-gpt-6.1-terra-low.jsonl` | both tools, only the TinyDB job, once each | nothing: a test of the script after its last change, so that Ctrl-C stops it |
| `2026-12-23-0445-gpt-6.1-terra-low.jsonl`, `2026-12-23-0447-gpt-6.1-terra-medium.jsonl` | the small model in xeode before it had rules of its own | these were published first, and used 51% more credits than Codex at medium thinking and 61% more at low |
| `2026-12-23-0230-gpt-6.1-terra-low.jsonl`, `2026-12-23-0313-gpt-6.1-terra-medium-codex.jsonl` | Codex with the small model, the first two sets | nothing was wrong with them: the tables now use Codex's runs of 15:28 and 16:15, from the same afternoon as xeode's |
| `2026-12-23-1513-gpt-6.1-terra-medium.jsonl` | a first try at rules of their own for small models; stopped after 19 runs | the model began with the smallest layer and ran tests in every step, and the SQL job fell to 11 and 14 of 80 |
| `2026-12-23-1528-gpt-6.1-terra-medium.jsonl` | xeode's half of that afternoon's pair, with the wording still half-way | the same weakness on the SQL job, 14 of 80 in one run. Codex's half of that run is the file of the same name in the folder above, and the tables use it |

What we changed is described under [cheaper models](../../benchmark.md#cheaper-models).
