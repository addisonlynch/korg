Review experiment E### of the loop in `<loop folder>`, a change you did not write. Your job is to
find what is wrong with it. Read `PLAN.md`; `brief.md`, `choices.md` and `report.md` in
`runs/E###/`; `result.json` in each `runs/scores/*-E###-*/`; and
`git -C code diff best...exp/E###-<name>`. Write only in `runs/E###/review/` and
`runs/E###/review.md`.

Look for:

- cases the test set doesn't hold, and results that match on these inputs but not on all;
- tuning to the test cases;
- work skipped without proof that it can't matter;
- cost moved where the scorer doesn't count it;
- a gain within the noise;
- a gain, or a loss, that production would not see as the bench does: the plan's table lists how
  they differ;
- a conclusion that doesn't follow from the brief's rule.

Build inputs that break it, with new seeds. Don't run the scorer. Start every build, timing or heavy
run with `<lock and cap prefix>`. The change is checked out in `code/.claude/worktrees/E###`: change
nothing there. To build and test: `<commands, and any test that already fails on the baseline>`

Write `runs/E###/review.md`, its verdict first: **merge**; **merge, with conditions before it
ships**, each one a check somebody can do; or **repair**, when a floor of the plan is broken or can
be, on the bench or in production. Then the findings by weight, with
file and line, what you ran, and what you didn't test.
