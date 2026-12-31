#!/usr/bin/env python3
"""One pass over a parent ticket and its children: what `agent-epic pass` and the service run. A Claude session that
can only read says what should change, and this makes the changes. Setup: docs/linear-agent.md.
"""

import datetime
import fcntl
import hashlib
import http.client
import json
import logging
import os
import re
import subprocess
import tempfile
import time
import urllib.request
import uuid
from contextlib import closing
from pathlib import Path

from receiver import NOW, Linear, connect
from runner import ACTIVE, CRITERIA, ROOT, blockers, config, is_open, open_children, open_tab, planned, read_secrets, under_way

log = logging.getLogger("epic")

PASSES_A_DAY = 50
READY_A_PASS = 3
OUTSTANDING = 5
UNDER_WAY = ("Ready", "In Progress", "In Review", "Ready to Merge")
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
EPIC = """query($id: String!) { viewer { id } issue(id: $id) {
  children(first: 50) { nodes { identifier } pageInfo { hasNextPage } } } }"""
TICKET = """query($id: String!) { issue(id: $id) { identifier url title description state { name } assignee { id }
  labels(first: 20) { nodes { name } } children(first: 50) { nodes { identifier state { name } } }
  inverseRelations(first: 50) { nodes { type issue { identifier state { name type } } } }
  comments(first: 25, orderBy: updatedAt) { nodes { id body updatedAt user { id } } } } }"""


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


def read_watched(linear, parent):
    """The agent's user id, and the watched tickets by id. Related tickets are left out: a mention in any note relates one."""
    also = [word for word in re.split(r"[\s\[\]',\"]+", config("epic.also")) if word not in ("", "-")]
    if wrong := [word for word in also if not re.fullmatch(ID, word)]:
        raise SystemExit(f"epic.also has what is no ticket id: {', '.join(wrong)}")
    epic = linear.graphql(EPIC, id=parent)
    children = epic["issue"]["children"]
    if children["pageInfo"]["hasNextPage"]:
        raise SystemExit(f"{parent} has more than 50 children")
    # A query each: Linear refuses a query that could return this much for every ticket.
    found = [linear.graphql(TICKET, id=ticket)["issue"] for ticket in (parent, *(c["identifier"] for c in children["nodes"]), *also)]
    if found[0]["identifier"] != parent:
        raise SystemExit(f"{parent} is now {found[0]['identifier']}: change epic.parent")
    return epic["viewer"]["id"], {ticket["identifier"]: ticket for ticket in found}


def is_note(comment, me):
    return (comment["user"] or {}).get("id") == me and comment["body"].startswith(NOTE)


def step(issue):
    """A build's steps from Ready to its merge are one: a pass has nothing to do at any of them."""
    return "under way" if issue["state"]["name"] in UNDER_WAY else issue["state"]["name"]


def is_outstanding(issue):
    """A Ready ticket that is blocked does not count: what blocks it may be waiting for its place."""
    waits = any(r["type"] == "blocks" and r["issue"]["state"]["type"] != "completed" for r in issue["inverseRelations"]["nodes"])
    return issue["state"]["name"] in UNDER_WAY and not (waits and issue["state"]["name"] == "Ready")


def fingerprint(me, watched):
    """Leaves out a pass's own note, which would otherwise start another. The agent's other comments count: a spike's
    findings are one."""
    seen = {
        name: [
            step(t),
            t["title"],
            t["description"],
            t["assignee"],
            sorted(label["name"] for label in t["labels"]["nodes"]),
            sorted([c["identifier"], step(c)] for c in t["children"]["nodes"]),
            sorted([r["type"], r["issue"]["identifier"], step(r["issue"])] for r in t["inverseRelations"]["nodes"]),
            sorted([c["id"], c["updatedAt"]] for c in t["comments"]["nodes"] if not is_note(c, me)),
        ]
        for name, t in watched.items()
    }
    return hashlib.sha256(json.dumps(seen, sort_keys=True).encode()).hexdigest()


def load(path):
    state = json.loads(path.read_text()) if path.exists() else {"seen": None}
    # asked: the ticket and the words of each question. pending: those on their tickets and not pushed yet. refused: what the last pass
    # returned that was not done.
    state = {"asked": [], "pending": [], "refused": [], "retried": None, "notes": {}} | state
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
            state["pending"].remove(question)
            save(path, state)


def words(text):
    return re.findall(r"\w+", text.lower())


def service_db():
    return closing(connect(os.environ["LINEAR_AGENT_DB"]))


def open_questions(watched):
    """What waits for the owner's answer, by ticket."""
    with service_db() as db:
        rows = db.execute("select * from asked").fetchall()
    return {row["ticket"]: row for row in rows if row["ticket"] in watched and is_open(row, watched[row["ticket"]])}


def take_comments_as_answers(linear, watched, owner_id):
    """A comment that mentions nobody reaches no planner, so this pass acts on it: its ticket goes back to Backlog. Returns
    whether there was one."""
    answered = [
        row for ticket, row in open_questions(watched).items()
        if any(c["user"] and c["user"]["id"] == owner_id and c["updatedAt"] > row["asked_at"] for c in watched[ticket]["comments"]["nodes"])
    ]  # fmt: skip
    with service_db() as db:
        heard = {job["ticket"] for job in db.execute(ACTIVE)}  # its planner has the message, a mention perhaps
    answered = [row for row in answered if row["ticket"] not in heard]
    for row in answered:
        issue = linear.issue(row["ticket"])
        if row["moved"] and issue["state"]["name"] == "Needs Human":
            linear.move(issue, "Backlog")
        with service_db() as db:
            db.execute("delete from asked where session_id = ?", (row["session_id"],))
    return bool(answered)


def can_hand_over(issue):
    """Whether a question may move it: not a ticket that the service has or may take, one that waits for the owner for another
    reason, a finished one, or a parent."""
    return issue["state"]["name"] == "Backlog" and not open_children(issue)


def post_question(ticket, body, moved, linear):
    """In a new thread of the agent's own, where a plain reply reaches the ticket's planner."""
    thread, now = linear.open_thread(ticket), time.time()
    with service_db() as db:  # before the question is there, or the answer could come first
        db.execute("insert or ignore into sessions (id, ticket, created_at, touched_at) values (?, ?, ?, ?)", (thread, ticket, now, now))
        db.execute(f"insert or replace into asked values (?, ?, ?, ?, {NOW})", (ticket, thread, body, moved))
    try:
        linear.post_activity(thread, {"type": "elicitation", "body": body})
    except Exception:
        with service_db() as db:
            db.execute("delete from asked where session_id = ?", (thread,))
        raise


def ask(questions, linear, watched, path, state):
    """Returns why each question on a ticket outside the epic was not asked. Repeated ones are only logged: an answer starts
    another pass. The session may not know its own question in other words, so a ticket has one open at a time."""
    refused, waiting = [], set(open_questions(watched))
    for question in questions:
        ticket, body = question["ticket"], unlinked(question["body"], watched)
        if ticket not in watched:
            refused.append(f"the question on {ticket} was not asked: it is not one of the epic's tickets")
        elif [ticket, words(body)] in state["asked"]:
            log.warning("not asked on %s, since it was asked before: %s", ticket, question["ask"])
        elif ticket in waiting:
            log.warning("not asked on %s, since another question there has no answer yet: %s", ticket, question["ask"])
        else:
            moved = can_hand_over(linear.issue(ticket))
            post_question(ticket, body, moved, linear)
            waiting.add(ticket)
            state["asked"].append([ticket, words(body)])
            state["pending"].append({"ticket": ticket, "ask": question["ask"], "url": watched[ticket]["url"]})
            save(path, state)  # first, so that a failure to move the ticket does not have it asked again
            issue = linear.issue(ticket)  # again: it can have been moved since
            linear.move(issue, "Needs Human" if moved and can_hand_over(issue) else None, os.environ["LINEAR_AGENT_OWNER_ID"])
    return refused


def criteria(text):
    """From the first "Done when" or acceptance criteria to the end. Where the section ends is not worth guessing: what
    follows it is mostly scope, which is no more a pass's to change."""
    found = CRITERIA.search(text)
    return found and text[found.start():].lstrip()


def edited(issue, changes, watched):
    """The description after the changes. Raises ValueError with why they cannot be made."""
    if under_way(issue):
        raise ValueError(f"it is in {issue['state']['name']}")
    text = issue["description"] or ""
    for change in changes:
        if not change["old"] or text.count(change["old"]) != 1:
            raise ValueError(f"its description does not have this exactly once: {change['old']!r}")
        text = text.replace(change["old"], unlinked(change["new"], watched))
    # Or the session could decide what done means and have it built.
    if criteria(text) != criteria(issue["description"] or ""):
        raise ValueError('only the owner or the planner writes its "Done when" and what is below it')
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
    if not issue["identifier"].startswith(f"{config('linear.team')}-"):
        return "it belongs to another team"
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
    moved, outstanding = 0, sum(is_outstanding(t) for name, t in watched.items() if name != parent)
    for ticket in dict.fromkeys(tickets):
        if ticket == parent or ticket not in watched:
            log.warning("%s was not moved to Ready: it is not one of the epic's tickets", ticket)
        elif moved == READY_A_PASS:
            log.warning("%s waits for the next pass: this one has moved %s", ticket, moved)
        elif outstanding + moved >= OUTSTANDING:
            log.warning("%s waits: %s of the epic's tickets are not merged yet", ticket, outstanding + moved)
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


def make_pass(linear, names, url, path, state):
    parent, team, agent, owner = names
    # Read before the session, so that what changes during it starts the next pass.
    me, watched = read_watched(linear, parent)
    linear.read_states(team)
    if take_comments_as_answers(linear, watched, os.environ["LINEAR_AGENT_OWNER_ID"]):
        me, watched = read_watched(linear, parent)
    seen = fingerprint(me, watched)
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
        "agent": agent, "owner": owner, "parent": parent, "cap": str(READY_A_PASS), "outstanding": str(OUTSTANDING), "asked": "\n".join(f"- {ticket}: {row['body']}" for ticket, row in open_questions(watched).items()) or "- none",
        "others": ", ".join(f"`{ticket}`" for ticket in watched if ticket != parent) or "none",
        "refused": "\n".join(f"- {reason}" for reason in state["refused"]) or "- nothing",
    }  # fmt: skip
    for key, value in values.items():
        prompt = prompt.replace(f"{{{key}}}", value)
    for name, ticket in watched.items():
        prompt += f"\n<description ticket={name}>\n{ticket['description'] or ''}\n</description>\n"
    answer = session(prompt, linear.token, f"{parent} epic", ("LINEAR_AGENT_SECRETS", config("epic.push_url_env")))
    # What it decided was for the epic as it was: a ticket can have been taken out of it, or its owner can have said no.
    _, watched = read_watched(linear, parent)
    if fingerprint(me, watched) != seen:
        return log.warning("the epic changed during the pass, so nothing was done; the next pass starts again")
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
    push_env = config("epic.push_url_env")
    url = os.environ.get(push_env, "") if push_env else ""
    if push_env and not url:
        raise SystemExit(f"epic.push_url_env names {push_env}, which is not set")

    secrets = read_secrets(Path(os.environ["LINEAR_AGENT_SECRETS"]))
    linear = Linear(secrets["LINEAR_CLIENT_ID"], secrets["LINEAR_CLIENT_SECRET"])
    path = Path(os.environ["STATE_DIRECTORY"]) / "epic.json"
    with path.with_suffix(".lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("another pass is running") from None
        state = load(path)
        try:
            make_pass(linear, names.values(), url, path, state)
        finally:  # a question is pushed even when the rest of its pass fails
            push_pending(url, path, state)
    if state["pending"]:
        raise SystemExit("a question is on its ticket but was not pushed; the next pass tries again")


if __name__ == "__main__":
    main()
