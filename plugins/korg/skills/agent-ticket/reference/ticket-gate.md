# The ticket gate: can an agent build this without asking?

`/korg:agent-ticket` and `/korg:roadmap --auto <TEAM>-N` both apply this file; each says what to do
when it fails.

## Criteria

If the ticket will produce a code change, it must have an **Acceptance criteria** (or **Done
when**) section with checkable conditions. Planning, research, epic and idea tickets are exempt
when their content clearly means no code change; when that is ambiguous, require criteria. A
criterion checked only after deploy is the owner's to check: the ticket still needs one the run can
check, and the post-deploy one never fails the gate.

## Decision

Whether a finished diff would *satisfy* the criteria is advisory: `pr-review`'s fitness reviewer
judges that. Whether the ticket leaves the agent something to decide is a gate. It fails when any
of these holds:

- **No clear change.** The ticket does not say what to change.
- **An open question.** The fix depends on something the ticket leaves open: a cause it asks you
  to find, or alternatives ("X, or Y") with no word on which applies. A question is not open when
  the ticket says what to do for every answer you could find.
- **An owner decision.** Satisfying it would spend money, or change something the repo or the
  ticket says the owner decides, and the ticket does not decide it. Needing data the run does not
  hold, production data included, is not one when the project's rules give the run a read-only
  path to it: use that path.
- **A hazard** (unattended runs only, when `planning.hazards` is set). It does something that file
  forbids an unattended run, whatever the ticket says.
