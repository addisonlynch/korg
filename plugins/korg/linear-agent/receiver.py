"""Receives webhooks: queues the Linear agent's sessions in SQLite, which runner.py works, and wakes it for the rest."""

import hashlib
import hmac
import json
import logging
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("linear-agent")

MAX_BUILDS = 2  # and one more when it fixes a clash with the default branch
MAX_CHATS = 1  # no higher: two messages in one thread would resume the same session at once

NOW = "strftime('%Y-%m-%dT%H:%M:%fZ', 'now')"  # SQL, in the form of Linear's own times

# sessions.id is Linear's agent session id. prior_state is set while the service has the ticket: its state from before,
# or Needs Human while it is a parent that cannot go on without the owner.
SCHEMA = """
create table if not exists sessions (
    id text primary key,
    ticket text not null,
    prior_state text,
    claude_session_id text,
    created_at real not null,
    touched_at real not null
);
create table if not exists events (key text primary key);
create table if not exists jobs (
    id integer primary key autoincrement,
    session_id text not null references sessions (id),
    kind text not null check (kind in ('start', 'build', 'reply', 'stop')),
    status text not null default 'queued' check (status in ('queued', 'running', 'done', 'cancelled')),
    payload text not null,
    created_at real not null
);
-- report is the builder's last reply, or why its last build ended without one.
create table if not exists builders (
    ticket text primary key,
    model text not null,
    claude_session_id text not null,
    report text
);
-- A pass's last question on each ticket, until the owner answers. moved: whether it put the ticket in Needs Human.
create table if not exists asked (
    ticket text primary key,
    session_id text not null references sessions (id),
    body text not null,
    moved integer not null,
    asked_at text not null
);
create table if not exists runs (
    job_id integer not null references jobs (id),
    ticket text not null,
    phase text not null,
    model text not null,
    claude_session_id text not null,
    started_at real not null,
    ended_at real not null,
    route text,
    cost_usd real
);
"""


def connect(path):
    db = sqlite3.connect(path, timeout=3, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("pragma journal_mode = wal")
    db.execute("pragma foreign_keys = on")
    return db


def signed(secret, body, signature):
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


def delegated(issue, session):
    return (issue.get("delegate") or {}).get("id") == session["appUserId"]


def receive(db, event, owner):
    """Queue one verified event. Returns (the kind of job queued, the activity to post in its thread); either is None
    when there is none, both for an ignored or repeated event."""
    session, activity = event["agentSession"], event.get("agentActivity") or {}
    if event["action"] == "created":
        sender, key = session.get("creatorId"), f"created:{session['id']}"
    elif event["action"] == "prompted":
        sender, key = activity.get("userId"), f"prompted:{activity.get('id')}"
    else:
        return None, None
    if sender != owner:
        log.warning("ignored %s from user %s", key, sender)
        return None, None
    if not session.get("issue"):
        return None, {"type": "error", "body": "I only work on tickets. Mention me on one, or delegate one to me."}

    sid, ticket, now = session["id"], session["issue"]["identifier"], time.time()
    db.execute("begin immediate")
    with db:
        if db.execute("insert or ignore into events values (?)", (key,)).rowcount == 0:
            return None, None
        known = db.execute("select 1 from sessions where id = ?", (sid,)).fetchone()
        if activity.get("signal") == "stop":
            if not known:
                # The session's created event may still be waiting for a retry, which must not start what was stopped.
                db.execute("insert or ignore into events values (?)", (f"created:{sid}",))
                return None, {"type": "response", "body": "Nothing is running in this thread."}
            db.execute("update jobs set status = 'cancelled' where session_id = ? and status = 'queued'", (sid,))
            kind, reply = "stop", "Stopping."
        elif known and event["action"] == "created":
            return None, None  # a retry that a later message overtook: that message started the session
        else:
            db.execute(
                "insert or ignore into sessions (id, ticket, created_at, touched_at) values (?, ?, ?, ?)",
                (sid, ticket, now, now),
            )
            kind, reply = "reply" if known else "start", "On it."
        db.execute(
            "insert into jobs (session_id, kind, payload, created_at) values (?, ?, ?, ?)",
            (sid, kind, json.dumps(event), now),
        )
    log.info("queued %s for %s (%s)", kind, ticket, key)
    return kind, {"type": "thought", "body": reply}


def claim(db, stopping=()):
    """Mark the next job running and return it, or None. Stops skip the caps, since they free a slot. A message to a
    session in `stopping` waits, or it would be stopped too."""
    db.execute("begin immediate")
    with db:
        running = "select count(*) from jobs where status = 'running' and kind"
        other = "select 1 from jobs o join sessions t on t.id = o.session_id where t.ticket = s.ticket and o.id != j.id and"
        job = db.execute("select id from jobs where status = 'queued' and kind = 'stop' order by id").fetchone()
        if job is None and db.execute(f"{running} in ('start', 'reply')").fetchone()[0] < MAX_CHATS:
            job = db.execute(
                "select j.id from jobs j join sessions s on s.id = session_id where status = 'queued' and kind != 'build'"
                f" and session_id not in ({', '.join('?' * len(stopping))})"
                f" and not exists ({other} o.status = 'running' and o.kind = 'stop') order by j.id",
                stopping,
            ).fetchone()
        builds = db.execute(f"{running} = 'build'").fetchone()[0]
        if job is None and builds <= MAX_BUILDS:
            clash = "json_extract(payload, '$.base') is not null"
            job = db.execute(
                # A build waits for its ticket's messages, which may change it.
                "select j.id from jobs j join sessions s on s.id = session_id where status = 'queued' and kind = 'build'"
                f" and ({clash} or ? < ?)"
                f" and not exists ({other} (o.status = 'running' or o.status = 'queued' and o.kind != 'build')) order by {clash} desc, j.id",
                (builds, MAX_BUILDS),
            ).fetchone()
        if job is None:
            return None
        return db.execute("update jobs set status = 'running' where id = ? returning *", (job["id"],)).fetchall()[0]


def call(url, body, headers):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, body, headers), timeout=10) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        text = e.read().decode(errors="replace")
        # Linear answers 400 over its rate limit, which passes. Any other 4xx would be refused again.
        if e.code < 500 and e.code not in (401, 429) and "RATELIMITED" not in text:
            raise RuntimeError(f"{url} refused the request: {text}") from e
        e.add_note(text)
        raise


ISSUE = """id identifier priority description state { name type } assignee { id } delegate { id }
  labels(first: 20) { nodes { id name } }
  children(first: 50) { nodes { identifier state { name type } } }
  inverseRelations(first: 50) { nodes { type issue { identifier state { name type } } } }"""


class Linear:
    def __init__(self, client_id, client_secret):
        self.client_id, self.client_secret, self.token = client_id, client_secret, None
        self.states = {}  # the team's, by name

    def mint(self):
        # Must equal the scope in bin/linear-agent-token: a mint with another scope revokes every outstanding app token.
        form = {
            "grant_type": "client_credentials",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "scope": "read,write,app:assignable,app:mentionable",
        }
        self.token = call("https://api.linear.app/oauth/token", urllib.parse.urlencode(form).encode(), {})[
            "access_token"
        ]

    def graphql(self, query, **variables):
        body = json.dumps({"query": query, "variables": variables}).encode()
        if self.token is None:
            self.mint()
        try:
            answer = self._post(body)
        except urllib.error.HTTPError as e:
            if e.code != 401:
                raise
            self.mint()
            answer = self._post(body)
        if answer.get("errors"):
            raise RuntimeError(f"Linear refused the request: {answer['errors']}")
        return answer["data"]

    def _post(self, body):
        headers = {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}
        return call("https://api.linear.app/graphql", body, headers)

    def post_activity(self, session_id, content, ephemeral=False):
        self.graphql(
            "mutation($input: AgentActivityCreateInput!) { agentActivityCreate(input: $input) { success } }",
            input={"agentSessionId": session_id, "content": content, "ephemeral": ephemeral},
        )

    def read_states(self, team):
        query = "query($key: String!) { teams(filter: { key: { eq: $key } }) { nodes { states { nodes { id name } } } } }"
        teams = self.graphql(query, key=team)["teams"]["nodes"]
        self.states = {state["name"]: state["id"] for found in teams for state in found["states"]["nodes"]}

    def issue(self, ticket):
        return self.graphql(f"query($id: String!) {{ issue(id: $id) {{ {ISSUE} }} }}", id=ticket)["issue"]

    def ready(self, team):
        query = (
            "query($key: String!, $after: String) { issues(first: 25, after: $after, filter: { team: { key: { eq: $key } },"
            f' state: {{ name: {{ eq: "Ready" }} }} }}) {{ nodes {{ {ISSUE} }} pageInfo {{ hasNextPage endCursor }} }} }}'
        )
        found, page = [], {"hasNextPage": True, "endCursor": None}
        while page["hasNextPage"]:
            answer = self.graphql(query, key=team, after=page["endCursor"])["issues"]
            found, page = found + answer["nodes"], answer["pageInfo"]
        return found

    def open_thread(self, ticket):
        query = "mutation($input: AgentSessionCreateOnIssue!) { agentSessionCreateOnIssue(input: $input) { agentSession { id } } }"
        opened = self.graphql(query, input={"issueId": self.issue(ticket)["id"]})
        return opened["agentSessionCreateOnIssue"]["agentSession"]["id"]

    def comment(self, comment_id):
        return self.graphql("query($id: String!) { comment(id: $id) { body user { id } } }", id=comment_id)["comment"]

    def post_comment(self, issue, body):
        query = "mutation($input: CommentCreateInput!) { commentCreate(input: $input) { comment { id } } }"
        return self.graphql(query, input={"issueId": issue["id"], "body": body})["commentCreate"]["comment"]["id"]

    def edit_comment(self, comment_id, body):
        query = "mutation($id: String!, $input: CommentUpdateInput!) { commentUpdate(id: $id, input: $input) { success } }"
        self.graphql(query, id=comment_id, input={"body": body})

    def move(self, issue, state, assignee=None):
        """No state leaves the ticket in its own: setting it again could undo a move made since it was read."""
        fields = {"stateId": self.states[state]} if state else {}
        if assignee:
            fields["assigneeId"] = assignee
            if (issue["assignee"] or {}).get("id") == assignee:  # Linear tells them only when the assignee changes
                self.update(issue, assigneeId=None)
        self.update(issue, **fields)

    def update(self, issue, **fields):
        self.graphql(
            "mutation($id: String!, $input: IssueUpdateInput!) { issueUpdate(id: $id, input: $input) { success } }",
            id=issue["id"],
            input=fields,
        )

    def remove_label(self, issue, name):
        for label in issue["labels"]["nodes"]:
            if label["name"] == name:
                self.graphql(
                    "mutation($id: String!, $label: String!) { issueRemoveLabel(id: $id, labelId: $label) { success } }",
                    id=issue["id"],
                    label=label["id"],
                )


def make_server(address, db_path, secret, owner, linear, healthy, github_secret, wake):
    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def answer(self, status):
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            """For a monitor on another machine: this thread answers even when the queue loop is stuck."""
            self.answer(200 if healthy() else 503)

        def do_POST(self):
            length = self.headers.get("Content-Length", "")
            if not re.fullmatch("[0-9]{1,6}", length):
                return self.answer(400)
            body = self.rfile.read(int(length))
            if github := self.headers.get("X-Hub-Signature-256"):
                if not github_secret or not signed(github_secret, body, github.removeprefix("sha256=")):
                    return self.answer(401)
                wake("github", self.headers.get("X-GitHub-Event") == "workflow_run")
                return self.answer(200)
            if not signed(secret, body, self.headers.get("Linear-Signature", "")):
                return self.answer(401)
            # No age check on webhookTimestamp: Linear's retries come up to six hours later, and a replay is already
            # harmless because events are deduplicated on ids inside the signed body.
            event = json.loads(body)
            if event.get("type") != "AgentSessionEvent":
                wake("linear", event.get("type") == "Issue")  # it only says when to look: what to do is read from Linear, whoever caused it
                return self.answer(200)
            try:
                with closing(connect(db_path)) as db:
                    kind, activity = receive(db, event, owner)
            except Exception:
                log.exception("could not queue the event; Linear will retry it")
                return self.answer(500)
            # Answer first: Linear allows the webhook 5 s, and the activity is a call back to Linear.
            self.answer(200)
            sid = event["agentSession"]["id"]
            if activity:
                try:
                    linear.post_activity(sid, activity)
                except Exception:
                    log.exception("could not post the activity for session %s", sid)
            # CI's dispatcher takes any ticket that still has the label, and a start job can wait hours for a slot. A
            # delegation hands the ticket to the agent even if the runner then refuses it; a mention may not ask for a build.
            if kind == "start":
                ticket = event["agentSession"]["issue"]["identifier"]
                try:
                    issue = linear.issue(ticket)
                    if delegated(issue, event["agentSession"]):
                        linear.remove_label(issue, "agent-ready")
                except Exception:
                    log.exception("could not remove agent-ready from %s", ticket)

    with closing(connect(db_path)) as db:
        db.executescript(SCHEMA)
    return ThreadingHTTPServer(address, Handler)
