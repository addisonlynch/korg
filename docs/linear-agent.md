# The Linear agent: tickets worked from their threads

A service that takes Linear's agent-session webhooks and works each ticket in a headless Claude session, in the ticket's
own worktree. One copy runs per project, on a machine that holds the project's checkout.

- `plugins/korg/linear-agent/receiver.py` checks each webhook's signature and sender, and queues it in SQLite. Only the account
  in `LINEAR_AGENT_OWNER_ID` can start, answer or stop a session.
- `plugins/korg/linear-agent/runner.py` works the queue and posts each reply in the ticket's thread.

| In Linear | The agent |
|---|---|
| Mention it, with any message | Decides what the message wants: an answer, a plan with `/korg:roadmap --auto`, or a build to a PR with `/korg:agent-ticket` |
| Delegate the ticket | Plans it, then builds it |
| Reply in the thread | Resumes the same Claude session, after a plan or a PR too |
| Send a stop request | Ends the run; the next message resumes the session |

A run is killed after three hours. A worktree goes after a day without a message, unless it holds unpublished work.

## What it reads

From the project's main checkout, which is its working directory:

- `.korg.yml`: `linear.team` (required; it refuses other teams' tickets), `linear.agent` (required; the name it goes by,
  the same as its app in Linear), `planning.hazards` and `commands.worktree_setup`.
- `.env`: `LINEAR_WEBHOOK_SECRET`, `LINEAR_CLIENT_ID` and `LINEAR_CLIENT_SECRET`, from the app's page in Linear. It reads
  no other line of that file.
- `.mcp.json`, committed: the project's MCP servers, Linear's among them. Its sessions get no others.

In Linear it moves a ticket to `In Progress`, `In Review`, `Todo`, `Needs Human`, `Needs Shaping` or `Done`, so the team
needs all six.

## Install

It needs Python 3.11 or later, PyYAML or `yq`, `git`, and logged-in `gh` and `claude`, under an account without `sudo`.

Its sessions skip permission prompts, and only the prompt tells them not to merge, deploy or push to the default branch.
Back that with `deny` rules in the account's `~/.claude/settings.json`, such as `Bash(gh pr merge:*)`, which still apply,
and with a ruleset on the default branch.

1. Clone korg at the tag the project pins: `git clone --branch vX.Y.Z https://github.com/addisonlynch/korg.git ~/korg`.
2. Add a user unit, then `systemctl --user enable --now <unit>`:

   ```ini
   [Service]
   WorkingDirectory=%h/code/<project>
   Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
   Environment=LINEAR_AGENT_PORT=8790 LINEAR_AGENT_DB=%S/linear-agent/agent.db
   Environment=LINEAR_AGENT_OWNER_ID=<the owner's Linear user id>
   StateDirectory=linear-agent
   StateDirectoryMode=0700
   ExecStart=/usr/bin/python3 %h/korg/plugins/korg/linear-agent/runner.py
   # No child process may gain another account's rights through sudo.
   NoNewPrivileges=yes
   Restart=always
   RestartSec=5
   MemoryMax=5G
   # Over the limit, only the process the kernel picks dies, not the unit.
   OOMPolicy=continue

   [Install]
   WantedBy=default.target
   ```

3. Give the port a public HTTPS address, and check that an unsigned `POST` to it answers 401.
4. On the app's page in Linear, set that address as the webhook, with the agent session events category. Do this last:
   subscribing turns on the agent UI at once.

Upgrade by checking out the new tag and restarting the unit. A restart interrupts running sessions, and they resume.

The unit's journal has each run's start, with its Claude session id, and its end. `LINEAR_AGENT_DB` holds `sessions`, `jobs` and
`runs`.
