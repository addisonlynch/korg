#!/usr/bin/env python3
"""One pass over a parent ticket and its children: what `agent-epic pass` runs, for a systemd timer. A Claude session that
can only read says what should change, and this makes the changes. Setup: docs/linear-agent.md.
"""

import datetime
import hashlib
import http.client
import json
import logging
import os
import re
import subprocess
import tempfile
import urllib.request
import uuid
from pathlib import Path

from receiver import Linear
from runner import ROOT, blockers, config, open_children, open_tab, planned, read_secrets, under_way

log = logging.getLogger("epic")

PASSES_A_DAY = 50
READY_A_PASS = 3
PASS_LIMIT_S = 1800
NOTE = "**Manager's note**"
# Only what reads: a state the session could set would get around READY_A_PASS.
TOOLS = ["RetrieveEntities", "QueryIssueActivity", "SearchEntities", "DescribeEntityTypes"]


def listed(*fields):
    item = {"type": "object", "properties": {field: {"type": "string"} for field in fields}, "required": list(fields)}
    return {"type": "array", "items": item}


ANSWER = {
    "type": "object",
    "properties": {
        "edits": listed("ticket", "old", "new"),
        "ready": {"type": "array", "items": {"type": "string"}},
        "note": {"type": "string"},
        "questions": listed("ticket", "body", "ask"),
    },
    "required": ["edits", "ready", "note", "questions"],
}
ID = "[A-Z][A-Z0-9]*-[0-9]+"
TICKET = """fragment T on Issue { identifier url description state { name } labels(first: 20) { nodes { name } }
  inverseRelations(first: 20) { nodes { type issue { identifier state { name } } } }
  comments(first: 25, orderBy: updatedAt) { nodes { id body updatedAt user { id } } } }"""


def unlinked(text, watched):
    """Each ticket the text mentions, as code: Linear relates a ticket to every other mention. Of ids that stand alone, only
    those of the epic's teams, since UTF-8 looks like one too."""
    teams = "|".join({ticket.split("-")[0] for ticket in watched})
    mention = (
        r"(?P<fence>```|~~~).*?(?:(?P=fence)|\Z)|(?P<span>`+)[^\n]*?(?<!`)(?P=span)(?!`)"  # code stays as it is
        rf"|\[(?:[^\[\]\n]|\[[^\[\]\n]*\])*\]\(https://linear\.app/[^\s)]*/issue/(?P<link>{ID})[^\s)]*\)"
        rf"|https://linear\.app/[^\s)>]*/issue/(?P<url>{ID})(?:/[\w-]*)?(?:#[\w-]+)?"
        r"|https?://[^\s)>]+"  # an id in another address stays, or the address would break
        rf"|\b(?P<id>(?:{teams})-[0-9]+)\b"
    )

    def code(found):
        ticket = found["link"] or found["url"] or found["id"]
        return f"`{ticket}`" if ticket else found[0]

    return re.sub(mention, code, text, flags=re.S)


def read_watched(linear, parent, also):
    """The agent's user id, and the watched tickets by id. Related tickets are left out: a mention in any note relates one."""
    extra = " ".join(f't{n}: issue(id: "{ticket}") {{ ...T }}' for n, ticket in enumerate(also))
    data = linear.graphql(f"{TICKET} query($id: String!) {{ viewer {{ id }} issue(id: $id) {{ ...T children(first: 50) {{ nodes {{ ...T }} pageInfo {{ hasNextPage }} }} }} {extra} }}", id=parent)  # fmt: skip
    if data["issue"]["children"]["pageInfo"]["hasNextPage"]:
        raise SystemExit(f"{parent} has more than 50 children")
    found = [data["issue"], *data["issue"]["children"]["nodes"], *(data[f"t{n}"] for n in range(len(also)))]
    return data["viewer"]["id"], {ticket["identifier"]: ticket for ticket in found}


def is_note(comment, me):
    return (comment["user"] or {}).get("id") == me and comment["body"].startswith(NOTE)


def fingerprint(me, watched, asked):
    """Leaves out a pass's own note and questions, which would otherwise start another pass. The agent's other comments
    count: a spike's findings are one."""
    seen = {
        name: [
            t["state"]["name"],
            t["description"],
            sorted(label["name"] for label in t["labels"]["nodes"]),
            sorted([r["type"], r["issue"]["identifier"], r["issue"]["state"]["name"]] for r in t["inverseRelations"]["nodes"]),
            sorted([c["id"], c["updatedAt"]] for c in t["comments"]["nodes"] if c["id"] not in asked and not is_note(c, me)),
        ]
        for name, t in watched.items()
    }
    return hashlib.sha256(json.dumps(seen, sort_keys=True).encode()).hexdigest()


def load(path):
    state = json.loads(path.read_text()) if path.exists() else {"seen": None, "pushed": []}
    # pending: questions on their tickets and not pushed yet. refused: what the last pass returned that was not done.
    state = {"pending": [], "refused": [], "retried": None, "notes": {}} | state
    today = datetime.datetime.now(datetime.UTC).date().isoformat()
    if state.get("day") != today:
        state |= {"day": today, "runs": 0, "cap_pushed": False}
    return state


def save(path, state):
    new = path.with_suffix(".new")
    new.write_text(json.dumps(state))
    new.replace(path)


def push(url, title, message, click):
    """Whether it was sent, or there is nowhere to send it."""
    if not url:
        log.info("no push channel is configured: %s: %s", title, message)
        return True
    try:
        request = urllib.request.Request(url, message.encode(), {"Title": title, "Click": click})
        urllib.request.urlopen(request, timeout=20).close()
    except (OSError, ValueError, http.client.HTTPException) as e:
        # Its text can hold the URL, which is a credential and must not reach the log.
        log.error("the push failed: %s %s", type(e).__name__, getattr(e, "code", ""))
        return False
    return True


def push_pending(url, path, state):
    for question in list(state["pending"]):
        if push(url, f"{question['ticket']} needs you", question["ask"], question["url"]):
            state["pushed"].append(question["id"])
            state["pending"].remove(question)
            save(path, state)


def ask(questions, linear, watched, path, state):
    """Returns why each question that was not asked was not."""
    refused = []
    for question in questions:
        ticket = question["ticket"]
        if ticket not in watched:
            refused.append(f"the question on {ticket} was not asked: it is not one of the epic's tickets")
            continue
        posted = linear.post_comment(linear.issue(ticket), unlinked(question["body"], watched))
        state["pending"].append({"id": posted, "ticket": ticket, "ask": question["ask"], "url": watched[ticket]["url"]})
        save(path, state)
    return refused


def edited(issue, changes, watched):
    """The description after the changes. Raises ValueError with why they cannot be made."""
    if under_way(issue):
        raise ValueError(f"it is in {issue['state']['name']}")
    text = issue["description"] or ""
    for change in changes:
        if not change["old"] or text.count(change["old"]) != 1:
            raise ValueError(f"its description does not have this exactly once: {change['old']!r}")
        text = text.replace(change["old"], unlinked(change["new"], watched))
    # Or the session could get any ticket past why_not.
    if planned(issue | {"description": text}) and not planned(issue):
        raise ValueError('only the owner or the planner gives a ticket its "Done when"')
    return text


def edit(edits, linear, watched):
    """Change descriptions. Returns why each ticket that was not changed was not, by ticket."""
    refused = {}
    for ticket in dict.fromkeys(change["ticket"] for change in edits):
        if ticket not in watched:
            refused[ticket] = f"{ticket} was not edited: it is not one of the epic's tickets"
            continue
        issue = linear.issue(ticket)
        try:
            text = edited(issue, [change for change in edits if change["ticket"] == ticket], watched)
        except ValueError as e:
            refused[ticket] = f"{ticket} was not edited: {e}"
            continue
        linear.update(issue, description=text)
        log.info("%s edited", ticket)
    return refused


def keep_note(text, linear, me, parent, watched, state):
    if not text.strip():
        return
    text = unlinked(text if text.startswith(NOTE) else f"{NOTE}\n\n{text}", watched)
    notes = state["notes"]  # by parent, since the config can name another epic
    if parent not in notes:
        notes |= {parent: c["id"] for c in watched[parent]["comments"]["nodes"] if is_note(c, me)}
    if parent in notes:
        try:
            return linear.edit_comment(notes[parent], text)
        except RuntimeError:
            log.warning("the note is gone; posting it again")
    notes[parent] = linear.post_comment(linear.issue(parent), text)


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
    """Raises SystemExit when the session fails or runs out of time."""
    servers = json.loads((ROOT / ".mcp.json").read_text())["mcpServers"]
    server = next((key for key, value in servers.items() if value.get("url", "").startswith("https://mcp.linear.app/")), None)
    if not server:
        raise SystemExit(f"{ROOT / '.mcp.json'} has no Linear server")
    claude_id = str(uuid.uuid4())
    command = [
        "claude", "-p", "--session-id", claude_id, "--model", "sonnet",
        # ToolSearch loads Linear's tools as they are needed: all of their schemas are too much for every pass.
        "--tools", "ToolSearch", "--allowedTools", ",".join(f"mcp__{server}__{tool}" for tool in TOOLS),
        # dontAsk refuses every tool not allowed above. No settings file is read, since one could allow more.
        "--permission-mode", "dontAsk", "--setting-sources", "",
        "--strict-mcp-config", "--mcp-config", json.dumps({"mcpServers": {server: servers[server]}}),
        "--output-format", "json", "--json-schema", json.dumps(ANSWER),
    ]  # fmt: skip
    # An Anthropic key would bill the pass instead of using the subscription.
    env = {key: value for key, value in os.environ.items() if key not in ("ANTHROPIC_API_KEY", *hidden)}
    # The prompt is too long for an argument, and Claude waits only seconds for a pipe, less than a tab can take to open.
    with tempfile.TemporaryFile("w+") as given:
        given.write(prompt)
        given.seek(0)
        process = subprocess.Popen(command, cwd=ROOT, env=env | {"LINEAR_API_KEY": token}, stdin=given, stdout=subprocess.PIPE, text=True)  # fmt: skip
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


def make_pass(linear, names, also, url, path, state):
    parent, team, agent, owner = names
    # Read before the session, so that what changes during it starts the next pass.
    me, watched = read_watched(linear, parent, also)
    asked = [*state["pushed"], *(question["id"] for question in state["pending"])]
    seen = fingerprint(me, watched, asked)
    if seen == state["seen"]:
        return log.info("nothing changed")
    if state["runs"] >= PASSES_A_DAY:
        if not state["cap_pushed"]:
            state["cap_pushed"] = push(url, "Stopped for today", f"{parent}: {PASSES_A_DAY} passes were made.", watched[parent]["url"])
            save(path, state)
        return log.warning("the day's passes are used up")
    state["runs"] += 1
    save(path, state)

    prompt = Path(__file__).with_name("epic.md").read_text()
    values = {
        "agent": agent, "owner": owner, "parent": parent, "cap": str(READY_A_PASS), "asked": ", ".join(asked) or "none",
        "others": ", ".join(f"`{ticket}`" for ticket in watched if ticket != parent) or "none",
        "refused": "\n".join(f"- {reason}" for reason in state["refused"]) or "- nothing",
    }  # fmt: skip
    for key, value in values.items():
        prompt = prompt.replace(f"{{{key}}}", value)
    for name, ticket in watched.items():
        prompt += f"\n<description ticket={name}>\n{ticket['description'] or ''}\n</description>\n"
    answer = session(prompt, linear.token, f"{parent} epic", ("LINEAR_AGENT_SECRETS", config("epic.push_url_env")))
    linear.read_states(team)
    unedited = edit(answer["edits"], linear, watched)
    # Before the note: it lists them as asked, and the next pass believes it.
    unasked = ask(answer["questions"], linear, watched, path, state)
    # Not before its description has what it waited for.
    make_ready([ticket for ticket in answer["ready"] if ticket not in unedited], linear, parent, watched)
    keep_note(answer["note"], linear, me, parent, watched, state)
    state["refused"] = [*unedited.values(), *unasked]
    # One more pass is told what was refused. After that, only a change starts another.
    if not state["refused"] or state["retried"] == seen:
        state["seen"] = seen
    state["retried"] = seen
    save(path, state)
    if state["refused"]:
        raise SystemExit("; ".join(state["refused"]))


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    names = {key: config(key) for key in ("epic.parent", "linear.team", "linear.agent", "linear.owner")}
    if missing := [key for key, value in names.items() if not value]:
        raise SystemExit(f"{ROOT / '.korg.yml'} has no {', '.join(missing)}")
    also = [word for word in re.split(r"[\s\[\]',\"]+", config("epic.also")) if word not in ("", "-")]
    if wrong := [word for word in also if not re.fullmatch(ID, word)]:
        raise SystemExit(f"epic.also has what is no ticket id: {', '.join(wrong)}")
    push_env = config("epic.push_url_env")
    url = os.environ.get(push_env, "") if push_env else ""
    if push_env and not url:
        raise SystemExit(f"epic.push_url_env names {push_env}, which is not set")

    secrets = read_secrets(Path(os.environ["LINEAR_AGENT_SECRETS"]))
    linear = Linear(secrets["LINEAR_CLIENT_ID"], secrets["LINEAR_CLIENT_SECRET"])
    path = Path(os.environ["STATE_DIRECTORY"]) / "state.json"
    state = load(path)
    try:
        make_pass(linear, names.values(), also, url, path, state)
    finally:  # a question is pushed even when the rest of its pass fails
        push_pending(url, path, state)
    if state["pending"]:
        raise SystemExit("a question is on its ticket but was not pushed; the next pass tries again")


if __name__ == "__main__":
    main()
