# Loops whose changes may alter results

Take the additions Step 2 calls for; a full loop has all three. The lead never sees this file: add
a section to the loop's `RUNBOOK.md` with every rule below that is marked **Runbook**, and the
commands it needs.

## Approved floors, in two stages

- **Runbook:** Stage A is changes that return identical results, scored as in a light loop. It
  comes first: it is easy to judge, and it makes later scores cheaper. Stage B is changes that may
  alter results, scored against the floors.
- **Runbook:** a floor is never traded for a gain elsewhere. Changes accepted alone are scored
  together too, since two that pass can break a floor in combination.

Before Stage B, the owner approves each floor together with the plan's "In product terms" line for
it, and the check only a person can do (listening, looking, reading) is planned: when it happens,
and the page or command that makes it quick. When setup leaves this open, it is a request to the
owner in the ledger, and the runbook says Stage B waits for it.

## Holdout

Split the cases before the first change that could be tuned to them: dev, which experiments see,
and a holdout, which nobody in the loop opens. Keep it outside the loop folder and never push it.
The manifest covers it.

`bench/score holdout <commit>` prints counts only and refuses a second run. Prove it during setup
on the baseline, with a flag that does not use up the run.

- **Runbook:** the holdout runs once, on the frozen candidate, before it ships. It accepts or
  rejects, and never guides a repair. After a rejection, a new candidate needs a new holdout.

## Separate account

Experiments run as an account that has no sudo, cannot write `bench/`, and cannot read the holdout
or any credential. The lead's account owns `bench/` and may act as the experiment account, not the
reverse. The experiment account can write `code/`, `runs/E###/` and the lock.

- **Runbook:** the exact command that starts an experimenter or reviewer as that account. A
  subagent or a `korg-pane` worker runs as the lead's account, so the command is a separate
  `claude -p` session, and the runbook's `korg-pane` lines come out. Drop the `sudo`
  deny rule from the lead's `.claude/settings.json` when that command needs it.

Creating the account needs root: write the script, with the command that undoes it, and give it to
the user to run. Then, from a real session under that account, try to write the scorer, read the
holdout and use sudo. The setup is not done while one of them works.
