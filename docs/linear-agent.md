# The Linear agent: tickets worked from their threads

A service that takes Linear's agent-session webhooks and works each ticket in headless Claude sessions, in the ticket's
own worktree. One copy runs per project, on a machine that holds the project's checkout.

A ticket has two kinds of session, each resumed for every later turn:

- The **planner** answers the owner and writes the plan into the ticket. It runs on Sonnet, one session per thread, with
  a GitHub token that cannot push.
- The **builder** writes the code, one session per ticket. Its model is the ticket's `model:` label, or Opus. A label for
  another model starts a new session; removing the label does not. It never builds a `model:fable` ticket.

The service is two files:

- `plugins/korg/linear-agent/receiver.py` checks each webhook's signature and sender, and queues it in SQLite. Only the account
  in `LINEAR_AGENT_OWNER_ID` can start, answer or stop a session.
- `plugins/korg/linear-agent/runner.py` works the queue and posts each reply in the ticket's thread.

| In Linear | The agent |
|---|---|
| Mention it, with any message | Decides what the message wants: an answer, a plan with `/korg:roadmap --auto`, or a build to a PR with `/korg:agent-ticket` |
| Delegate the ticket | Plans it, then builds it |
| Reply in the thread | Answers, during a build too. A change to built code goes to the builder as its next turn |
| Send a stop request | Ends the thread's runs; the next message resumes the planner |

Two builds and one message run at once. A build that would open a new PR also waits while three tickets have an open PR or
a running build. A build may use 4 GB of memory and a message 2 GB; above that, the kernel kills one of its processes. A
run is killed after three hours. A worktree goes after a day without a message, unless it holds unpublished work.

## What it reads

From the project's main checkout, which is its working directory:

- `.korg.yml`: `linear.team` (required; it refuses other teams' tickets), `linear.agent` (required; the name it goes by,
  the same as its app in Linear), `planning.hazards` and `commands.worktree_setup`.
- `.mcp.json`: the project's MCP servers, Linear's among them. Its sessions get no others.

From the file `LINEAR_AGENT_SECRETS` names, outside the checkout, one `NAME=value` per line:

- `LINEAR_WEBHOOK_SECRET`, `LINEAR_CLIENT_ID` and `LINEAR_CLIENT_SECRET`, from the app's page in Linear.
- `GH_READ_TOKEN`, a fine-grained GitHub token for the repository with read access to contents, pull requests, issues,
  actions and commit statuses. The service and the planner use it.
- `GH_PUSH_TOKEN`, the same with write access to contents, pull requests and issues. Only the builder gets it.

A session runs under the service's account, so it can still open that file.

In Linear it moves a ticket to `In Progress`, `In Review`, `Todo`, `Needs Human`, `Needs Shaping` or `Done`, so the team
needs all six.

## Install

It needs Python 3.11 or later, PyYAML or `yq`, `git`, `gh`, a logged-in `claude` and systemd 254 or later, under an account
without `sudo`. The checkout's `origin` must be an HTTPS address: over SSH, git ignores both tokens and a planner can push.
Run `gh auth setup-git` once, so that `git` uses the tokens.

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
   Restart=always
   RestartSec=5

   [Install]
   WantedBy=default.target
   ```

3. Give the port a public HTTPS address, and check that `curl -i -d '{}' <url>` answers 401.
4. On the app's page in Linear, set that address as the webhook, with the agent session events category. Do this last:
   subscribing turns on the agent UI at once.

Upgrade by checking out the new tag and restarting the unit. A restart interrupts running sessions, and they resume.

The unit's journal has each run's start, with its Claude session id and its systemd scope, and its end. The scope's own log
ends with its peak memory: `journalctl --user -u '<unit>-*.scope' | grep Consumed`. `LINEAR_AGENT_DB` holds
`sessions`, `builders`, `jobs` and `runs`.
