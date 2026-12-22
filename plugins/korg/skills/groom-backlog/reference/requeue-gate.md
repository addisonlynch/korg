# The re-queue gate

Run this before moving a ticket into `Backlog` or `Ready`.

**Never re-queue on Linear state alone.** A ticket parked in `Needs Human` can still have a live
`agent/<ID>` PR, and in `Ready` it would be built again on top of that PR. Check GitHub first, per ticket:

```bash
gh pr list --state all --head "agent/<ID>" --json number,state
gh pr list --state open --search "<ID> in:title" --json number,state,headRefName
```

Both queries: a person's PR for the ticket has another branch.

Judge the **whole array**, not its first element: a ticket can have a closed PR from an
abandoned attempt next to the open one that matters, and `gh` does not promise an order.

- **Any PR is `OPEN`** → do not re-queue. Report "close the PR, or run a fix round on it".
- **Otherwise any PR is `MERGED`** → do not re-queue. Report "this is `Done`, not Backlog".
- **No PR, or only `CLOSED` ones** → re-queueing is fine.
