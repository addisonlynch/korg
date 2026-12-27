# Ledger: <goal>

Written by the setup session, then by the lead only, in the same turn as what it records. Every number says whether it was
measured or estimated, and how many runs it is the mean of.

## Current best and next step

| | |
|---|---|
| **Best** | `best` = `<commit>` |
| **Its number** | <value and unit>, mean of <n> scores of this code: <x>x over the baseline |
| **Of that, ready to ship** | <the number without the changes that have open conditions, scored or, labelled so, estimated> |
| **Bench manifest** | `<sha256 of bench/MANIFEST.sha256>` |
| **Running now** | nothing |
| **Next step** | <one step> |

## Baseline

| Run | <main number> | <secondary> |
|---|---|---|

Mean <value>, spread <value>. **A gain under <x>% does not count.**

Where the cost goes: <the profile, by share>

Not covered by the test cases: <kinds>

## Ideas

States: open, testing, merged, ruled out, shelved.

| # | Idea | What disappears, and its share | Possible gain | Evidence | Cost to test | State |
|---|---|---|---|---|---|---|

## Experiments

Verdicts: open, merged, disproved, no gain, failed, near miss.

| # | Idea | Branch, commit | Scores | Result | Verdict | Time, tokens |
|---|---|---|---|---|---|---|

## Before it ships

| # | Condition, from the review | Who can meet it | Met by |
|---|---|---|---|

## Review queue

Near misses: what was lost, the likely cause, the cheapest repair.

## Ruled out

What was tried or dropped, why, and what would justify another look.

## Requests for <owner>

What, why, and what it blocks.
