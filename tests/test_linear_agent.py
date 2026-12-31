"""The Linear agent service: what it queues, what it starts, and one ticket worked end to end by a stub `claude`."""

import hashlib
import hmac
import json
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import closing

import pytest

from helpers import BIN, write_executable

sys.path.insert(0, str(BIN.parent / "linear-agent"))
import receiver  # noqa: E402
import runner  # noqa: E402

OWNER, APP = "owner-id", "app-id"
# Records its arguments, GitHub token and memory limit, then answers with the next line of `answers`. Like Claude Code, it
# leaves a transcript under the session's id. `hang` makes a builder run until it is killed.
CLAUDE_STUB = """#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
d, argv = Path(os.environ["STUB_DIR"]), sys.argv[1:]
with (d / "runs").open("a") as f:
    f.write(json.dumps({"argv": argv, "token": os.environ["GH_TOKEN"], "memory": os.environ["MEMORY"],
                        "background": os.environ["CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"]}) + "\\n")
if "--session-id" in argv:
    transcripts = Path.home() / ".claude/projects/p"
    transcripts.mkdir(parents=True, exist_ok=True)
    (transcripts / (argv[argv.index("--session-id") + 1] + ".jsonl")).touch()
if (d / "hang").exists() and os.environ["GH_TOKEN"] == "push":
    time.sleep(60)
answers = (d / "answers").read_text().splitlines()
(d / "answers").write_text("\\n".join(answers[1:]))
print(json.dumps({"structured_output": json.loads(answers[0]), "total_cost_usd": 0.1}))
"""
# Runs the command after its options in place, as `systemd-run --scope` does.
SYSTEMD_RUN_STUB = """#!/usr/bin/env python3
import os, sys
memory = next(a for a in sys.argv if a.startswith("MemoryMax=")).split("=")[1]
command = sys.argv[sys.argv.index("--") + 1:]
os.execvpe(command[0], command, os.environ | {"MEMORY": memory})
"""


def event(sid="s1", ticket="ABC-1", action="created", sender=OWNER, body=None, signal=None, key="a1"):
    session = {"id": sid, "appUserId": APP, "creatorId": sender, "issue": {"identifier": ticket} if ticket else None}
    out = {"action": action, "agentSession": session}
    if action == "prompted":
        out["agentActivity"] = {"id": key, "userId": sender, "signal": signal, "content": {"body": body or ""}}
    return out


TYPES = {"Backlog": "backlog", "Ready": "unstarted", "Done": "completed", "Canceled": "canceled"}


def in_state(name):
    return {"name": name, "type": TYPES.get(name, "started")}


class FakeLinear:
    """Tickets, by their ids: a state, labels, children and blockers. ABC-1 is there from the start."""

    token = "token"
    states = dict.fromkeys(["Backlog", "Ready", "In Progress", "In Review", "Needs Human", "Done", "Canceled"])

    def __init__(self, labels=(), description="## Done when\n\nIt works."):
        self.tickets, self.said, self.moves = {}, [], []
        self.add("ABC-1", labels=set(labels), description=description)

    def add(self, ticket, state="Backlog", children=(), blocked_by=(), **fields):
        self.tickets[ticket] = {"state": state, "children": children, "blocked_by": blocked_by, "labels": set(), "priority": 0, "description": "## Done when\n\nIt works."} | fields  # fmt: skip

    @property
    def state(self):
        return self.tickets["ABC-1"]["state"]

    def issue(self, ticket):
        t = self.tickets[ticket]
        near = {other: {"identifier": other, "state": in_state(self.tickets[other]["state"])} for other in (*t["children"], *t["blocked_by"])}
        return {
            "id": ticket, "identifier": ticket, "priority": t["priority"], "description": t["description"],
            "state": in_state(t["state"]), "delegate": {"id": APP},
            "labels": {"nodes": [{"id": name, "name": name} for name in t["labels"]]},
            "children": {"nodes": [near[child] for child in t["children"]]},
            "inverseRelations": {"nodes": [{"type": "blocks", "issue": near[blocker]} for blocker in t["blocked_by"]]},
        }  # fmt: skip

    def ready(self, team):
        return [self.issue(ticket) for ticket, t in self.tickets.items() if t["state"] == "Ready"]

    def open_thread(self, ticket):
        return f"thread-{ticket}"

    def move(self, issue, state, assignee=None):
        ticket = issue["identifier"]
        self.tickets[ticket]["state"] = state
        self.moves.append((ticket, state, assignee))

    def remove_label(self, issue, name):
        self.tickets[issue["identifier"]]["labels"].discard(name)

    def post_activity(self, sid, content, ephemeral=False):
        self.said.append((content["type"], content["body"]))


@pytest.fixture
def db(tmp_path):
    with closing(receiver.connect(tmp_path / "agent.db")) as db:
        db.executescript(receiver.SCHEMA)
        yield db


def jobs(db):
    return [tuple(row) for row in db.execute("select kind, status from jobs order by id")]


def test_start_needs_no_sudo_binary_but_a_team_and_a_name(tmp_path, monkeypatch):
    (tmp_path / "bash").symlink_to(shutil.which("bash"))
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    with pytest.raises(SystemExit, match="has no linear.team, linear.agent"):
        runner.main()


def test_signature():
    good = "88aab3ede8d3adf94d26ab90d3bafd4a2083070c3bcce9c014ee04a443847c0b"
    assert receiver.signed("secret", b"hello", good)
    assert not receiver.signed("secret", b"hello!", good)


@pytest.mark.parametrize("now, sent", [(OWNER, [None, OWNER]), ("someone", [OWNER])])
def test_owner_who_has_the_ticket_already_is_assigned_it_anew(monkeypatch, now, sent):
    linear, inputs = receiver.Linear("id", "secret"), []
    linear.states = {"Needs Human": "s1"}
    monkeypatch.setattr(linear, "graphql", lambda query, id, input: inputs.append(input))
    linear.move({"id": "i1", "assignee": {"id": now}}, "Needs Human", OWNER)
    assert [i["assigneeId"] for i in inputs] == sent
    assert inputs[-1]["stateId"] == "s1"


def test_only_the_owner_is_heard_and_once(db):
    assert receiver.receive(db, event(sender="someone"), OWNER) == (None, None)
    assert receiver.receive(db, event(), OWNER)[0] == "start"
    assert receiver.receive(db, event(), OWNER) == (None, None)
    assert receiver.receive(db, event(action="prompted", body="yes"), OWNER)[0] == "reply"
    assert jobs(db) == [("start", "queued"), ("reply", "queued")]


def test_stop_cancels_what_waits(db):
    receiver.receive(db, event(), OWNER)
    assert receiver.receive(db, event(action="prompted", signal="stop"), OWNER)[0] == "stop"
    assert jobs(db) == [("start", "cancelled"), ("stop", "queued")]


def queue(db, sid, ticket, kind):
    db.execute("insert or ignore into sessions values (?, ?, null, null, 0, 0)", (sid, ticket))
    db.execute("insert into jobs (session_id, kind, payload, created_at) values (?, ?, ?, 0)", (sid, kind, '{"since": "Backlog", "instructions": ""}'))


def claimed(db):
    job = receiver.claim(db)
    return job and (job["session_id"], job["kind"])


def test_two_builds_and_one_message_run_at_once(db):
    for n in (1, 2, 3):
        queue(db, f"s{n}", f"ABC-{n}", "build")
    queue(db, "s4", "ABC-4", "reply")
    queue(db, "s5", "ABC-5", "reply")
    assert [claimed(db) for _ in range(4)] == [("s4", "reply"), ("s1", "build"), ("s2", "build"), None]
    queue(db, "s1", "ABC-1", "stop")
    assert claimed(db) == ("s1", "stop")


def test_a_message_joins_a_running_build_and_goes_before_a_waiting_one(db):
    queue(db, "s1", "ABC-1", "build")
    assert claimed(db) == ("s1", "build")
    queue(db, "s1", "ABC-1", "reply")
    queue(db, "s1", "ABC-1", "build")  # its ticket's first build is still running
    queue(db, "s2", "ABC-2", "build")
    queue(db, "s2b", "ABC-2", "start")  # waits for the one message slot, and ABC-2's build waits for it
    assert claimed(db) == ("s1", "reply")
    assert claimed(db) is None


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A cloned project, with a stub `claude` on PATH and an empty home."""
    origin, root, stubs = tmp_path / "origin", tmp_path / "root", tmp_path / "stubs"
    stubs.mkdir()
    (tmp_path / "home").mkdir()
    write_executable(stubs / "claude", CLAUDE_STUB)
    write_executable(stubs / "systemd-run", SYSTEMD_RUN_STUB)
    # has_pr() finds no PR, and pr_since() finds an open one.
    write_executable(stubs / "gh", """#!/bin/sh\ncase "$*" in *"--state all"*) echo '[{"state": "OPEN", "mergedAt": null}]' ;; *) echo '[]' ;; esac\n""")
    write_executable(stubs / "systemctl", '#!/bin/sh\necho "$@" >> "$STUB_DIR/systemctl_argv"\n')
    for name, value in {"STUB_DIR": stubs, "GH_TOKEN": "read", "HOME": tmp_path / "home", "PATH": f"{stubs}:{runner.os.environ['PATH']}"}.items():
        monkeypatch.setenv(name, str(value))
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "t")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "t@example.com")
    subprocess.run(["git", "init", "-q", "-b", "main", origin], check=True)
    (origin / ".korg.yml").write_text(
        "commands:\n  worktree_setup: 'echo $MEMORY > \"{root}/../setup-ran\"'\n"
        "linear:\n  team: ABC\n  agent: Robin\nplanning:\n  hazards: docs/hazards.md\n"
    )
    subprocess.run(["git", "add", "-A"], cwd=origin, check=True)
    subprocess.run(["git", "commit", "-qm", "first"], cwd=origin, check=True)
    subprocess.run(["git", "clone", "-q", origin, root], check=True)
    monkeypatch.setattr(runner, "ROOT", root)
    return root


def service(tmp_path, linear):
    return runner.Runner(tmp_path / "agent.db", linear, OWNER, "push")


def work_next(service, db):
    job = receiver.claim(db)
    service.work(job)
    return job["kind"]


def answer(tmp_path, *turns):
    turns = [{"reply": reply, "next": then, "instructions": instructions} for reply, then, instructions in turns]
    (tmp_path / "stubs/answers").write_text("\n".join(map(json.dumps, turns)))


def runs(tmp_path):
    return [json.loads(line) for line in (tmp_path / "stubs/runs").read_text().splitlines()]


def option(run, name):
    return run["argv"][run["argv"].index(name) + 1]


def test_delegated_ticket_is_planned_then_built(tmp_path, db, project):
    linear = FakeLinear(["agent-ready"])
    agent = service(tmp_path, linear)
    answer(tmp_path, ("Planned.", "build", ""), ("PR is open.", "In Review", ""))
    receiver.receive(db, event(), OWNER)

    assert work_next(agent, db) == "start"
    assert not (tmp_path / "setup-ran").exists()
    agent.pick()
    assert work_next(agent, db) == "build"
    assert "agent-ready" not in linear.tickets["ABC-1"]["labels"]
    assert (tmp_path / "setup-ran").read_text() == "4G\n"

    assert linear.moves == [("ABC-1", state, None) for state in ("Ready", "In Progress", "In Review")]
    assert [body for kind, body in linear.said if kind == "response"] == ["Planned.", "PR is open."]
    plan, build = runs(tmp_path)
    assert (option(plan, "--model"), plan["token"], plan["memory"]) == ("sonnet", "read", "2G")
    assert (option(build, "--model"), build["token"], build["memory"]) == ("opus", "push", "4G")
    assert "Skill(korg:agent-ticket)" in option(plan, "--disallowedTools")
    assert "Skill" not in option(build, "--disallowedTools")
    assert option(plan, "--session-id") != option(build, "--session-id")
    for run in (plan, build):
        assert run["background"] == "1" and "Monitor" in option(run, "--disallowedTools")
        prompt = option(run, "--append-system-prompt")
        assert "docs/hazards.md" in prompt and "You are Robin." in prompt
        assert option(run, "--plugin-dir") == str(BIN.parent)
        assert option(run, "--mcp-config") == str(project / ".mcp.json")


@pytest.mark.parametrize(("own_commit", "built_on"), [(False, "the blocker's merge"), (True, "the ticket's own")])
def test_build_starts_from_the_latest_main_unless_the_branch_has_commits(tmp_path, db, project, own_commit, built_on):
    agent = service(tmp_path, FakeLinear(["agent-ready"]))
    answer(tmp_path, ("Planned.", "build", ""), *[("PR is open.", "In Review", "")] * 3)
    receiver.receive(db, event(), OWNER)
    work_next(agent, db)
    if own_commit:
        commit(agent.worktree("ABC-1"), "the ticket's own")
    commit(tmp_path / "origin", "the blocker's merge")
    agent.pick()
    assert work_next(agent, db) == "build"
    assert runner.git("log", "-1", "--format=%s", cwd=agent.worktree("ABC-1")) == built_on
    assert ["this left: commits that are not pushed." in option(run, "-p") for run in runs(tmp_path)[2:]] == [True] * 2 * own_commit


def test_ready_ticket_with_no_plan_is_planned_first(tmp_path, db, project):
    linear = FakeLinear(description="Make it blue.")
    linear.tickets["ABC-1"]["state"] = "Ready"
    agent = service(tmp_path, linear)
    answer(tmp_path, ("Planned.", "build", "Mind the header."), ("PR is open.", "In Review", ""))
    agent.pick()
    assert work_next(agent, db) == "start"
    assert work_next(agent, db) == "build"
    plan, build = runs(tmp_path)
    assert "has no plan yet" in option(plan, "-p")
    assert "Mind the header." not in option(build, "-p")
    assert linear.moves == [("ABC-1", "In Progress", None), ("ABC-1", "In Review", None)]


def test_blocked_ticket_waits_and_one_with_a_canceled_blocker_goes_to_the_owner(tmp_path, db, project):
    linear = FakeLinear()
    linear.tickets["ABC-1"] |= {"state": "Ready", "blocked_by": ["ABC-2"]}
    linear.add("ABC-2")
    agent = service(tmp_path, linear)
    agent.pick()
    assert jobs(db) == []
    linear.tickets["ABC-2"]["state"] = "Canceled"
    agent.pick()
    work_next(agent, db)
    assert linear.state == "Needs Human"
    assert "blocked by ABC-2, which was canceled" in linear.said[-1][1]


def test_change_to_an_open_pr_goes_to_the_builder_at_once(tmp_path, db, project):
    linear = FakeLinear()
    linear.tickets["ABC-1"]["state"] = "In Review"
    write_executable(tmp_path / "stubs/gh", "#!/bin/sh\necho '[{\"state\": \"OPEN\", \"mergedAt\": null}]'\n")
    agent = service(tmp_path, linear)
    answer(tmp_path, ("On it.", "build", "Make it red."), ("Changed.", "In Review", ""))
    receiver.receive(db, event(action="prompted", body="make it red"), OWNER)
    work_next(agent, db)
    assert work_next(agent, db) == "build"
    assert option(runs(tmp_path)[1], "-p").endswith("Make it red.")
    assert [state for _, state, _ in linear.moves] == ["In Progress", "In Review"]


def test_change_is_not_built_once_its_ticket_is_merged(tmp_path, db, project):
    linear = FakeLinear()
    linear.tickets["ABC-1"]["state"] = "Done"
    agent = service(tmp_path, linear)
    db.execute("insert into sessions values ('s1', 'ABC-1', null, null, 0, 0)")
    agent.queue("s1", "build", since="In Review", instructions="Make it red.")
    work_next(agent, db)
    assert linear.moves == []
    assert linear.said == [("thought", "The ticket was moved to Done, so I built nothing. Make it red.")]


def test_answer_does_not_reopen_a_ticket_canceled_meanwhile(tmp_path, db, project, monkeypatch):
    linear = FakeLinear()
    agent = service(tmp_path, linear)

    def run(*_):
        linear.tickets["ABC-1"]["state"] = "Canceled"
        return {"reply": "Planned.", "next": "build", "instructions": ""}

    monkeypatch.setattr(agent, "run", run)
    receiver.receive(db, event(), OWNER)
    work_next(agent, db)
    assert linear.moves == []
    assert linear.said[-1] == ("thought", "The ticket was moved to Canceled while I answered, so I left it there.")


def test_parent_is_built_child_by_child_then_checked(tmp_path, db, project):
    linear = FakeLinear()
    linear.tickets["ABC-1"] |= {"state": "Ready", "children": ["ABC-2", "ABC-3", "ABC-4"]}
    linear.add("ABC-2")
    linear.add("ABC-3", blocked_by=["ABC-2"])
    linear.add("ABC-4", "Done")
    agent = service(tmp_path, linear)
    built = ("PR is open.", "In Review", "")
    answer(tmp_path, built, built, ("All there.", "Done", ""))

    def states():
        return [linear.tickets[f"ABC-{n}"]["state"] for n in (1, 2, 3)]

    agent.pick()
    assert work_next(agent, db) == "start"
    assert states() == ["In Progress", "Ready", "Ready"]
    for child in ("ABC-2", "ABC-3"):
        agent.pick()
        assert work_next(agent, db) == "build"
        assert linear.moves[-1] == (child, "In Review", None)
        agent.pick()
        assert claimed(db) is None  # the next waits for the merge
        linear.tickets[child]["state"] = "Done"
    agent.pick()
    assert work_next(agent, db) == "start"
    assert "Every child of this ticket is closed" in option(runs(tmp_path)[-1], "-p")
    assert states() == ["Done", "Done", "Done"]


def test_child_the_owner_keeps_is_left_alone(tmp_path, db, project):
    linear = FakeLinear()
    linear.tickets["ABC-1"] |= {"state": "Ready", "children": ["ABC-2", "ABC-3"]}
    linear.add("ABC-2")
    linear.add("ABC-3", "In Progress")
    agent = service(tmp_path, linear)
    agent.pick()
    assert work_next(agent, db) == "start"
    assert [t["state"] for t in linear.tickets.values()] == ["In Progress", "Ready", "In Progress"]
    assert linear.said[-1] == ("thought", "Building these children, each in its own PR once nothing blocks it: ABC-2.")


def test_child_is_queued_once_when_linears_answer_is_lost(tmp_path, db, project, monkeypatch):
    linear = FakeLinear()
    linear.tickets["ABC-1"] |= {"state": "Ready", "children": ["ABC-2"]}
    linear.add("ABC-2")
    agent = service(tmp_path, linear)
    agent.pick()
    move = linear.move

    def lost(issue, state, assignee=None):
        move(issue, state, assignee)
        if issue["identifier"] == "ABC-2":
            raise OSError("no answer")

    def meanwhile(_):  # its build starts before the retry
        linear.tickets["ABC-2"]["state"] = "In Progress"

    monkeypatch.setattr(linear, "move", lost)
    monkeypatch.setattr(runner.time, "sleep", meanwhile)
    work_next(agent, db)
    assert linear.moves == [("ABC-1", "In Progress", None), ("ABC-2", "Ready", None)]


def test_parent_says_why_nothing_moves_and_stop_takes_its_children_back(tmp_path, db, project):
    linear = FakeLinear()
    linear.tickets["ABC-1"] |= {"state": "Ready", "children": ["ABC-2", "ABC-3"]}
    linear.add("ABC-2", "Needs Human")
    linear.add("ABC-3", blocked_by=["ABC-2"])
    agent = service(tmp_path, linear)
    agent.pick()
    work_next(agent, db)
    agent.pick()
    agent.pick()
    held = ("thought", "Nothing here can start: ABC-2 is in Needs Human; ABC-3 waits for ABC-2.")
    assert linear.said.count(held) == 1
    assert linear.moves.count(("ABC-1", "Needs Human", OWNER)) == 1
    assert linear.state == "Needs Human"
    receiver.receive(db, event(sid="thread-ABC-1", action="prompted", signal="stop"), OWNER)
    assert work_next(agent, db) == "stop"
    assert [t["state"] for t in linear.tickets.values()] == ["Backlog", "Needs Human", "Backlog"]


def test_stuck_parent_goes_on_once_a_child_can_move(tmp_path, db, project):
    linear = FakeLinear()
    linear.tickets["ABC-1"] |= {"state": "Ready", "children": ["ABC-2", "ABC-3"]}
    linear.add("ABC-2", "Needs Human")
    linear.add("ABC-3", blocked_by=["ABC-2"])
    agent = service(tmp_path, linear)
    agent.pick()
    work_next(agent, db)
    agent.pick()
    assert linear.state == "Needs Human"
    linear.tickets["ABC-2"]["state"] = "Done"
    service(tmp_path, linear).pick()  # after a restart
    assert linear.state == "In Progress"


def test_owners_own_needs_human_on_a_parent_stays(tmp_path, db, project):
    linear = FakeLinear()
    linear.tickets["ABC-1"] |= {"state": "Ready", "children": ["ABC-2"]}
    linear.add("ABC-2")
    agent = service(tmp_path, linear)
    agent.pick()
    work_next(agent, db)
    linear.tickets["ABC-1"]["state"] = "Needs Human"
    agent.pick()
    agent.pick()
    assert linear.state == "Needs Human"


def test_stop_on_a_parent_ends_the_build_of_a_canceled_child(tmp_path, db, project, monkeypatch):
    linear = FakeLinear()
    linear.tickets["ABC-1"]["children"] = ["ABC-2", "ABC-3"]
    linear.add("ABC-2", "Done")
    linear.add("ABC-3", "Canceled")
    agent = service(tmp_path, linear)
    queue(db, "s1", "ABC-1", "stop")
    db.execute("insert into sessions values ('s3', 'ABC-3', null, null, 0, 0)")
    agent.queue("s3", "build", ready=True)
    order, halt = [], agent.halt_ticket
    monkeypatch.setattr(agent, "halt_ticket", lambda ticket: (order.append(ticket), halt(ticket)))
    assert work_next(agent, db) == "stop"
    assert jobs(db)[:2] == [("stop", "done"), ("build", "cancelled")]
    assert order == ["ABC-1", "ABC-3", "ABC-2"]  # the one being built does not wait for the rest


def test_builder_session_lasts_until_its_model_changes(tmp_path, db, project):
    linear = FakeLinear(["model:haiku"])
    agent = service(tmp_path, linear)
    answer(tmp_path, *[("Built.", "In Review", "")] * 3)
    for labels in ({"model:haiku"}, set(), {"model:opus"}):
        linear.tickets["ABC-1"]["labels"] = labels
        queue(db, "s1", "ABC-1", "build")
        work_next(agent, db)
    first, again, new = runs(tmp_path)
    assert option(again, "--resume") == option(first, "--session-id")
    assert [option(run, "--model") for run in (first, again, new)] == ["haiku", "haiku", "opus"]
    assert option(new, "--session-id") != option(first, "--session-id")


OPEN_PR = '[{"state": "OPEN", "mergedAt": null}]'


def build_ending(tmp_path, db, *turns, dirty=True, pushed=False, pr="[]", labels=()):
    """Run a build whose turns end as given, its worktree and PR the same throughout. Returns Linear and all that was said."""
    linear = FakeLinear(labels)
    agent = service(tmp_path, linear)
    agent.add_worktree("ABC-1")
    agent.marker("ABC-1").touch()
    if dirty:
        (agent.worktree("ABC-1") / "new.py").touch()
    if pushed:
        commit(agent.worktree("ABC-1"), "the work")
        runner.git("push", "-q", "origin", "HEAD", cwd=agent.worktree("ABC-1"))
    write_executable(tmp_path / "stubs/gh", f"#!/bin/sh\ncase \"$*\" in *'--head agent/ABC-1 '*) echo '{pr}' ;; esac\n")
    answer(tmp_path, *turns)
    queue(db, "s1", "ABC-1", "build")
    work_next(agent, db)
    return linear, [body for _, body in linear.said if body != "Building."]


def test_build_that_stops_early_is_sent_back_and_its_reply_is_not_posted(tmp_path, db, project):
    turns = [("Reviewers are running.", "In Review", ""), ("Go on?", "Needs Human", ""), ("Red or blue?", "Needs Human", "")]
    linear, said = build_ending(tmp_path, db, *turns)
    assert said == ["Not finished yet, so I am carrying on."] * 2 + ["Red or blue?"]
    assert linear.moves == [("ABC-1", "In Progress", None), ("ABC-1", "Needs Human", OWNER)]
    first, second, third = runs(tmp_path)
    assert option(second, "--resume") == option(third, "--resume") == option(first, "--session-id")
    assert "this left: uncommitted changes, no open PR." in option(second, "-p")


def test_question_asked_again_goes_to_the_owner(tmp_path, db, project):
    linear, said = build_ending(tmp_path, db, *[("Red or blue?", "Needs Human", "")] * 3)
    assert len(runs(tmp_path)) == 2
    assert (linear.state, said[-1]) == ("Needs Human", "Red or blue?")


def test_build_that_never_finishes_goes_to_the_owner(tmp_path, db, project):
    linear, said = build_ending(tmp_path, db, *[("Later.", "unfinished", "")] * 4, dirty=False, pr=OPEN_PR)
    assert len(runs(tmp_path)) == 3
    assert linear.state == "Needs Human"
    assert said[-1] == "I stopped 3 times before this was finished. What is left: the work reported as unfinished.\n\nLater."


@pytest.mark.parametrize("then, turns", [("Done", 3), ("Needs Human", 1)])
def test_pushed_work_without_a_pr_is_not_done(tmp_path, db, project, then, turns):
    linear, _ = build_ending(tmp_path, db, *[("The answer.", then, "")] * 3, dirty=False, pushed=True)
    assert (len(runs(tmp_path)), linear.state) == (turns, "Needs Human")


@pytest.mark.parametrize("then, dirty, labels", [("Needs Human", False, ()), ("Done", False, ()), ("Done", True, ["Spike"])])
def test_refusal_and_spike_end_without_a_pr(tmp_path, db, project, then, dirty, labels):
    linear, said = build_ending(tmp_path, db, ("The answer.", then, ""), dirty=dirty, labels=labels)
    assert (linear.state, said) == (then, ["The answer."])


@pytest.mark.parametrize(
    "state, merged, turns",
    [("OPEN", None, 1), ("MERGED", "2999-01-01T00:00:00Z", 1), ("MERGED", "2020-01-01T00:00:00Z", 3), ("CLOSED", None, 3)],
)
def test_build_needs_a_pr_that_is_open_or_was_merged_meanwhile(tmp_path, db, project, state, merged, turns):
    pr = json.dumps([{"state": state, "mergedAt": merged}])
    build_ending(tmp_path, db, *[("PR is open.", "In Review", "")] * 3, dirty=False, pr=pr)
    assert len(runs(tmp_path)) == turns


def test_finished_build_does_not_wait_for_github(tmp_path, db, project):
    linear, said = build_ending(tmp_path, db, ("PR is open.", "In Review", ""), dirty=False, pr="'; exit 1; '")
    assert (linear.state, said) == ("In Review", ["PR is open."])


def pr_stub(tmp_path, runs=(), **fields):
    """A `gh` that lists one open PR, of ABC-1, and the runs of its last commit, newest first."""
    pr = {
        "headRefName": "agent/ABC-1", "headRefOid": "abc", "isCrossRepository": False, "labels": [],
        "mergeable": "MERGEABLE", "updatedAt": "2020-01-01T00:00:00Z", "state": "OPEN", "mergedAt": None,
    } | fields  # fmt: skip
    runs = [{"databaseId": n, "workflowName": name, "status": "completed" if end else "in_progress", "conclusion": end} for n, (name, end) in enumerate(runs)]
    write_executable(tmp_path / "stubs/gh", f"""#!/bin/sh\ncase "$*" in "run list --commit "*) echo '{json.dumps(runs)}' ;; *) echo '{json.dumps([pr])}' ;; esac\n""")


def built(tmp_path, db, state="In Review"):
    linear = FakeLinear()
    linear.tickets["ABC-1"]["state"] = state
    db.execute("insert into builders values ('ABC-1', 'opus', 'c1', null)")
    queue(db, "s1", "ABC-1", "build")
    db.execute("update jobs set status = 'done'")
    return linear, service(tmp_path, linear)


@pytest.mark.parametrize(
    "checks, fields, broken",
    [
        ([], {"mergeable": "CONFLICTING"}, "it conflicts with the default branch"),
        ([("Tests", "failure"), ("Lint", "success"), ("Tests", "success")], {}, "Tests failed (run 0)"),
        ([("Tests", "skipped"), ("Tests", "cancelled"), ("Tests", "timed_out")], {}, "Tests failed (run 2)"),
        ([("Tests", "failure")], {"mergeable": "CONFLICTING"}, "it conflicts with the default branch, Tests failed (run 0)"),
        ([("Tests", "skipped"), ("Tests", "cancelled")], {}, "Tests was cancelled (run 1)"),
        ([("Tests", "success"), ("Tests", "cancelled")], {}, None),
        ([("Tests", "success"), ("Tests", "failure")], {}, None),
        ([("Lint", ""), ("Tests", "failure")], {}, None),
        ([("Tests", "failure")], {"labels": [{"name": "no-auto-review"}]}, None),
        ([("Tests", "failure")], {"isCrossRepository": True}, None),
        ([("Tests", "failure")], {"updatedAt": "2999-01-01T00:00:00Z"}, None),
        ([("Tests", "failure")], {"headRefName": "agent/ABC-2"}, None),
    ],
)
def test_pr_that_cannot_be_merged_goes_back_to_its_builder(tmp_path, db, project, checks, fields, broken):
    linear, agent = built(tmp_path, db)
    pr_stub(tmp_path, checks, **fields)
    agent.mend()
    agent.mend()  # its turn is waiting already
    assert [json.loads(row["payload"])["instructions"] for row in db.execute("select payload from jobs")][1:] == ([broken] if broken else [])
    if broken:
        answer(tmp_path, ("Fixed.", "In Review", ""))
        work_next(agent, db)
        assert linear.said == [("thought", f"The PR cannot be merged yet: {broken}. Fixing that."), ("response", "Fixed.")]
        assert f"The PR cannot be merged: {broken}. Pull its branch first" in option(runs(tmp_path)[0], "-p")
        assert linear.state == "In Review"


def ask(db, moved=True):
    db.execute("insert into sessions values ('q1', 'ABC-1', null, null, 0, 0)")
    db.execute("insert into asked values ('ABC-1', 'q1', 'Only A, then build it?', ?, '2020')", (moved,))


@pytest.mark.parametrize(
    "children, now, then, offered, state, open_still",
    [
        ((), "Needs Human", "build", ["build", "Backlog", "Needs Human", "Done"], "Ready", False),
        ((), "Needs Human", "Needs Human", ["build", "Backlog", "Needs Human", "Done"], "Needs Human", True),
        (("ABC-2",), "Backlog", "none", ["none", "build", "Backlog", "Needs Human", "Done", "one PR"], "Backlog", False),
        ((), "In Review", "none", ["none", "build", "Backlog", "Needs Human", "Done"], "In Review", False),  # moved since it was asked
    ],
)
def test_answer_to_a_question_about_the_epic_reaches_the_planner_with_it(tmp_path, db, project, children, now, then, offered, state, open_still):
    linear = FakeLinear()
    linear.add("ABC-2")
    linear.add("ABC-1", state=now, children=children)
    ask(db, moved=not children)
    receiver.receive(db, event("q1", action="prompted", body="yes"), OWNER)
    answer(tmp_path, ("Written down.", then, ""))
    work_next(service(tmp_path, linear), db)
    asked = runs(tmp_path)[0]
    assert "Only A, then build it?\n\nThe owner wrote: yes" in option(asked, "-p")
    assert json.loads(option(asked, "--json-schema"))["properties"]["next"]["enum"] == offered
    assert linear.state == state and linear.tickets["ABC-2"]["state"] == "Backlog"
    left = db.execute("select asked_at from asked").fetchall()
    assert bool(left) == open_still and all(row["asked_at"] > "2020" for row in left)


def test_question_the_owner_went_past_is_not_brought_up(tmp_path, db, project):
    linear = FakeLinear()
    linear.tickets["ABC-1"]["state"] = "In Review"
    ask(db)
    receiver.receive(db, event(action="prompted", body="how far?"), OWNER)
    answer(tmp_path, ("Done.", "none", ""))
    work_next(service(tmp_path, linear), db)
    assert "Only A" not in option(runs(tmp_path)[0], "-p")


def add_migration(repo, name):
    (repo / "migrations").mkdir(exist_ok=True)
    (repo / "migrations" / name).touch()
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", name], cwd=repo, check=True)


@pytest.mark.parametrize(
    "merged_since, broken",
    [(["0002_other.py"], True), (["0003_other.py"], False), (["0002_other.py", "0002_third.py"], False)],  # the last breaks main by itself
)
def test_pr_that_clashes_with_a_later_merge_goes_back_to_its_builder(tmp_path, db, project, merged_since, broken):
    _, agent = built(tmp_path, db)
    origin = tmp_path / "origin"
    subprocess.run(["git", "checkout", "-qb", "agent/ABC-1"], cwd=origin, check=True)
    add_migration(origin, "0002_mine.py")
    head = runner.git("rev-parse", "HEAD", cwd=origin)
    subprocess.run(["git", "checkout", "-q", "main"], cwd=origin, check=True)
    check = """commands:\n  merge_check: 'd=$(ls migrations | cut -c1-4 | uniq -d); echo "twice: $d"; test -z "$d"'\n"""
    (project / ".korg.yml").write_text(check)
    # Neither a check that runs nor a recent push holds this up.
    pr_stub(tmp_path, [("Tests", None)], headRefOid=head, updatedAt="2999-01-01T00:00:00Z")
    agent.mend()
    assert receiver.claim(db) is None
    for name in merged_since:
        add_migration(origin, name)
    agent.mend()
    job = receiver.claim(db)
    assert bool(job) == broken
    if broken:
        assert json.loads(job["payload"])["instructions"].endswith("twice: 0002")


def clashing(tmp_path, db):
    """A PR whose merge check fails, and a `gh` that keeps what it is told to set."""
    linear, agent = built(tmp_path, db)
    pr_stub(tmp_path)
    stub = tmp_path / "stubs/gh"
    write_executable(stub, stub.read_text().replace('case "$*" in', f'case "$*" in "api "*) echo "$GH_TOKEN $*" >> {tmp_path}/statuses ;;'))
    agent.base, agent.said = "base1", "twice: 0002"

    agent.latest_default, agent.merge_check = lambda: agent.base, lambda *_: agent.said
    return linear, agent


def test_github_shows_a_clash_until_it_is_gone(tmp_path, db, project):
    (project / ".korg.yml").write_text("commands:\n  merge_check: x\n")
    _, agent = clashing(tmp_path, db)
    for said in ("twice: 0002", "twice: 0002", "", ""):
        agent.said = said
        agent.mend()
        db.execute("update jobs set status = 'done'")
    set_ = (tmp_path / "statuses").read_text().splitlines()
    assert [line.split(" -f description")[0] for line in set_] == [
        f"push api repos/{{owner}}/{{repo}}/statuses/abc -f state={state} -f context=merge-check" for state in ("failure", "success")
    ]


def test_only_turns_on_the_same_clash_use_up_the_day_s(tmp_path, db, project):
    (project / ".korg.yml").write_text("commands:\n  merge_check: x\n")
    linear, agent = clashing(tmp_path, db)
    for n in range(runner.MENDS + 1):  # each merge to the default branch brings a new one
        agent.base = f"base{n}"
        agent.mend()
        assert db.execute("update jobs set status = 'done' where status = 'queued'").rowcount == 1
    for _ in range(runner.MENDS - 1):
        agent.mend()
        assert db.execute("update jobs set status = 'done' where status = 'queued'").rowcount == 1
    assert linear.state == "In Review"
    agent.mend()
    assert linear.state == "Needs Human"
    linear.tickets["ABC-1"]["state"] = "In Review"
    queue(db, "s1", "ABC-1", "build")  # the owner had it try again
    db.execute("update jobs set status = 'done'")
    agent.mend()
    assert linear.state == "In Review" and jobs(db)[-1] == ("build", "queued")


def test_a_merge_check_that_cannot_run_holds_up_no_other_repair(tmp_path, db, project, monkeypatch):
    (project / ".korg.yml").write_text("commands:\n  merge_check: x\n")
    _, agent = built(tmp_path, db)
    pr_stub(tmp_path, [("Tests", "failure")])
    tried = []

    def slow(*_):
        tried.append(1)
        raise RuntimeError("took more than 20 seconds")

    monkeypatch.setattr(agent, "clash", slow)
    agent.mend()
    agent.mend()
    assert len(tried) == 1 and json.loads(receiver.claim(db)["payload"])["instructions"] == "Tests failed (run 0)"


def test_a_clash_is_fixed_first_and_beside_two_builds(db):
    for n in range(1, 6):
        queue(db, f"s{n}", f"ABC-{n}", "build")
    assert [claimed(db) for _ in range(3)] == [("s1", "build"), ("s2", "build"), None]
    db.execute("""update jobs set payload = '{"base": "b"}' where session_id in ('s4', 's5')""")
    assert [claimed(db) for _ in range(2)] == [("s4", "build"), None]
    db.execute("update jobs set status = 'done' where session_id = 's1'")
    assert [claimed(db) for _ in range(2)] == [("s5", "build"), None]


OK, BAD = "success", "failure"


@pytest.mark.parametrize(
    "main_runs, told",  # newest first
    [
        ([("Tests", BAD, "abc"), ("Tests", OK, "old")], "Tests (run 1)"),
        ([("Tests", BAD, "later"), ("Tests", "cancelled", "later"), ("Tests", BAD, "abc"), ("Tests", OK, "old")], "Tests (run 3)"),
        ([("Tests", BAD, "abc"), ("Lint", BAD, "abc"), ("Lint", OK, "old"), ("Tests", OK, "old")], "Tests (run 1), Lint (run 2)"),
        ([("Tests", OK, "later"), ("Tests", BAD, "abc"), ("Tests", OK, "old")], None),
        ([("Tests", BAD, "abc"), ("Tests", BAD, "old"), ("Tests", OK, "older")], None),
        ([("Tests", BAD, "abc")], None),  # what broke it is out of sight
        ([("Tests", BAD, "abc"), ("Tests", "", "old"), ("Tests", OK, "older")], None),
        ([("Tests", BAD, "abc"), ("Lint", "", "abc"), ("Tests", OK, "old")], None),
        ([("Tests", BAD, "abc"), ("Deploy", None, "abc"), ("Tests", OK, "old")], "Tests (run 1)"),
    ],
)
def test_ticket_whose_merge_broke_the_default_branch_goes_to_the_owner_once(tmp_path, db, project, main_runs, told):
    linear, agent = built(tmp_path, db, "Done")
    status = {"": "in_progress", None: "waiting"}
    main_runs = [
        {"databaseId": n, "workflowName": name, "status": status.get(end, "completed"), "conclusion": end or "", "headSha": sha}
        for n, (name, end, sha) in enumerate(main_runs, 1)
    ]
    prs = [{"headRefName": branch, "isCrossRepository": False, "mergeCommit": {"oid": sha}} for branch, sha in (("agent/ABC-1", "abc"), ("mine", "old"))]
    write_executable(tmp_path / "stubs/gh", f"""#!/bin/sh\ncase "$*" in "run list --branch main --event push "*) echo '{json.dumps(main_runs)}' ;; *) echo '{json.dumps(prs)}' ;; esac\n""")
    agent.watch_default_branch()
    agent.watch_default_branch()
    body = f"Since this was merged, these fail on the default branch: {told}."
    assert linear.said == ([("elicitation", f"{body} Shall I fix that in a new PR?")] if told else [])
    assert linear.moves == ([("ABC-1", "Needs Human", OWNER)] if told else [])
    if told:
        answer(tmp_path, ("On it.", "build", ""))
        receiver.receive(db, event(action="prompted", body="yes"), OWNER)
        work_next(agent, db)
        assert body in option(runs(tmp_path)[0], "-p")


def test_check_that_hangs_is_ended_with_what_it_started(tmp_path, db, project, monkeypatch):
    agent, run = service(tmp_path, FakeLinear()), subprocess.run
    shorter = lambda command, **options: run(["timeout", "1", *command[2:]] if command[0] == "timeout" else command, **options)  # noqa: E731
    monkeypatch.setattr(runner.subprocess, "run", shorter)
    started = time.time()
    with pytest.raises(RuntimeError, match="took more than"):
        agent.failure("sleep 30 & sleep 30", "origin/HEAD")
    assert time.time() - started < 15  # a child left running would hold the output open


def test_health_check_reports_a_stuck_queue(tmp_path, db, project, monkeypatch):
    agent = service(tmp_path, FakeLinear())
    server = receiver.make_server(("127.0.0.1", 0), tmp_path / "agent.db", "secret", OWNER, None, agent.healthy, None, agent.wake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/"
    assert urllib.request.urlopen(url).status == 200
    agent.passed -= runner.HEALTHY_S
    with pytest.raises(urllib.error.HTTPError, match="503"):
        urllib.request.urlopen(url)
    monkeypatch.setattr(agent, "is_due", lambda _: False)  # a look waits for its commands with time.sleep
    monkeypatch.setattr(runner.time, "sleep", lambda _: sys.exit())  # ends the loop after one pass
    with pytest.raises(SystemExit):
        agent.loop()
    assert urllib.request.urlopen(url).status == 200
    server.shutdown()


@pytest.fixture
def clock(monkeypatch):
    """Time that moves only when a test moves it."""
    now = [1_000_000.0]
    monkeypatch.setattr(runner.time, "time", lambda: now[0])
    return now


def looks(agent, clock, seconds):
    clock[0] += seconds
    return [what for what in runner.LOOKS if agent.is_due(what)]


def test_looks_often_until_webhooks_come_and_at_once_when_one_does(tmp_path, project, clock):
    agent = service(tmp_path, FakeLinear())
    assert looks(agent, clock, 0) == ["tickets", "epic", "pulls"]
    agent.wake("linear", False)  # not the kind that shows changes to tickets arrive
    assert looks(agent, clock, 6) == ["tickets"]
    assert looks(agent, clock, 61) == ["tickets"]
    agent.wake("linear", True)
    assert looks(agent, clock, 6) == ["tickets"]
    assert looks(agent, clock, 200) == []
    assert looks(agent, clock, 31) == ["epic", "pulls"]
    assert looks(agent, clock, 1500) == ["pulls"]
    assert "tickets" in looks(agent, clock, 101)  # for a webhook that got lost


def test_a_burst_of_webhooks_brings_one_look(tmp_path, project, clock):
    agent = service(tmp_path, FakeLinear())
    looks(agent, clock, 0)
    clock[0] += 1000
    seen = []
    for _ in range(100):
        agent.wake("linear", True)
        agent.wake("github", True)
        seen += looks(agent, clock, 2)
    assert (seen.count("epic"), seen.count("pulls")) == (1, 4)


def test_pulls_are_looked_at_until_they_are_past_their_quiet_period(tmp_path, project, clock):
    agent = service(tmp_path, FakeLinear())
    looks(agent, clock, 0)
    agent.wake("github", True)
    assert "pulls" in looks(agent, clock, 61)
    seen = [clock[0] for _ in range(10) if "pulls" in looks(agent, clock, 301)]
    assert clock[0] - 3010 + runner.QUIET_S < seen[-1] < clock[0]


def test_a_look_that_fails_is_soon_made_again(tmp_path, db, project, clock, monkeypatch):
    agent = service(tmp_path, FakeLinear())
    agent.wake("linear", True)

    def fail():
        raise OSError("Linear is down")

    monkeypatch.setattr(agent, "pick", fail)
    monkeypatch.setattr(runner.time, "sleep", lambda _: sys.exit())
    with pytest.raises(SystemExit):
        agent.loop()
    assert "tickets" in looks(agent, clock, 61)


def test_webhooks_wake_it_only_when_they_are_signed(tmp_path):
    woken = []
    server = receiver.make_server(("127.0.0.1", 0), tmp_path / "agent.db", "secret", OWNER, None, None, "hub", lambda *woke: woken.append(woke))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def post(header, secret, body, prefix=""):
        signature = prefix + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/", body, {header: signature})
        try:
            return urllib.request.urlopen(request).status
        except urllib.error.HTTPError as e:
            return e.code

    issue = b'{"type": "Issue", "action": "update"}'
    assert post("Linear-Signature", "secret", issue) == 200 and woken == [("linear", True)]
    assert post("X-Hub-Signature-256", "hub", b"{}", "sha256=") == 200 and woken == [("linear", True), ("github", False)]
    assert post("Linear-Signature", "hub", issue) == 401
    assert post("X-Hub-Signature-256", "secret", b"{}", "sha256=") == 401
    assert woken == [("linear", True), ("github", False)]
    server.shutdown()


def test_a_github_webhook_is_refused_without_a_secret(tmp_path):
    server = receiver.make_server(("127.0.0.1", 0), tmp_path / "agent.db", "secret", OWNER, None, None, None, None)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    signature = "sha256=" + hmac.new(b"", b"{}", hashlib.sha256).hexdigest()
    with pytest.raises(urllib.error.HTTPError, match="401"):
        urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{server.server_port}/", b"{}", {"X-Hub-Signature-256": signature}))
    server.shutdown()


def test_a_pass_over_the_epic_runs_beside_the_queue_and_again_soon_when_it_fails(tmp_path, project, clock, monkeypatch):
    agent = service(tmp_path, FakeLinear())
    agent.look_after_epic()
    assert agent.epic is None  # no epic is configured
    (project / ".korg.yml").write_text((project / ".korg.yml").read_text() + "epic:\n  parent: ABC-1\n")
    ran = []

    def run(command, env, **options):
        ran.append((command, env))
        raise subprocess.CalledProcessError(1, "epic.py")

    looks(agent, clock, 0)
    agent.wake("linear", True)
    looks(agent, clock, 31)
    agent.epic_env = {"PUSH": "url"}
    monkeypatch.setattr(agent, "scoped", lambda *_: ["scope"])
    monkeypatch.setattr(runner, "config", lambda key: "ABC-1")
    monkeypatch.setattr(runner.subprocess, "run", run)
    agent.look_after_epic()
    agent.epic.join()
    command, env = ran[0]
    assert command[0] == "scope" and command[-1].name == "epic.py"
    assert env["PUSH"] == "url" and env["STATE_DIRECTORY"] == str(tmp_path) and "GH_TOKEN" not in env
    assert "epic" in looks(agent, clock, 601)


def test_pr_that_stays_broken_goes_to_the_owner_until_they_answer(tmp_path, db, project):
    linear, agent = built(tmp_path, db)
    pr_stub(tmp_path, [("Tests", "failure")])
    answer(tmp_path, *[("Fixed.", "In Review", "")] * 4)
    for _ in range(3):
        agent.mend()
        work_next(agent, db)
    agent.mend()
    assert receiver.claim(db) is None
    assert linear.moves[-1] == ("ABC-1", "Needs Human", OWNER)
    assert linear.said[-1][0] == "elicitation" and "Tests failed (run 0)" in linear.said[-1][1]
    agent.queue("s1", "build", since="Needs Human", instructions="Try again.")
    work_next(agent, db)
    agent.mend()
    assert claimed(db) == ("s1", "build")


def test_tries_of_an_earlier_day_do_not_count(tmp_path, db, project):
    _, agent = built(tmp_path, db)
    pr_stub(tmp_path, [("Tests", "failure")])
    for _ in range(3):
        agent.queue("s1", "build", since="In Review", mend=True, instructions="Tests failed")
    db.execute("update jobs set status = 'done', created_at = 1")
    agent.mend()
    assert claimed(db) == ("s1", "build")


def test_broken_pr_is_left_alone_when_the_owner_has_its_ticket(tmp_path, db, project):
    linear, agent = built(tmp_path, db, "Ready to Merge")
    pr_stub(tmp_path, [("Tests", "failure")])
    agent.mend()
    assert receiver.claim(db) is None
    linear.tickets["ABC-1"]["state"] = "In Review"
    agent.mend()
    linear.tickets["ABC-1"]["state"] = "In Progress"  # the owner took it while the turn waited
    work_next(agent, db)
    assert linear.moves == [] and not (tmp_path / "stubs/runs").exists()


def test_stopped_parent_leaves_its_childrens_prs_alone_whatever_is_said_after(tmp_path, db, project):
    linear, agent = built(tmp_path, db)
    linear.add("ABC-9", "In Progress", children=["ABC-1"])
    pr_stub(tmp_path, [("Tests", "failure")])
    queue(db, "s9", "ABC-9", "stop")
    work_next(agent, db)
    answer(tmp_path, ("Tests.", "none", ""))
    receiver.receive(db, event(action="prompted", body="what was left?"), OWNER)
    work_next(agent, db)
    agent.mend()
    assert receiver.claim(db) is None


def test_one_pr_that_cannot_be_read_does_not_hold_up_the_rest(tmp_path, db, project, monkeypatch):
    _, agent = built(tmp_path, db)
    db.execute("insert into builders values ('ABC-2', 'opus', 'c2', null)")
    prs = [{"headRefName": f"agent/ABC-{n}", "isCrossRepository": False, "labels": [], "updatedAt": "2020", "headRefOid": "abc"} for n in (2, 1)]
    monkeypatch.setattr(runner, "output", lambda *_, **__: json.dumps(prs))
    monkeypatch.setattr(agent, "merge_check", lambda *_: "")
    monkeypatch.setattr(agent, "broken", lambda pr: "Tests failed")
    agent.mend()  # ABC-2 has no job and no ticket
    assert claimed(db) == ("s1", "build")


def test_fable_ticket_is_not_built(tmp_path, db, project):
    linear = FakeLinear(["model:fable"])
    queue(db, "s1", "ABC-1", "build")
    work_next(service(tmp_path, linear), db)
    assert linear.said[-1][0] == "error" and "model:fable" in linear.said[-1][1]
    assert linear.state == "Needs Human"
    assert not (tmp_path / "stubs/runs").exists()


def test_question_moves_nothing(tmp_path, db, project):
    linear = FakeLinear()
    answer(tmp_path, ("Yes.", "none", ""))
    receiver.receive(db, event(), OWNER)
    work_next(service(tmp_path, linear), db)
    assert linear.said == [("response", "Yes.")]
    assert linear.moves == []


def test_failed_build_goes_to_the_owner_and_the_planner(tmp_path, db, project):
    linear = FakeLinear()
    agent = service(tmp_path, linear)
    queue(db, "s1", "ABC-1", "build")
    (tmp_path / "stubs/answers").write_text("")
    work_next(agent, db)
    assert linear.moves == [("ABC-1", "In Progress", None), ("ABC-1", "Needs Human", OWNER)]
    answer(tmp_path, ("It failed.", "none", ""))
    receiver.receive(db, event(action="prompted", body="what happened?"), OWNER)
    work_next(agent, db)
    assert "ended without an answer" in option(runs(tmp_path)[-1], "-p")


def test_ready_tickets_start_by_priority(tmp_path, db, project):
    linear = FakeLinear()
    for n, priority in {2: 4, 3: 0, 4: 1}.items():
        linear.add(f"ABC-{n}", "Ready", priority=priority)
    service(tmp_path, linear).pick()
    assert [claimed(db) for _ in range(3)] == [("thread-ABC-4", "build"), ("thread-ABC-2", "build"), None]


def test_message_after_a_restart_does_not_drop_the_build(tmp_path, db, project):
    linear = FakeLinear()
    before = service(tmp_path, linear)
    queue(db, "s1", "ABC-1", "build")
    claimed(db)
    receiver.receive(db, event(action="prompted", body="how far?"), OWNER)
    claimed(db)

    agent = service(tmp_path, linear)
    agent.recover()
    assert (tmp_path / "stubs/systemctl_argv").read_text() == f"--user stop {before.unit}-*.scope\n"
    answer(tmp_path, ("Halfway.", "none", ""), ("PR is open.", "In Review", ""))
    assert work_next(agent, db) == "reply"
    assert json.loads(option(runs(tmp_path)[-1], "--json-schema"))["properties"]["next"] == {"enum": ["none", "build"]}
    assert work_next(agent, db) == "build"
    assert linear.state == "In Review"


def test_failed_setup_is_left_to_the_builder(tmp_path, db, project):
    config = project / ".korg.yml"
    config.write_text(config.read_text().replace("'echo", "'echo bad lockfile >&2; exit 1; echo"))
    linear = FakeLinear()
    answer(tmp_path, ("PR is open.", "In Review", ""))
    queue(db, "s1", "ABC-1", "build")
    work_next(service(tmp_path, linear), db)
    assert option(runs(tmp_path)[0], "-p").endswith("bad lockfile\n")
    assert linear.state == "In Review"


def test_another_teams_ticket_is_refused(tmp_path, db, project):
    linear = FakeLinear()
    linear.add("XYZ-1")
    receiver.receive(db, event(ticket="XYZ-1"), OWNER)
    work_next(service(tmp_path, linear), db)
    assert linear.said[-1][0] == "error" and "another team" in linear.said[-1][1]
    assert not (project / ".claude/worktrees").exists()


def test_someone_elses_worktree_is_left_alone(tmp_path, db, project):
    path = project / ".claude/worktrees/agent-ABC-1"
    subprocess.run(["git", "worktree", "add", "-q", "-b", "agent/ABC-1", path], cwd=project, check=True)
    linear = FakeLinear()
    receiver.receive(db, event(), OWNER)
    work_next(service(tmp_path, linear), db)
    assert linear.said[-1][0] == "error" and "someone may be working" in linear.said[-1][1]
    assert not (tmp_path / "stubs/runs").exists()


def test_message_during_a_build_is_answered_and_stop_ends_the_build(tmp_path, db, project):
    linear = FakeLinear()
    agent = service(tmp_path, linear)
    (tmp_path / "stubs/hang").touch()
    queue(db, "s1", "ABC-1", "build")
    build = threading.Thread(target=agent.work, args=(receiver.claim(db),), daemon=True)
    build.start()
    deadline = time.time() + 20
    while not (tmp_path / "stubs/runs").exists() and time.time() < deadline:
        time.sleep(0.05)
    assert linear.state == "In Progress"

    answer(tmp_path, ("Halfway.", "none", ""))
    receiver.receive(db, event(action="prompted", body="how far?"), OWNER)
    work_next(agent, db)
    assert linear.said[-1] == ("response", "Halfway.")
    assert json.loads(option(runs(tmp_path)[-1], "--json-schema"))["properties"]["next"] == {"enum": ["none", "build"]}
    assert build.is_alive()

    receiver.receive(db, event(action="prompted", signal="stop", key="a2"), OWNER)
    work_next(agent, db)
    build.join(10)
    assert not build.is_alive()
    assert linear.state == "Backlog"
    assert linear.said[-1] == ("response", "Stopped.")

    answer(tmp_path, ("You stopped it.", "none", ""))
    receiver.receive(db, event(action="prompted", body="what happened?", key="a3"), OWNER)
    work_next(agent, db)
    assert "The owner stopped this build." in option(runs(tmp_path)[-1], "-p")


def commit(path, message):
    subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", message], cwd=path, check=True)


def test_idle_worktree_goes_unless_it_holds_work(tmp_path, db, project):
    agent = service(tmp_path, FakeLinear())
    for n in range(1, 7):
        receiver.receive(db, event(sid=f"s{n}", ticket=f"ABC-{n}"), OWNER)
        agent.add_worktree(f"ABC-{n}")
        agent.marker(f"ABC-{n}").touch()
    (agent.worktree("ABC-1") / "new.txt").write_text("not committed")
    commit(agent.worktree("ABC-2"), "not pushed")
    commit(agent.worktree("ABC-3"), "not pushed, on a branch the session left")
    subprocess.run(["git", "checkout", "-q", "--detach", "origin/main"], cwd=agent.worktree("ABC-3"), check=True)
    subprocess.run(["git", "worktree", "lock", agent.worktree("ABC-4")], cwd=project, check=True)  # its removal fails
    shutil.rmtree(agent.worktree("ABC-5"))
    db.execute("update jobs set status = 'done'")
    db.execute("update sessions set touched_at = 0")
    agent.remove_idle_worktrees()
    left = sorted(p.name for p in (project / ".claude/worktrees").glob("agent-*"))
    assert left == ["agent-ABC-1", "agent-ABC-2", "agent-ABC-3", "agent-ABC-4"]


def test_worktree_deleted_by_hand_is_made_again(tmp_path, project):
    agent = service(tmp_path, FakeLinear())
    agent.add_worktree("ABC-1")
    commit(agent.worktree("ABC-1"), "kept on the branch")
    shutil.rmtree(agent.worktree("ABC-1"))
    agent.add_worktree("ABC-1")
    assert runner.git("log", "-1", "--format=%s", cwd=agent.worktree("ABC-1")) == "kept on the branch"


def test_new_worktree_ignores_a_branch_deleted_on_the_remote(tmp_path, project):
    origin = tmp_path / "origin"
    subprocess.run(["git", "checkout", "-q", "-b", "agent/ABC-1"], cwd=origin, check=True)
    commit(origin, "merged long ago")
    runner.git("fetch", "origin")
    subprocess.run(["git", "checkout", "-q", "main"], cwd=origin, check=True)
    subprocess.run(["git", "branch", "-q", "-D", "agent/ABC-1"], cwd=origin, check=True)
    agent = service(tmp_path, FakeLinear())
    agent.add_worktree("ABC-1")
    assert runner.git("log", "-1", "--format=%s", cwd=agent.worktree("ABC-1")) == "first"
