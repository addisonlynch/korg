# Runbook: <goal>

For the lead, in `<loop folder>` on `<machine>`. `PLAN.md` holds the rules and wins over this file;
`LEDGER.md` holds the state. If either disagrees with what is on disk and sections 1 and 3 don't
cover it, stop and tell <owner>.

## 1. Resume

```sh
cd <loop folder>
cat PLAN.md LEDGER.md
git status --short && git log --oneline -5
git -C code log --oneline -5 best        # its head is the commit LEDGER.md names
git -C code worktree list
ls -t runs/scores | head
<command that lists any scorer or experiment still running>
bench/score check                        # and the manifest hash is the ledger's
```

- `best` is ahead of the ledger: a merge was not written down. Find its score and review, and add
  them. Without both, tell <owner>; do not reset the branch.
- `best` is behind the ledger, or `check` fails: stop and tell <owner>.
- Run `bench/score selftest` (<minutes>) when `bench/` was changed with approval, and at the
  start of an unattended run.

## 2. Rules that are easy to break

- Only the lead runs the scorer. It takes the lock itself, so wrapping it in `flock` deadlocks.
  Every other install, build, timing or heavy run, the lead's own included, starts with
  `<lock and cap prefix: flock <loops directory>/.lock, then what keeps it under the CPU and memory cap>`.
- Experiments may overlap; timings may not. Compare only numbers from the same scorer, inputs and
  manifest.
- When a stop ends the loop or part of its goal, tell <owner> in the same turn: <how to reach the
  owner while the loop runs>, and the ledger. Say what stopped, why, what goes on without it, and
  what would reopen it. Then go on with what is left.
- The lead never reviews its own change, and never edits the plan or `bench/`. It does only the
  loop: shipping a result, and any other work, gets its own session.
- Commits in `code/` are plain git commits on the loop's branches. The project's own commit and
  pull request rules apply when a result ships.
- Nothing is deleted but an experiment's worktree, once it is merged or ruled out.

## 3. Recover an interrupted experiment

A folder in `runs/scores/` without `result.json` counts for nothing: score again, in a new folder.
If its pane is still open (`rex block ls`), run `korg-pane wait` on it first, since it may still be
working, and close the pane before you start another experimenter. For the experiment itself, commit what its worktree holds as `WIP E###: interrupted`, then go by
what `runs/E###/` has:

| There is | Do |
|---|---|
| no `report.md` | start a fresh experimenter on the same branch and brief |
| `report.md`, not every score of step 4 | section 4, step 4 |
| every score, no `review.md` | section 4, the table in step 4 |
| `review.md`, not merged or ruled out | section 4, step 7 |

## 4. Run one experiment

1. Take the ledger's next step. Create `runs/E###/`, copy `prompts/brief.md` to `runs/E###/brief.md`, with the next
   number, and fill it in: the cheapest test that could disprove the idea comes first, and the
   rule has numbers. Add the ledger row as `open`.
2. `git -C code worktree add -b exp/E###-<name> .claude/worktrees/E### best`, then, with the
   prefix from section 2, `<command that installs dependencies in a worktree>`.
3. Start one fresh experimenter, never a fork of the lead, with `prompts/experiment.md` and the
   number filled in. `report.md` is written last, so it is the sign that the experiment is done.
   With `REX_BLOCK` set, start it in a pane <owner> can watch: save the filled-in prompt as
   `runs/E###/prompt.md`, run `korg-pane start E### runs/E###/prompt.md runs/E###/report.md
   --permission-mode <your own mode, never a wider one>`, then `korg-pane wait <pane>` as a
   background command. Its header defines the exits. 0 without `report.md`: `korg-pane send` asks
   for it once; still none is an interrupted experiment. 4: tell <owner> what it needs, and wait
   again with `--after` and the time it printed, or `--after silent`. 1: an interrupted experiment.
   2, from `start` too: stop and tell <owner>. Once the report is read, and before section 3 for an
   interrupted one, close the pane: `rex block close -s <pane> <pane>`.
4. If the report says to stop, go to step 5. Otherwise rebase the branch on `best` and score both:
   ```sh
   bench/score run exp/E###-<name> best --repeat 2 --label E###
   ```
   | Exit | Do |
   |---|---|
   | 0 | Compare the means. At least the ledger's smallest gain: step 6. Less: step 5 |
   | 1 | Repair, below, or step 5 |
   | 2 | Stop and tell <owner> |
   | 3 | Score again later, up to the plan's limit |
   | 4 | Add it to the ledger's review queue, then step 8 |
5. Disproved, no gain, or broken beyond the budget: write down why under Ruled out, and go to
   step 8.
6. A gain: start one fresh reviewer with `prompts/review.md`, the way step 3 starts an
   experimenter. It writes `review.md`. In a pane, save its prompt as `runs/E###/review-prompt.md`
   and run `korg-pane start E###-review runs/E###/review-prompt.md runs/E###/review.md` with step
   3's `--permission-mode`. Step 3's exits apply, with `review.md` for `report.md`, except that one
   which means an interrupted experiment means: close the pane and start one fresh reviewer. If that
   one fails too, stop and tell <owner>.
7. Merge, with or without conditions: when `best` has moved since the score, rebase and score again
   first, since two changes that pass alone can break a floor together. Then, with `best` checked
   out in `code/`, `git -C code merge --no-ff --no-edit exp/E###-<name>`, and copy each condition to
   the ledger's Before it ships. Repair: below, or step 5.
8. In the same turn: the ledger's experiment row, the idea's state, current best and next step,
   time and tokens. Commit the loop folder, then <how records leave the machine>. Once
   it is merged or ruled out, remove the worktree; the branch stays.

**Repair:** when the brief's budget has room, add what broke to the brief, rename `report.md` and
`review.md`, if there is one, to `report-<n>.md` and `review-<n>.md`, `n` the next unused number, and start a fresh experimenter on the same branch. Its result is scored and reviewed like the first.

After every third accepted change, profile `best` again and rank the ideas anew: the shares have
moved.

## 5. Finish

1. When `best` reaches the target, or the loop stops with something merged, freeze one candidate:
   tag it, and score it beside the baseline with `--repeat 3`. Leave out what a stop ended, and say so.
2. Tell <owner> what it gains and what it loses in the plan's product terms, which gains are bench
   only, and every open condition under Before it ships.
3. Write `NEXT-ROUNDS.md`: what each shelved idea had, why it stopped, and what was not tried.
4. Commit the records, then <how records leave the machine>. Then <where session transcripts go, after
   a scan finds no credential in them; or that they stay>. The result ships from its own session, by
   section 7.

## 6. Start unattended

Paste into a new session in `<loop folder>`, started in <permission mode>, since a permission prompt
with nobody there ends the run:

> /goal You are the lead of this loop. Read `PLAN.md`, `LEDGER.md` and `RUNBOOK.md`, resume from
> the runbook and run the self-test. Don't wait for my OK on experiments, reviews and merges to
> `best`. Run at most <N> experiments. Never change the plan, the floors or the scorer.
>
> The goal is met when <the target, as numbers, from the candidate's three scores>, with the score
> folders named in your final message and the ledger current. It is also met when you must stop early
> by the plan's "Stop when". Then write down what happened and stop. Don't work around it.

## 7. Ship

When <owner> has chosen what ships, paste into a new session in the project's checkout:

> /goal Ship <the changes> from the loop in `<loop folder>`, as its `PLAN.md` says under "Ships by".
> Meet each of their conditions in the ledger's Before it ships, or list it as open for me. Wire the
> change into the code production runs, not only what the bench calls, and score that form. Ship
> changes with different risks apart.
>
> The goal is met when each pull request is open with its score and its open conditions, and the
> ledger says what shipped and what did not. Don't merge.
