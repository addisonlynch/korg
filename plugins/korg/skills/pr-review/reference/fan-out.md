# The fan-out

How the ticket is fetched, how the reviewers run, and how the orchestrator processes their
findings.
The reviewer input contract in `SKILL.md` governs everything here.

## Fetching the ticket

Locally the orchestrator fetches it once, before spawning. In CI the workflow passes each
reviewer the ticket id, and each reviewer fetches it with steps 2 and 3.

1. Extract the linked ticket identifier `<team>-N` from the PR title prefix `[<team>-N]`, or
   failing that from the head branch name `agent/<team>-N`.
2. Fetch the ticket through the project's Linear MCP server (see its Linear rule in
   `.claude/rules/`). In CI the MCP is the only permitted path (the review workflow's allowlist
   has no Bash entry for it); on a local run `linear-issue <ID>` works as a fallback when the
   MCP is not connected.
3. **An epic PR** carries a `Ticket: <ID>` trailer on some of its commits (read them with
   `gh pr view <PR> --json commits`): one per child the agent built. Fetch each child named
   there the same way. The ticket text every reviewer receives is then the parent's description
   (the objective) followed by each child's full text, in commit order, and the fitness
   reviewer's per-criterion pass walks every child's criteria. A child whose fetch fails is
   named in the summary as unchecked (in CI, the reviewer returns it as an `[unchecked]` note).
4. If no ticket is linked, or the fetch fails, continue: note "no ticket context; fitness
   check skipped" for the summary, skip the fitness reviewer, and spawn only reviewers 2 and 3,
   without ticket text but with every other input § Locally: spawn them lists.

## The reviewers

Each reviewer is a read-only analyst defined once under the plugin's `agents/` directory, and
the same definition serves CI and a local run:

1. **Fitness** (`korg:fitness-reviewer`): does this PR accomplish the ticket's intent? Returns
   `[blocker]` findings, plus `[unmet-human]` notes. Skipped when there is no ticket context.
2. **Correctness & conventions** (`korg:correctness-reviewer`): `reference/correctness-checklist.md`
   and the project's `review.checklist`, diff-scoped. Returns `[fix here]` / `[follow-up]` /
   `[nit]` findings.
3. **Altitude** (`korg:altitude-reviewer`): the subtraction-only rubric in
   `reference/altitude-review.md`. Returns `[fix here]` / `[follow-up]` findings, plus a
   `[criteria]` note when the ticket over-specifies the implementation shape.

Each returns `{"findings": [...], "notes": [...]}` per `reference/findings.schema.json`. Every
post to GitHub is the orchestrator's, made after collecting the results.

### In CI: read the findings, do not spawn

When `REVIEW_FINDINGS_DIR` is set, the workflow has already run each reviewer as its own
session and gated on their output, so spawn nothing: read every `<lens>.json` there (`fitness`,
`correctness`, `altitude`). With no `fitness.json`, or an `[unchecked]` note in it, note "no
ticket context; fitness check skipped" for the summary.

### Locally: spawn them

Spawn the reviewers in parallel: one message, one `Task` call per reviewer (three, or two when
fitness is skipped), with `subagent_type` its agent name above. Pass each `REPO`, `PR_NUMBER`,
the head SHA, the ticket text you fetched, `REFERENCE` (the absolute path of this `reference/`
directory), and, for correctness, `CHECKLIST` (the absolute path of `review.checklist`).

**Pin `run_in_background: false` on every `Task` call** so the turn blocks until every subagent
returns. A backgrounded reviewer ends the turn at "waiting for results", reports success, and
strips `needs-review` with zero findings posted: a silent no-op review.

## After collection

Record each subagent's **raw** finding count (the length of the list it returned, before dedup).
Then dedup overlapping findings (same file+line+issue → keep one), then **re-adjudicate every
`[follow-up]`** against `reference/follow-up-bar.md`: a `[follow-up]` keeps its label only when
it clearly clears that bar; otherwise relabel it `[fix here]` (or `[blocker]` when the finding's
own text shows the PR misses the ticket's intent). The round-memory check and posting follow, per
the workflow in `SKILL.md`.
