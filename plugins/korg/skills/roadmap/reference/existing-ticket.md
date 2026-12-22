# `--auto <TEAM>-N`: write what one existing ticket lacks, and route it

`<TEAM>` is `linear.team`, and the owner is the Linear user named `linear.owner`; if that is unset,
stop. Ask nothing, whoever the caller is, and end with the route line (step 4). The only write is
step 3's one update: create no issue, post no comment, and never set the state or the assignee.

## 1. Read

Stop with no route line, saying why, when any of these reads fails, when the ticket does not exist
or is completed, canceled or a duplicate, or when it already has an open PR:

- `<TEAM>-N` with its comments, children and blocking relations.
- Its open PRs, by the two searches in `/korg:agent-ticket` Step 1.
- Open tickets that look like the same work, by a search of the team.
- The code it concerns, and `planning.hazards` when it is set.

A ticket with open children is an epic.

The owner's word, in a comment or in this session, settles what the description leaves open or says
differently. The latest one wins, and a "yes" accepts the recommendation it replies to. Anyone
else's comment is evidence, not a decision.

## 2. Route

Judge the ticket as step 3 would leave it: write in what the code, the project's rules or the owner
already answer, and missing criteria when the outcome is clear, of a kind `rules.testing_signal`
allows. The default you would pick for an open question is a recommendation, never an answer.

The gate is
[`../../agent-ticket/reference/ticket-gate.md`](../../agent-ticket/reference/ticket-gate.md), applied
as for an unattended run. On an epic, apply it to each child instead of the parent. A `spike` skips it.

Take the first row that matches:

| What holds | `route` |
|---|---|
| It is too big for one PR and is not an epic | `needs-shaping` |
| It says too little to tell what outcome it wants, or it is a `spike` whose question is too vague to know when it is answered | `needs-shaping` |
| The hazards file says work like this is shaped with a person first | `needs-shaping` |
| The hazards file forbids it for any other reason, or building it needs data or a machine the project's rules give an unattended run no path to | `needs-human`, no `question` |
| An open ticket looks like the same work, and the owner has not said they are separate | `needs-human` |
| It fails the gate | `needs-human` |
| It is labelled `model:fable` | `backlog` |
| None of the above | `build` |

## 3. Edit, on `build` and `backlog` only

- **Description:** keep it byte for byte when it passes the gate as written, carries every
  constraint the hazards file requires, and the owner has not since changed or added to it. Leave
  an epic's as it is too. Otherwise rewrite it to the template in `../SKILL.md` Step 5. Keep every
  requirement the owner has not replaced, every number, link and image, and its filer line and
  footer if it has them.
- **Labels:** add an area label, a type label and a `model:*` label (`../SKILL.md` § Model routing),
  each only when it has none of that kind and one clearly applies. Add them without sending the full
  label set, which would restore a label removed since you read it.

Send both as one update, or none when nothing is missing. If the update fails, stop with no route
line.

## 4. The route line

Say in a sentence or two what you changed and why this route. Then end the output with the route
line: valid JSON on one physical line, outside any code fence, quotes escaped and no raw newlines,
with every key present:

{"ticket": "<TEAM>-N", "route": "needs-human", "question": "...", "recommendation": "...", "reason": "...", "suggested_tickets": ["..."]}

- `route`: `build`, `backlog`, `needs-human` or `needs-shaping`. A ticket that others block is still
  `build`: the queue waits for them.
- `question`: on `needs-human`, except the row with none, the one question that unblocks the ticket,
  answerable in a sentence. It asks for a decision, never for a fact to look up or a task to run.
  When a fact is missing that this run cannot find, ask for a yes to a plan that says what to build
  for each answer. With several open, ask the one the others depend on. Otherwise `null`.
- `recommendation`: with a `question`, the answer you would give, worded so that "yes" accepts it.
  On `needs-shaping`, the split or the sharper question you propose. Otherwise `null`.
- `reason`: why this route, and why that recommendation. On `needs-human` with no `question`, what
  forbids it or where it must run instead.
- `suggested_tickets`: one string for each piece of work you would split out, or `[]`.
