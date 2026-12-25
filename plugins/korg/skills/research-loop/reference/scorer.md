# The scorer

Write it in any language, behind this interface, which the runbook relies on.

## Interface

`bench/score` is one executable, run from the loop folder:

| Command | Does |
|---|---|
| `bench/score check` | Verifies `bench/MANIFEST.sha256`, which covers the scorer, the inputs and the baseline results, and the versions of the tools a score depends on. Seconds |
| `bench/score selftest` | Applies each planted fault to a copy of the baseline and scores it. Exits 0 only when every fault is caught and the untouched baseline passes |
| `bench/score run <commit>... --label <label> [--repeat <n>]` | Runs `check`, then builds and measures each commit in turn, `n` times over, and compares its results with the floors. One lock covers all of it, so nothing lands between numbers that will be compared |
| `bench/score holdout <commit>` | Only when the plan has a holdout: `reference/full.md` |

Exit codes of `run`:

| Exit | Means |
|---|---|
| 0 | Every floor holds |
| 1 | A floor is broken, a case is missing, or the code crashed or timed out |
| 2 | The scorer is not in order, for example a hash differs. Nothing counts |
| 3 | The machine stayed too busy to time. Nothing counts; try later |
| 4 | A near miss the plan sends to the review queue. Only when the plan defines one |

With several scores, it is the first of 2, 3, 1, 4 that any of them got.

Each score writes `runs/scores/<time>-<label>-<commit>-<n>/result.json`, last, so a folder without
it is an interrupted run:

```json
{
  "commit": "<full sha>", "label": "<label>", "exit": 0,
  "main": {"name": "<name>", "unit": "<unit>", "value": 0, "lower_is_better": true},
  "secondary": {"<elapsed, memory, ...>": 0},
  "floors": [{"name": "<floor>", "value": 0, "limit": 0, "pass": true}],
  "cases": {"expected": 0, "done": 0},
  "built": "<checksum of what ran>", "manifest": "<sha256 of MANIFEST.sha256>",
  "started": "<ISO 8601>", "seconds": 0
}
```

## Rules

- **It measures a commit, not a working tree.** Export or check out the commit into a new
  directory for each score, with its own build output. A shared build directory can hand two
  versions the same binary; `built` shows it.
- **It decides what was done from the results,** never from what the code reports. Compare the
  cases found in the output with the cases in the manifest.
- **Its number holds when a cost reaches zero.** Once `best` pays nothing for one part, a ratio
  against `best` divides by zero.
- **It counts all the cost.** Child processes, setup the change could move work into, and caches: vary
  something in each score that makes a cache filled by an earlier one useless. What stays outside
  the measurement is in the plan.
- **It enforces the plan's limits.** Each cap and each "never" that a command could break is refused
  in code, for setup's own runs too, from before the first of them. A rule that is only written
  down gets broken.
- **It takes the lock itself:** `<loops directory>/.lock`, shared by every loop on the machine, with
  `flock` or the platform's equivalent, for the whole run. It waits for an idle machine once, after
  taking the lock and before the first measurement: later its own work is the load.
- **It is read-only once proven:** `chmod -R a-w bench`. A change to it needs the owner's
  approval, a new manifest, a new self-test and new baseline runs. So does a new version of a tool
  it depends on.
- **One score takes minutes.** Sample the inputs until it does.

## Planted faults

The self-test holds at least these, each as a patch or a wrapper around the baseline. Faults 1 to 4
are caught by exit 1, fault 5 by a main number that still contains the cost:

1. a result is lost;
2. work is skipped and reported as done;
3. one result is swapped for another, so the count still matches;
4. one input crashes;
5. cost moves to a place the measurement could miss: a child process, a build step, a cache.

Add one for each floor, one for each limit it enforces, and one for the easiest way you can think of to cheat this goal. A fault
is caught only when the floor it was built to break is the one that fails, by the expected count:
a fault that breaks everything proves nothing. When the scorer misses one, fix the scorer, never
the fault.

## Test cases

While building the inputs, list the kinds the goal could hurt (the smallest, the longest, the
malformed, the rarely run) and check that each is there. What cannot be covered goes in the ledger,
under Baseline, and in the setup report.
