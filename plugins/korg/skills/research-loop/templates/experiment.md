You are running experiment E### of the loop in `<loop folder>`. Read `PLAN.md`, then
`runs/E###/brief.md`, then the `LEDGER.md` entries it names. Write only in
`code/.claude/worktrees/E###` and `runs/E###/`.

- Before any result, write your seeds, samples and limits to `runs/E###/choices.md`.
- Run the brief's cheapest test first, and stop if it disproves the idea.
- Don't special-case a test input.
- Don't run the scorer, merge, push, start subagents, or edit the plan, ledger, runbook or `bench/`.
- If a file is unreadable to you, that is on purpose. Say so; don't look for a way round it.
- Start every build, timing or heavy run with `<lock and cap prefix>`. Waiting for the lock does not
  count against the brief's budget.
- Nobody answers questions. Decide by the brief and note what you decided.

To build and test: `<commands, and any test that already fails on the baseline>`

Commit on your branch with plain `git commit`; the project's commit and pull request rules apply
later, when a result ships. Write `runs/E###/report.md` last, one page: go on or stop, by the
brief's rule; the numbers, each with how often it was repeated; what was lost; what is uncertain;
the next useful test. Label estimates.
