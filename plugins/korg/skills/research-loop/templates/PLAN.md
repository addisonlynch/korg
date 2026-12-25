# <Goal in one sentence>

Approved by <owner> on <date>. Only <owner> changes it.

**Main number:** <what, unit, how it is measured, on which inputs>
**Baseline:** <value, one measurement; the ledger has the mean of three>
**Target:** <value, and what makes it worth stopping there>
**May change:** <the files or parts an experiment may edit>
**Floors:** <what must not get worse, by how much, and what counts as a near miss, if anything>
**In product terms:** <what a user or developer sees if a floor slips>
**The owner's answers:** <what may get worse, by how much, and what may not at any gain, as asked and answered>
**Size:** <light, or full, or light with a holdout or an account, and why>
**Not measured:** <cost or behaviour outside the scorer, and why that is acceptable>

| Production | Bench | So |
|---|---|---|
| <volume, concurrency, time between steps, kinds of input, ordinary failure rate, each with its source> | <what the bench does> | <test case, floor, or "bench only" and which gains> |

**Test cases:** <dev set, hard kinds it must hold, holdout if any>
**Boundaries:** <machine, CPU and memory cap, network, credentials, what is never touched>
**Budget:** <time per experiment, from the measured score time; number of experiments; total time>

**<Owner> decides:** floors, budget, scorer changes, what ships
**The lead decides:** <the rest: which experiments, merges to `best`>

**Limits:** <each hard "never" and cap, and the code that enforces it>
**Stop when:** the target is met; the budget is spent; no authorized idea is left; `bench/score`
exits 2; it exits 3 for longer than <time>; <a holdout failure; ...>
**Ships by:** <the project's usual ticket and pull request, from which branch>
