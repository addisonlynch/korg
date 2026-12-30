# How to post feedback

**The hard rule: every finding is an inline comment anchored to a specific file and line, posted
via `gh api`. The summary is the ONLY thing that goes through `gh pr review --comment`. There is
no third option.**

Each finding gets its own inline comment so it appears next to the offending code in the Files
tab, where the author addresses it. `gh pr review --comment` carries the summary alone, never
findings; `gh pr comment` and a bundled multi-finding review comment stay unused.

Anchor every inline comment to the head SHA recorded in `SKILL.md` workflow step 1. To use it as
a shell variable, set it in the same call that posts:
```
HEAD_SHA=<the SHA from workflow step 1>
```

Post one `gh api` call per finding:
```
gh api repos/{REPO}/pulls/{PR_NUMBER}/comments \
  -X POST \
  -f body='<comment, in the format under Comment style>' \
  -f path="relative/path/to/file.py" \
  -F line=42 \
  -f side="RIGHT" \
  -f commit_id="$HEAD_SHA" \
  --jq .html_url
```
It prints the comment's URL, which the summary's findings table links to. Single-quote every body,
here and in step 5, and write an apostrophe as `'\''`: in double quotes the shell runs a code span
as a command.
For multi-line comments, also pass `-F start_line=38 -f start_side="RIGHT"`. Always use
`side="RIGHT"` (new-file side of the diff).

If `gh api` exits non-zero, fall back to one top-level PR comment containing all findings, and
note at the top that inline posting failed.

1. Use `gh api` for every line-specific finding as shown above. Post one call per finding.
2. Give every inline comment exactly one label on the first line:
   - `[blocker]`: the PR misses the linked ticket's intent (the fitness reviewer's verdict).
     Must be addressed before the PR can be cleared.
   - `[fix here]`: correctness bug, security issue, hard convention violation, or an altitude
     finding. Must be addressed.
   - `[follow-up]`: **default is fix-now; follow-ups are rare** (expect 0–1 per PR). A finding
     qualifies only by clearing the bar in `reference/follow-up-bar.md`, which is canonical for
     the three qualifying tests, the disqualifiers, and the required reason + `<team>-N`
     mechanics. On agent-authored PRs, `[follow-up]` means "split off into a new ticket": each
     was already filed as its own ticket (its `<team>-N` is inline), and the fix round fixes
     in-scope findings in place while leaving `[follow-up]`s alone, never treating them as
     lower-priority fixes deferred.
   - `[nit]`: an optional preference (naming, ordering, wording): if the author ignores it,
     nothing is broken, lost or false. A small defect or a misleading name or comment is
     `[fix here]`. Whitespace, quotes, import order, and anything a linter handles stay out of
     findings entirely.
   A `[blocker]` or `[fix here]` that `reference/round-memory.md` finds inadmissible at a gating
   severity keeps its label, adds the tag `[not blocking]` right after it, and ends with the line
   `<sub>Missed in an earlier review.</sub>`
3. If the same class of issue appears more than 3 times, flag the first 2–3 inline and name
   the other files and lines in that finding's row of the summary table. Total inline comments
   should rarely exceed ~15.
4. Never skip a finding or downgrade it to `[nit]` because confirming it needs code outside the
   diff: a PR whose last round has only nits merges with them unfixed. `[follow-up]` requires a
   verified finding.
5. Submit the summary LAST, after all inline comments are posted. First read CI status
   mechanically, from these commands alone:
   ```
   pr-ci-status {PR_NUMBER}                      # CI (CHECK_RUN_ID set)
   gh pr checks {PR_NUMBER} --repo {REPO}        # local (CHECK_RUN_ID unset)
   ```
   The script wraps `gh pr checks` and swaps in `CI_STATUS_GH_TOKEN` (the job's
   `GITHUB_TOKEN`, set on the review step's env by the review workflow) itself: on the CI path
   the ambient `GH_TOKEN` is the App installation token, which lacks checks-read permission, so
   using it there 403s and blinds the review; and the sandbox refuses a `GH_TOKEN=…` command
   prefix, so the swap lives inside the script. On a local/interactive run the ambient `gh`
   auth reads checks fine: use the plain form.
   Run **one** of these, bare. Never chain the two (`pr-ci-status N || gh pr checks N`):
   `gh pr checks` exits non-zero on a merely pending check, so the `||` can fire on a good read
   and re-run the plain form under the ambient App token, which 403s.
   The script may also print a `CI_NOTE: skipped review — <check>` line. A reviewer bot that
   skipped still reports its check green (some skip bot-authored PRs outright), so a named check
   is **not** a passing check: never cite it as a reviewer. It is a note, not a gate: a skipped reviewer alone does not fail the verdict.
   On the CI path the script's **last line is the verdict; read it, do not infer one**:
   `CI_STATUS: readable` means the rows above ARE the CI signal, and `CI_STATUS: unreadable`
   means no rows came back at all. Only `unreadable` makes CI UNREADABLE: say so in the summary
   and treat it as not-clean (absent never reads green). A clean verdict on an `unreadable`
   read is forbidden, and step 7 must publish `failure`. Do NOT call CI unreadable off a
   non-zero exit or a trailing `GraphQL: Resource not accessible by integration (…)` line when
   rows are present: that is a PARTIAL error on one nested sub-field, and the rows are complete.
   Misreading a partial error as blindness, and signing off clean on a blind read, are each
   independently forbidden.
   `gh pr checks` exits non-zero when a check is failing, pending, or absent, which is expected,
   so read its per-check output either way; the per-check conclusions (after the exclusion
   below), not the exit code, are what step 7 keys off. Record the verbatim per-check
   conclusions, **disregarding both the review workflow's own job and the `agent-review` check
   run**: both are this workflow's own machinery. A red `agent-review` is a predecessor run's
   verdict or corpse. A red or `cancelled` review-job row is this workflow superseded or
   failing closed: the workflow's concurrency is keyed on the PR number, so the documented
   human retry (remove and re-add `needs-review`) cancels the in-flight run and leaves a
   `cancelled` row on this same SHA, and the fail-closed verify step reddens the job after a
   silent no-op. `gh pr checks` reports `cancelled` as a failure, so counting either as failing
   CI would wedge every retry on an otherwise green PR.
   The PR body's `## Automated checks` boxes and any "lint and tests pass" line in the
   description or the author's notes are claims rather than evidence: a claimed-green PR can
   break the default branch, and this review has no local gate that could verify them. Read CI
   here, at sign-off time, so it describes the PR as it stands when you sign off rather than as
   it stood before a multi-minute fan-out. Then run the **evidence-presence and provenance
   checks** in `SKILL.md` (one PR-body-and-comments read serves both; provenance additionally
   reads the inline review comments).

   Then submit:
   ```
   gh pr review {PR_NUMBER} --repo {REPO} --comment --body '<summary>'
   ```
   The summary answers, in order: is this PR blocked, why, and what does the reader do next.
   Use this layout and leave out every section that has nothing in it:

   ```markdown
   ### 🔴 Changes needed: 2 fix-here, 1 blocking

   <at most one sentence of context the table does not give>

   | Severity | Finding | Where |
   |:--|:--|:--|
   | 🔴 **fix here** | [<the comment's title>](<comment URL>) | `queries.ts:796` |
   | 🔴 **fix here** [not blocking] | [<title>](<comment URL>)<br><sub>Missed in an earlier review.</sub> | `scheduling.py:100` |

   #### To unblock

   1. <a step, naming the command, file or label>

   #### You need to do

   These need a person and do not block this check.

   | Action | Detail |
   |:--|:--|
   | **<what to do>** | <the value, setting or expected result> |

   <details>
   <summary>Review details</summary>

   - **Reviewers:** fitness 1, correctness 6, altitude 2 (9 raw, 7 posted)

   </details>

   <sub>Reviewed `<short head SHA>`</sub>
   ```

   - **Heading:** the verdict step 7 publishes, in one of these forms:
     - A finding gates: `### 🔴 Changes needed: 1 blocker, 2 fix-here`, counting only blockers and
       fix-heres. When some are `[not blocking]`, add how many gate: `, 1 blocking`.
     - No finding gates but something else does: `### 🔴 Blocked: <what is wrong>`, e.g.
       `Blocked: full security review not run`, then "No code problems found." when that is true.
     - Clean: `### ✅ No blocking issues`, or, when a blocker or fix-here is `[not blocking]`,
       `### ✅ Not blocked: 1 fix-here missed in an earlier review`.
   - **Findings table:** one row per inline comment, most severe first: 🔴 **blocker**,
     🔴 **fix here**, 🔵 **follow-up**, 🟡 **nit**.
   - **To unblock:** present when anything other than a finding fails the verdict. Say what
     failed in plain words, then the steps that clear it:
     - Missing evidence: the type, its `need`, and that the output goes in the PR body's
       `## Evidence` section. Then add `needs-review`: editing the body starts no review.
     - A gate bypass (the provenance check): name what was bypassed. When it is a skipped gate that
       CI runs: keep the admission, link that gate's run on this head next to it, and add
       `needs-review`. Otherwise no step clears the check: say that the owner decides whether to
       merge anyway.
     - Failing CI: name each failing check "on `<short head SHA>`", and say to fix it and
       push, then add `needs-review` if no new review starts.
     - Unreadable CI: say its status could not be read, and to add `needs-review`.
   - **CI appears only when it fails the verdict.** Leave passing, pending and skipped checks out:
     the summary is a snapshot, and GitHub shows their live status beside it.
   - **You need to do:** one row per `[unmet-human]` note, present only when the fitness reviewer
     returned one. **Never gating**: a criterion only a human can meet is the owner's to meet, not
     a fix round's. Before submitting the summary, tell the owner on the ticket: read its comments
     with the Linear MCP's `list_comments`, and unless one already starts with `Action needed on`,
     post one with `save_comment` that starts `Action needed on <PR URL>:`, mentions the Linear
     user `korg-config linear.owner` names, and quotes each criterion. With `linear.owner` unset,
     skip the comment and say so under this table.
   - **The ticket could ask for less:** when the altitude reviewer returned a `[criteria]` note,
     one line after the tables: `**The ticket could ask for less:** <criterion> is reachable with
     <the smaller shape>.` **Never gating**: only the human can amend a ticket, so it is
     information for them, not work for a fix round.
   - **Review details:** each reviewer's raw finding count plus the posted total. Raw must be ≥
     posted (dedup and round memory only ever drop findings). When the fitness reviewer was
     skipped, say so in its slot: `fitness skipped (no ticket)`. Add a bullet for findings round
     memory dropped, and why.
6. Submit as a comment review only; approving and requesting changes are the human's actions.
7. **Close the `agent-review` check run with your verdict.** The workflow opened it before you
   started and put its id in the `CHECK_RUN_ID` env var. Check-run writes are GitHub-App-only:
   no `gh api` call under a user token can set this check, so a wedged check is re-run (re-add
   `needs-review` or push a commit), never hand-greened. Clean means every `[blocker]`
   and `[fix here]` you posted is tagged `[not blocking]`, **no CI check was failing** when
   you read it in step 5, the evidence-presence check found nothing missing, **and** the
   provenance check found no hit. `[nit]` and `[follow-up]` never gate. Severity is
   assigned when you write the finding.
   A **failing** CI check, an `unreadable` CI read (step 5), missing evidence, and a
   provenance check hit each force the failure verdict, whatever the diff looks
   like.
   **Pending CI stays compatible with a clean verdict**: the bot fires the moment the PR opens,
   so CI is usually still running underneath it, and a pending-fails rule would leave every
   agent PR red.
   - First re-read the head SHA: `gh pr view {PR_NUMBER} --repo {REPO} --json headRefOid -q '.headRefOid'`.
     If it no longer matches the SHA from workflow step 1, a push landed mid-review: **leave the
     check open and skip closing it**, because closing it would vouch for a commit you never
     read. The workflow's finalize step fails it as "Review did not complete" (which dispatches
     no fix round), and the push already queued a fresh review of the new head.
   - Clean → `publish-review-check close success "Clean review" "<summary>"`
   - Otherwise → `publish-review-check close failure "Findings" "<summary>"`

   Call it exactly like that: **literals only, no env vars in the command** (the sandbox
   refuses any command carrying an assignment or `$` expansion, which is why the script takes
   no id argument). It reads `CHECK_RUN_ID` and the token from its own environment, and on a
   local/interactive run (no `CHECK_RUN_ID`) it prints a note and exits 0, so you always run
   it and never need to probe the environment first.

   `<summary>` is plain sentences with no code span, `$` or double quote: the review summary's
   heading without its marker, and on a failure every cause (the findings to fix and each
   **To unblock** item), because the escalation notice points the owner to this text for the full
   list. On agent PRs a failure verdict mechanically triggers the capped fix loop (3 rounds, then escalation), so label severities
   deliberately: every gating `[fix here]` costs a fix round, and a preference is a `[nit]`.

   `gh pr checks` is the sole **CI** signal for this verdict: settle the CI leg from that
   output alone, leaving test execution to CI (findings, evidence, and provenance gate the
   verdict separately, per the clean definition above); mergeability beyond it (conflicts,
   approvals) is still the human's call.
8. **Clear the review trigger, then stop.** The review is *for the human*: fix rounds and
   Linear state belong to others. After posting every finding + the summary, remove the trigger
   label so its absence means "reviewed":
   `gh api --method DELETE repos/{REPO}/issues/{PR_NUMBER}/labels/needs-review` (use `gh api`;
   `gh pr edit` errors on GitHub's sunset Projects-classic query). That label removal is the
   run's final write: responder labels stay untouched, and Linear state is not this run's to
   write.
   The human reads your review and decides: merge, request a fix round, fix it themselves, or
   close. This runs the same for agent PRs and human PRs.

**Comment style:** a bold first line with the marker, the label and a short title that states the
problem; one or two sentences on what goes wrong and when; then the fix on its own line. A
finding step 2 makes `[not blocking]` also carries that tag and its closing line. Nothing else:
preamble, apology, and lecture all stay out.

```markdown
**🔴 [fix here] `requests.get` blocks the event loop**

This route is async and `requests` is sync, so one slow call stalls every other request.

**Fix:** use `httpx.AsyncClient`, or run the call in a thread.
```

Markers: 🔴 `[blocker]` and `[fix here]`, 🔵 `[follow-up]`, 🟡 `[nit]`. A nit's last line starts
`**Optional fix:**`.
