#!/usr/bin/env python3
"""One pass over a parent ticket and its children, for a systemd timer: a Claude session updates the tickets and asks the
owner, then this moves what is due to Ready and pushes each new question once. Setup: docs/linear-agent.md.

Its unit must be of Type=oneshot: systemd then starts no pass while the last one is still running.
"""

import datetime
import hashlib
import http.client
import json
import logging
import os
import re
import subprocess
import sys
import urllib.request
import uuid
from pathlib import Path

from receiver import Linear
from runner import ROOT, blockers, config, open_children, open_tab, planned, read_secrets

log = logging.getLogger("epic")

PASSES_A_DAY = 50
READY_A_PASS = 3
PASS_LIMIT_S = 1800
# No shell, file or delete tools.
TOOLS = ["RetrieveEntities", "QueryIssueActivity", "SearchEntities", "DescribeEntityTypes", "UpdateIssue", "PostComment", "EditComment"]  # fmt: skip
ASK = {"type": "object", "properties": {k: {"type": "string"} for k in ("ticket", "ask", "comment_id")}, "required": ["ticket", "ask", "comment_id"]}  # fmt: skip
ANSWER = {
    "type": "object",
    "properties": {"asks": {"type": "array", "items": ASK}, "ready": {"type": "array", "items": {"type": "string"}}},
    "required": ["asks", "ready"],
}
TICKET = """fragment T on Issue { identifier url description state { name } labels(first: 20) { nodes { name } }
  inverseRelations(first: 20) { nodes { type issue { identifier state { name } } } }
  comments(first: 25, orderBy: updatedAt) { nodes { id updatedAt user { id } } } }"""


def read_watched(linear, parent, also):
    """The agent's user id, and the watched tickets by id. Linear relates any ticket that a note mentions, so related
    tickets are left out: only a child, or an id in the config, adds to the set."""
    extra = " ".join(f't{n}: issue(id: "{ticket}") {{ ...T }}' for n, ticket in enumerate(also))
    data = linear.graphql(f"{TICKET} query($id: String!) {{ viewer {{ id }} issue(id: $id) {{ ...T children(first: 50) {{ nodes {{ ...T }} }} }} {extra} }}", id=parent)  # fmt: skip
    found = [data["issue"], *data["issue"]["children"]["nodes"], *(data[f"t{n}"] for n in range(len(also)))]
    return data["viewer"]["id"], {ticket["identifier"]: ticket for ticket in found}


def fingerprint(me, watched):
    """Leaves out the agent's own comments: a pass's note would otherwise start another pass every time."""
    seen = {
        name: [
            t["state"]["name"],
            t["description"],
            sorted(label["name"] for label in t["labels"]["nodes"]),
            sorted([r["type"], r["issue"]["identifier"], r["issue"]["state"]["name"]] for r in t["inverseRelations"]["nodes"]),
            sorted([c["id"], c["updatedAt"]] for c in t["comments"]["nodes"] if (c["user"] or {}).get("id") != me),
        ]
        for name, t in watched.items()
    }
    return hashlib.sha256(json.dumps(seen, sort_keys=True).encode()).hexdigest()


def load(path):
    state = json.loads(path.read_text()) if path.exists() else {"seen": None, "pushed": []}
    today = datetime.datetime.now(datetime.UTC).date().isoformat()
    if state.get("day") != today:
        state |= {"day": today, "runs": 0, "cap_pushed": False}
    return state


def save(path, state):
    new = path.with_suffix(".new")
    new.write_text(json.dumps(state))
    new.replace(path)


def push(url, title, message, click):
    if not url:
        return log.info("no push channel is configured: %s: %s", title, message)
    try:
        request = urllib.request.Request(url, message.encode(), {"Title": title, "Click": click})
        urllib.request.urlopen(request, timeout=20).close()
    except (OSError, ValueError, http.client.HTTPException) as e:
        # Its text can hold the URL, which is a credential and must not reach the log.
        raise SystemExit(f"the push failed: {type(e).__name__} {getattr(e, 'code', '')}") from None


def push_new(asks, linear, me, watched, url, path, state):
    for ask in asks:
        if ask["comment_id"] in state["pushed"]:
            continue
        try:
            comment = linear.comment(ask["comment_id"])
        except RuntimeError:  # there is no such comment
            comment = {}
        at, author = ((comment.get(key) or {}).get(field) for key, field in (("issue", "identifier"), ("user", "id")))
        if ask["ticket"] not in watched or (at, author) != (ask["ticket"], me):
            log.warning("not pushed, since it is no question of the agent's on a ticket of the epic: %s", ask)
            continue
        push(url, f"{ask['ticket']} needs you", ask["ask"], watched[ask["ticket"]]["url"])
        state["pushed"].append(ask["comment_id"])
        save(path, state)


def why_not(issue):
    """What keeps a ticket from being moved to Ready, or None."""
    if issue["state"]["name"] != "Backlog":
        return f"it is in {issue['state']['name']}"
    if open_children(issue):  # the agent would move them all to Ready with it, past the cap
        return "it has open children"
    if waits := blockers(issue):
        return f"it is blocked by {', '.join(blocker['identifier'] for blocker in waits)}"
    if any(label["name"] == "model:fable" for label in issue["labels"]["nodes"]):
        return "it is model:fable"
    return None if planned(issue) else 'it has no "Done when"'


def make_ready(tickets, linear, parent, watched):
    moved = 0
    for ticket in dict.fromkeys(tickets):
        if ticket == parent or ticket not in watched:
            log.warning("%s was not moved to Ready: it is not one of the epic's tickets", ticket)
        elif moved == READY_A_PASS:
            log.warning("%s waits for the next pass: this one has moved %s", ticket, moved)
        elif reason := why_not(issue := linear.issue(ticket)):
            log.warning("%s was not moved to Ready: %s", ticket, reason)
        else:
            linear.move(issue, "Ready")
            log.info("%s moved to Ready", ticket)
            moved += 1


def session(prompt, token, name, hidden):
    """What the pass's Claude session returns. Raises SystemExit when it fails."""
    servers = json.loads((ROOT / ".mcp.json").read_text())["mcpServers"]
    server = next((key for key, value in servers.items() if value.get("url", "").startswith("https://mcp.linear.app/")), None)
    if not server:
        raise SystemExit(f"{ROOT / '.mcp.json'} has no Linear server")
    claude_id = str(uuid.uuid4())
    command = [
        "claude", "-p", prompt, "--session-id", claude_id, "--model", "sonnet",
        # ToolSearch loads Linear's tools as they are needed: all of their schemas are too much for every pass.
        "--tools", "ToolSearch", "--allowedTools", ",".join(f"mcp__{server}__{tool}" for tool in TOOLS),
        # dontAsk refuses every tool not allowed above, and the user's settings, left out, could allow more.
        "--permission-mode", "dontAsk", "--setting-sources", "project",
        "--strict-mcp-config", "--mcp-config", json.dumps({"mcpServers": {server: servers[server]}}),
        "--output-format", "json", "--json-schema", json.dumps(ANSWER),
    ]  # fmt: skip
    # An Anthropic key would bill the pass instead of using the subscription.
    env = {key: value for key, value in os.environ.items() if key not in ("ANTHROPIC_API_KEY", *hidden)}
    process = subprocess.Popen(command, cwd=ROOT, env=env | {"LINEAR_API_KEY": token}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)  # fmt: skip
    log.info("claude session %s", claude_id)
    if label := os.environ.get("LINEAR_AGENT_REX_SESSION"):
        open_tab(label, name, claude_id, process.pid, 0, ROOT)
    try:
        out, _ = process.communicate(timeout=PASS_LIMIT_S)
    except subprocess.TimeoutExpired:
        process.kill()
        raise SystemExit(f"the pass was ended after {PASS_LIMIT_S // 60} minutes") from None
    try:
        answer = json.loads(out)
    except ValueError:
        answer = {}
    if process.returncode or answer.get("is_error") or not answer.get("structured_output"):
        raise SystemExit(f"the pass failed (exit {process.returncode}): {answer.get('result', '')}")
    return answer["structured_output"]


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    names = {key: config(key) for key in ("epic.parent", "linear.team", "linear.agent", "linear.owner")}
    if missing := [key for key, value in names.items() if not value]:
        raise SystemExit(f"{ROOT / '.korg.yml'} has no {', '.join(missing)}")
    parent, team, agent, owner = names.values()
    also = re.findall(r"[A-Z][A-Z0-9]*-[0-9]+", config("epic.also"))
    push_env = config("epic.push_url_env")
    push_url = os.environ.get(push_env, "") if push_env else ""
    if push_env and not push_url:
        raise SystemExit(f"epic.push_url_env names {push_env}, which is not set")

    secrets = read_secrets(Path(os.environ["LINEAR_AGENT_SECRETS"]))
    linear = Linear(secrets["LINEAR_CLIENT_ID"], secrets["LINEAR_CLIENT_SECRET"])
    path = Path(os.environ["STATE_DIRECTORY"]) / "state.json"
    state = load(path)
    # Read before the session, so that what changes during it starts the next pass.
    me, watched = read_watched(linear, parent, also)
    seen = fingerprint(me, watched)
    if seen == state["seen"]:
        return log.info("nothing changed")
    if state["runs"] >= PASSES_A_DAY:
        if not state["cap_pushed"]:
            push(push_url, "Stopped for today", f"{parent}: {PASSES_A_DAY} passes were made.", watched[parent]["url"])
            save(path, state | {"cap_pushed": True})
        return log.warning("the day's passes are used up")
    state["runs"] += 1
    save(path, state)

    prompt = Path(__file__).with_name("epic.md").read_text()
    others = ", ".join(f"`{ticket}`" for ticket in watched if ticket != parent) or "none"
    for key, value in {"agent": agent, "owner": owner, "parent": parent, "others": others, "cap": str(READY_A_PASS)}.items():
        prompt = prompt.replace(f"{{{key}}}", value)
    answer = session(prompt, linear.token, f"{parent} epic", ("LINEAR_AGENT_SECRETS", push_env))
    linear.read_states(team)
    make_ready(answer["ready"], linear, parent, watched)
    push_new(answer["asks"], linear, me, watched, push_url, path, state)
    save(path, state | {"seen": seen})


if __name__ == "__main__":
    sys.exit(main())
