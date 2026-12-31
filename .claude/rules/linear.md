# Linear work items

## Talking to Linear

The team key and workspace urlKey are `linear.team` and `linear.workspace` in `.korg.yml`.
Address teams, labels and states by **name**, never by id. Interactive sessions use the
`linear` MCP server; shell and CI use `linear-issue <ID>`.

## Agent identity: who acts as whom

Two Linear identities exist:

- **Interactive sessions** use the human's personal API key and act as that human.
- **CI** acts as the workspace OAuth app (the app actor): every job mints a
  30-day token with `linear-agent-token` (client_credentials grant from the `LINEAR_CLIENT_ID` /
  `LINEAR_CLIENT_SECRET` secrets) and exports it as `LINEAR_API_KEY`.

Never point CI at a personal key, and never use the app credentials interactively.

## Referencing work items

Render every work-item identifier as a hyperlink, never plain text. Look the ticket up first
so the link text is accurate: `[<ID> — Title](https://linear.app/<linear.workspace>/issue/<ID>/)`.
The exception is what `agent-epic pass` writes: ids as code, since Linear relates a ticket to each one it links.

## Acceptance criteria on code-change work items

A work item that will produce a code change must include an **Acceptance criteria** section
with checks `.claude/rules/testing-signal.md` accepts. Spike and idea items that produce no
code change are exempt; when ambiguous, require criteria.

## Description formatting

Descriptions are markdown; no HTML. An agent creates a ticket only through `/korg:roadmap`,
which writes its filer line and footer. A CI job or bot's filer line names itself and the PR or
run it came from:

```markdown
*This ticket was filed by the pr-review bot, from https://github.com/addisonlynch/korg/pull/12.*
```

Only a ticket a human writes in Linear has no filer line.

## Labels

The full taxonomy lives in `.korg/label-taxonomy.md`. Read it before applying, creating or
renaming a label.

## Who moves state

The Linear GitHub integration is **not** connected for this repo, so nothing moves a code
ticket on a git event.

- The human who opens or merges the PR moves the ticket to **In Review** and **Done**. No skill
  or workflow writes those two transitions. The exception is a ticket the Linear agent
  (`docs/linear-agent.md`) works, in a project that runs one: the service moves it.
- An autonomous path handing work to a human sets **Needs Human** and assigns the owner in one
  `save_issue` call: the assignment is what notifies them.
- Humans own everything else: what goes in **Ready**, by hand or by asking a skill or the Linear
  agent, Ready to Merge, Canceled, and the merge.
- Naming an epic in `epic.parent` asks for its tickets: `agent-epic pass` may move them to **Ready**.
