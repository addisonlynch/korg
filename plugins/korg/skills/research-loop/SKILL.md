---
name: research-loop
description: Set up a long-running agent loop that improves one measured number over many experiments (test time, a job's CPU or memory, a query's cost) - a plan, a scorer that catches planted faults, a ledger of ranked ideas and a runbook - then stop. Use when the user wants to set up a research loop, hill climb or optimization loop, or invokes /korg:research-loop. Not for one known fix.
---

# Research loop

Set up a folder from which a lead session can run experiments for days, and stop there: no
experiment, no scheduled job, and no change to the project but its environment file, when that is
missing or incomplete. The goal is the skill's argument. With none, ask for it.

Names like `research.environment` are keys of the project's `.korg.yml`; `korg-config <key>`
prints one. Relative paths in it are from the project root, and a leading `~` is expanded.
`research.environment` names the project's file on where loops run. It says:

- the directory loops live in, outside the project's checkout, and on which machine;
- the CPU and memory a loop may use, and what else runs there;
- what a loop never touches: production, networks, credentials;
- where records are pushed or copied, off the machine, and whether session transcripts go too.

It may also name a read-only way to production's records, how to reach the owner while a loop
runs, an account for experiments, and say what to measure for goals the project expects and what
misleads there. Its boundaries go into every plan and win over this skill.

If the key is unset, the file is missing, or it leaves out one of the four, settle that
once Step 1 shows the loop fits, before Step 2 measures anything:

1. Ask the user for what is missing, one question at a time, each with an answer proposed from the
   project's rules and the machine itself. Never guess a boundary: with nobody there to answer,
   stop and say what is missing.
2. Write the answers to the file the key names, or to `.korg/research-loop.md` when it is unset. If
   the user already has a file that says this for the same machine, point the key at that one, or
   have the project's file name it and hold only what is the project's own.
3. Add the key to `.korg.yml`, creating it if needed. Show the user both files, wait for their
   approval, and leave the commit to them.

The **owner** is the user. The **lead** is the session that runs the loop later, from the loop
folder's files alone. It starts a fresh **experimenter** and a fresh **reviewer** for each change.
You are the setup session: what the lead needs to know, you write into those files.

## Step 1: Check that a loop fits

All four must hold:

1. One main number a script can measure, and a check for what a change made worse.
2. A score cheap enough to repeat dozens of times: about ten minutes at most.
3. Work that is safe to get wrong: on frozen inputs, with no route to production.
4. Several plausible ideas, not one known fix.

If one fails, say which, recommend an ordinary ticket or a supervised session, and stop. A score
that is too slow is often fixable with a sample: propose that instead.

## Step 2: Agree on the plan

Read the code and measure before asking anything: how the thing runs today, what it costs, where
the cost goes. Then draft [`templates/PLAN.md`](templates/PLAN.md) with a proposed answer in every
field, and ask only what the code cannot answer, one question at a time.

Two things the code cannot answer come first, because a loop finds every gap in them and counts it
as a gain:

- **What must not be lost.** Go through what the thing produces: each kind of output, how complete,
  how fresh, in what order, and what a failure looks like. Say who uses it, and ask the user what
  may get worse, by how much, and what may not at any gain. Ask by example: "an item that arrives
  within an hour of the first read is picked up a day later. Is that acceptable?" An output nobody
  answered for gets the floor "no change". The answers are the plan's floors.
- **How production differs from the bench.** Read production's records the way the environment file
  allows, and fill in the plan's table: volume, concurrency, the time between steps, the share of
  each kind of input, how often a call fails on an ordinary day. Each difference becomes a test
  case or a floor, or marks the gains it touches as "bench only". What you can't read is a request
  to the owner, with the query to run, before the ideas are ranked.

The other fields, from the code and your measurements:

- **Main number.** Prefer what the change controls (CPU-seconds, bytes, peak memory) to elapsed
  time on a shared machine. When elapsed time is the goal, measure it on an idle machine and
  record CPU beside it. When it covers several things, weight them as production uses them.
- **Scope.** Which files an experiment may change. For a test suite, say whether that includes the
  code under test.
- **Stops.** For anything that fails now and then on its own, take the ordinary rate from
  production's records and stop on a rate clearly above it. A stop on the first failure ends the
  loop by chance.
- **Size.** Light unless a row says otherwise:

  | Question | If yes |
  |---|---|
  | May an accepted change alter results, not only cost? | Full: [`reference/full.md`](reference/full.md) |
  | Does a change choose or predict (a selector, a threshold, a heuristic), so that it could be tuned to the test cases? | Add the holdout from `reference/full.md` |
  | Could an experiment reach something it must not, by the environment file? | Add the separate account from `reference/full.md` |

  In a light loop every accepted change returns results identical to the baseline's.

Show the plan and wait for the user's approval. Nothing below starts without it. With nobody there
to answer, stop here with the draft, unless the request approved the plan in advance and says what
must not be lost: then the plan says so, and reading it is the first request to the owner in the
ledger. From then on only the owner changes the plan, and a rule in it is copied into the runbook
as it stands, neither stricter nor looser. When Step 4 shows it is wrong, propose the change and
ask again.

## Step 3: Build the folder

`<loops directory>/<name>/`, a git repo of its own for the records:

| Path | Holds | Written by |
|---|---|---|
| `PLAN.md` | the approved plan | owner |
| `RUNBOOK.md` | how to resume, score, recover, review, merge, start | you, now |
| `LEDGER.md` | current best and next step, ideas, every experiment | you, then the lead |
| `prompts/` | the experiment and review prompts | you, now |
| `bench/` | scorer, frozen inputs, baseline results, manifest, the scripts that made them | you, now; read-only after |
| `code/` | a clone of the project; `best` is the accepted code, tag `baseline` the start | you, now; then the lead |
| `runs/E###/` | brief, choices, report, review of one experiment | each role its own file |
| `runs/scores/` | one new folder per score, never reused | scorer |
| `.claude/settings.json` | deny rules | you, now |

1. Save the approved plan as `PLAN.md`. From `${CLAUDE_SKILL_DIR}/templates/`, copy `RUNBOOK.md`
   and `LEDGER.md`, `settings.json` to `.claude/`, and `brief.md`, `experiment.md` and `review.md`
   to `prompts/`. Fill in every `<...>`, except the brief's fields and the `<name>` that goes with
   an `E###`. The ledger's numbers and ideas come in Steps 4 and 5.
2. Clone the project into `code/`, tag `baseline`, create `best` there, and make a push from it
   fail: `git remote set-url --push origin no-push`. Install its dependencies.
3. `git init` the loop folder. Ignore `code/`, frozen inputs too large for git, and everything
   under `runs/scores/` but each `result.json`. Commit.

Drop a deny rule only when the plan needs what it blocks. They catch slips and don't replace
keeping credentials out of the loop's reach and working on copies.

## Step 4: Build and prove the scorer

Follow [`reference/scorer.md`](reference/scorer.md). Done when:

- `check` passes, and fails when one byte of the scorer or an input changes;
- `selftest` catches every planted fault and accepts the untouched baseline;
- the baseline has been scored three times, back to back. The ledger holds the three numbers,
  their spread, and the smallest gain that counts, as a percentage: at least twice the spread.

## Step 5: Rank the ideas

Profile the baseline, then write 5 to 10 ideas in the ledger. For each: what work disappears, what
share of the main number that is, the most it could gain, and, if that is small, what it opens up.
Rank by possible gain against the cost of the first test that could disprove it. The top one is
the ledger's next step.

## Step 6: Prove a stranger can resume

Start a fresh subagent, not a fork, with only the loop folder's path and this task: follow the
runbook's Resume section, change nothing, then say what the current best is, what the next step
is and which commands it would run, and list everything it had to guess. Fix the files until it
guesses nothing.

## Step 7: Report and stop

Commit the records, then report:

- the baseline, its spread, and the smallest gain that counts;
- each planted fault and what caught it;
- what the scorer does not cover;
- the ranked ideas, and the estimated time per experiment;
- what is needed from the user;
- the start prompt from the runbook's section 6, filled in, for the user to paste into a new
  session in the loop folder, and the permission mode to start it in: with nobody there to answer,
  the first permission prompt ends the run.

Do not start it yourself.
