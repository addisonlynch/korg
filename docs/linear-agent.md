# The Linear agent

A service that builds the tickets in `Ready` and answers messages in their threads, in headless Claude sessions, each in
the ticket's own worktree. One copy runs per project, on a machine that holds the project's checkout.

A ticket has two kinds of session, each resumed for every later turn:

- The **planner** answers the owner and writes the plan into the ticket. It runs on Sonnet, one session per thread, with
  a GitHub token that cannot push.
- The **builder** writes the code, one session per ticket. Its model is the ticket's `model:` label, or Opus. A label for
  another model starts a new session; removing the label does not. It never builds a `model:fable` ticket.

The service is three files, and `epic.py`, beside them, [looks after an epic](#look-after-an-epic):

- `plugins/korg/linear-agent/receiver.py` checks each webhook's signature, and queues messages to the agent in SQLite. Only the
  account in `LINEAR_AGENT_OWNER_ID` can message or stop a session. Any other webhook only says when to look.
- `plugins/korg/linear-agent/runner.py` reads `Ready`, runs the jobs and posts each reply in the ticket's thread.
- `plugins/korg/linear-agent/watch.py` shows a run in a Rex tab ([below](#watch-it-work)).

| In Linear | The agent |
|---|---|
| Move a ticket to `Ready` | Builds it to a PR with `/korg:agent-ticket`, planning it first when it has no "Done when" |
| Mention it, with any message | Decides what the message wants: an answer, a plan with `/korg:roadmap --auto`, or a build, which moves the ticket to `Ready` |
| Delegate the ticket | Plans it, then moves it to `Ready` |
| Reply in the thread | Answers, during a build too. A change to an open PR goes to the builder as its next turn |
| Send a stop request | Ends the ticket's runs. A ticket that came from `Ready` goes to `Backlog` |

## When it looks

A change in Linear or on GitHub sends a webhook, and the service then reads what is true now and acts on that. So a webhook
that comes twice, late or out of order does no harm. For one that never comes, it looks every 30 minutes anyway. Until an
issue change from Linear, or a workflow run from GitHub, has arrived since the start, it looks more often: at tickets every
minute, at the epic every ten and at PRs every five. So it works without webhooks, only slower.

## The queue

`Ready` in Linear is the queue. A ticket there waits until every ticket that blocks it is completed
and a slot is free, the highest priority first. Two builds and one message run at once, and a third build when it fixes a
PR that fails `commands.merge_check` (below). Whoever can move a ticket in the team can start a build this way.

A build moves its ticket to `In Progress`, then to `In Review`, `Needs Human` or `Done`. If you move the ticket during a
build, it stays where you put it, but the build runs on: only a stop request ends it. A ticket blocked by a canceled one
goes to `Needs Human`, as does any failed build, `model:fable` tickets included.

**A parent.** A ticket with open children is not built itself. In `Ready`, it moves its `Backlog` children to `Ready`,
and each gets its own PR, in blocked-by order. The parent stays in `In Progress` until all of them are closed, then the
planner checks the parent's own criteria and moves it to `Done` or `Needs Human`. When no child can move without the
owner, the parent goes to `Needs Human` too, its thread says why, and it goes on by itself once a child can move. To do
a child yourself, move it to `In Progress` before the parent starts, or say so in the parent's thread. A child the agent
must refuse goes to `Needs Human` at its own turn. Either way, the children it does not block are still built. Moving
the parent to `Ready` again, or asking for a build, takes up the children left in `Backlog`. A stop request in its
thread stops them too. Asked for one PR, it builds all the children in a single run instead, which takes at most four
open children, none of them in `Ready` or `In Progress`.

A build starts from the latest default branch, even when the ticket was planned earlier. A branch that already has work
on it stays where it is.

A build is over when its PR is open and everything is committed and pushed, which the service checks in the worktree and
on GitHub. One that wrote nothing, or a `spike`, can also end with a question or as `Done`. When something is left, the
service sends the builder back to finish, in the same session, and says so in the thread. The ticket goes to
`Needs Human` after three turns, or when two in a row end with a question.

A PR that the agent built and that stays in `In Review` is looked at when something happens on GitHub, and every five
minutes for half an hour after. When it conflicts with the default branch, or a workflow failed on its last commit or
was cancelled before it ever finished there, the builder gets another turn on it, once no check is running and nothing
has happened on the PR for 20 minutes. After three such turns in a day the ticket goes to `Needs Human`. A stop request
ends this until the next build, and the label `no-auto-review` on the PR for good. Review findings are left to the
review workflow.

`commands.merge_check` is for what breaks only once two PRs are both merged, such as two migrations with one number: no
conflict, and each PR's own checks pass. It runs with `sh` in a copy of the PR's files merged with the latest default
branch, without git history or installed dependencies. When it fails, the builder gets a turn on the PR at the next
look, usually within a minute of the merge, with the last 500 characters it printed. That turn waits for no check or
quiet time, and can use the third slot. Only turns for the same commit of the default branch count towards the three a
day. Until the fix is pushed, the PR shows a failed `merge-check` status, for which `GH_PUSH_TOKEN` needs write access
to commit statuses. It is a warning: it does not block the merge.

Keep it to about a second, since the queue waits for it: after 20 it is killed and only logged. It must pass on the
default branch, or no PR is held to it. A PR merged within a minute or so of the other still gets through. For
migrations numbered `0001_name.py`:

```yaml
commands:
  merge_check: 'd=$(ls migrations/versions | grep "\.py$" | cut -d_ -f1 | uniq -d); echo "used twice: $d"; test -z "$d"'
```

When a workflow starts to fail on the default branch with the merge of a PR the agent built, that PR's ticket goes to
`Needs Human`, and its thread names the run and offers a fix. When an earlier merge's run was cancelled, that merge can be
the cause instead. Runs with another trigger, such as a schedule, do not count.

A build may use 4 GB of memory, its worktree setup included, and a message 2 GB; above that, the kernel kills one of its
processes. Each turn is killed after three hours. A worktree goes after a day without a run, unless it holds unpublished
work.

## Watch it work

On a machine with a [Rex](https://www.superlogical.com/rex/docs/what-is-rex) server under the same account, add
`Environment=LINEAR_AGENT_REX_SESSION=<a session's name>` to the unit, with `rex` on its `PATH`. Each run then opens a tab
in that session, which is made when missing: the run's messages, commands and the start of each result, as they happen. The
tab is read-only; to talk to a running build, reply in the ticket's thread. It closes an hour after the run. Its
last line is the command that goes on in the run's conversation by hand: use it only while the ticket has no run. A run
whose tab fails to open goes on, and the journal says why.

## Look after an epic

`agent-epic` works an epic in one of two ways. Up to four children that belong in one PR are built together, by a run on the
parent (`order` and `check`). Anything else, spikes included, goes ticket by ticket, and `agent-epic pass` moves it along.

A pass looks after the epic in `.korg.yml` (`epic`, in the [README](../README.md#configure)): the parent, its children and
the tickets `epic.also` names. It builds nothing. A Claude session on Sonnet, which can only read tickets, returns what
`epic.md` asks of it, and the program makes the changes:

- When a ticket is done or a spike's findings are posted, the descriptions of the tickets that waited on it are updated.
- Of the tickets that the session says nothing holds back, the program checks each one and moves at most three a pass from
  `Backlog` to `Ready`, where the service builds them, while fewer than five are between `Ready` and their merge, blocked
  ones in `Ready` aside. A ticket whose description could not be updated is not moved, and no pass can change the "Done
  when" or anything below it.
- A question for the owner opens a thread of the agent's on the ticket it is about, moves the ticket to `Needs Human`,
  assigns it to the owner and is pushed once. A plain reply in that thread goes to the ticket's planner, which writes the
  answer into the ticket and moves it on. An answer in an ordinary comment waits for the next pass, which moves the ticket
  back to `Backlog`. A ticket that is not in `Backlog`, or has open children, is assigned and stays in its state. A ticket
  has one open question at a time: the next waits until that one is answered or the ticket leaves `Needs Human`.
- One note on the parent is edited in place.

When the epic changes while the session runs, nothing it returned is done, and the next pass starts again.

The service looks half a minute after a change in Linear, but not twice in five minutes, and one pass runs at a time. A
session starts only when a ticket of the epic changed since the last pass that succeeded, and at most 50 times a UTC day;
the owner gets one push when that limit is reached. A build's own steps, from `Ready` to its merge, do not count as a
change. The set grows only when someone adds a child or edits `epic.also`: Linear relates every ticket that a note
mentions, so related tickets are not in it, and the program writes ticket ids as code.

`epic.push_url_env` names an environment variable that holds an ntfy topic's URL. Anyone who knows the topic can read it, so
keep the URL in a file on the machine with mode 600. Without the key, questions are only on the tickets.

Put the URL in the unit's environment, with `EnvironmentFile=%h/.config/<project>/epic.env`. The service keeps it from
every session; restart the unit after a change to `epic.push_url_env`. With `LINEAR_AGENT_REX_SESSION`, each pass opens a
tab to watch, as a run does (above). The unit's journal says why nothing was done, what moved and what was refused.

`epic.json`, beside `LINEAR_AGENT_DB`, remembers the last pass and the words of each question asked. Deleting it forces a pass,
which can ask an old question again. `agent-epic pass` makes one by hand: it needs the unit's environment, that directory
as `STATE_DIRECTORY`, and the push URL's variable.

## What it reads

From the project's main checkout, which is its working directory:

- `.korg.yml`: `linear.team` (required; it refuses other teams' tickets), `linear.agent` (required; the name it goes by,
  the same as its app in Linear), `planning.hazards`, `commands.worktree_setup` and `commands.merge_check`.
- `.mcp.json`: the project's MCP servers, Linear's among them. Its sessions get no others.

From the file `LINEAR_AGENT_SECRETS` names, outside the checkout, one `NAME=value` per line:

- `LINEAR_WEBHOOK_SECRET`, `LINEAR_CLIENT_ID` and `LINEAR_CLIENT_SECRET`, from the app's page in Linear.
- `GH_READ_TOKEN`, a fine-grained GitHub token for the repository with read access to contents, pull requests, issues,
  actions and commit statuses. The service and the planner use it.
- `GH_PUSH_TOKEN`, the same with write access to contents, pull requests, issues and commit statuses. Only the builder
  gets it, and the service uses it for the `merge-check` status.

- `GITHUB_WEBHOOK_SECRET`, optional: the secret of the repository's webhook.

A session runs under the service's account, so it can still open that file.

The Linear team needs the statuses `Backlog`, `Ready`, `In Progress`, `In Review`, `Needs Human` and `Done`; the service
does not start without them. A merge must move the ticket to `Done`, or what it blocks never starts: Linear's GitHub
integration does that.

## Install

It needs Python 3.11 or later, PyYAML or `yq`, `git` 2.38 or later, `gh`, a logged-in `claude` and systemd 254 or later,
under an account without `sudo`. The checkout's `origin` must be an HTTPS address: over SSH, git ignores both tokens and a
planner can push. Run `gh auth setup-git` once, so that `git` uses the tokens.

Its sessions skip permission prompts. The planner's token cannot push or merge; otherwise only the prompt tells a session
not to merge, deploy or push to the default branch. Back that with `deny` rules in the account's
`~/.claude/settings.json`, such as `Bash(gh pr merge:*)`, which still apply, and with a ruleset on the default branch.

1. Clone korg at the tag the project pins: `git clone --branch vX.Y.Z https://github.com/addisonlynch/korg.git ~/korg`.
2. Add a user unit, then `systemctl --user enable --now <unit>`:

   ```ini
   [Service]
   WorkingDirectory=%h/code/<project>
   Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
   Environment=LINEAR_AGENT_PORT=8790 LINEAR_AGENT_DB=%S/linear-agent/agent.db
   Environment=LINEAR_AGENT_OWNER_ID=<the owner's Linear user id>
   Environment=LINEAR_AGENT_SECRETS=%h/.config/linear-agent/secrets
   StateDirectory=linear-agent
   StateDirectoryMode=0700
   ExecStart=/usr/bin/python3 %h/korg/plugins/korg/linear-agent/runner.py
   # No child process may gain another account's rights through sudo.
   NoNewPrivileges=yes
   # For the service alone: each run has its own limit, and the slice caps them all.
   MemoryMax=1G
   OOMPolicy=continue
   Slice=linear-agent.slice
   Restart=always
   RestartSec=5

   [Install]
   WantedBy=default.target
   ```

   Cap the slice once, below what the machine can spare: `systemctl --user set-property linear-agent.slice MemoryMax=10G`.
   That holds two builds and a message at their limits. With `commands.merge_check`, 14G holds the third build too.

3. Give the port a public HTTPS address, and check that `curl -i -d '{}' <url>` answers 401.
4. On the app's page in Linear, set that address as the webhook, with the agent session events category and the
   issue and comment data changes. Do this after the steps above: subscribing turns on the agent UI at once.
   Then add a webhook to the repository on GitHub, with the same address, content type `application/json`, a new random
   secret, which is also `GITHUB_WEBHOOK_SECRET`, and the events pull requests,
   pull request reviews, issue comments, pushes and workflow runs.
5. Have another machine watch it, since it cannot report its own end. A `GET` of the address answers 200, or 503 when the
   queue has been stuck for ten minutes. A scheduled workflow in the project will do: GitHub emails a failed one to
   whoever last changed its schedule.

   ```yaml
   on:
     schedule:
       - cron: "17 * * * *"
   jobs:
     linear-agent:
       runs-on: ubuntu-latest
       steps:
         - run: curl -fsS -o /dev/null --max-time 20 --retry 5 --retry-delay 30 --retry-all-errors "<url>"
   ```

Upgrade by checking out the new tag and restarting the unit. A restart interrupts running sessions, and they resume.

The unit's journal has each run's start, with its Claude session id and its systemd scope, and its end. The scope's own log
ends with its peak memory: `journalctl --user -u '<unit>.service-*.scope' | grep Consumed`. `LINEAR_AGENT_DB` holds
`sessions`, `builders`, `jobs`, `runs` and `asked`.
