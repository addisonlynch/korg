"""The Linear agent service: what it queues, what it starts, and one ticket worked end to end by a stub `claude`."""

import json
import shutil
import subprocess
import sys
import threading
import time
from contextlib import closing

import pytest

from helpers import BIN, write_executable

sys.path.insert(0, str(BIN.parent / "linear-agent"))
import receiver  # noqa: E402
import runner  # noqa: E402

OWNER, APP = "owner-id", "app-id"
# Records its arguments, then answers with the next line of `answers`; `hang` makes it run until it is killed.
CLAUDE_STUB = """#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
d = Path(os.environ["STUB_DIR"])
with (d / "claude_argv").open("a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
if (d / "hang").exists():
    time.sleep(60)
answers = (d / "answers").read_text().splitlines()
(d / "answers").write_text("\\n".join(answers[1:]))
print(json.dumps({"structured_output": json.loads(answers[0]), "total_cost_usd": 0.1}))
"""


def event(sid="s1", ticket="ABC-1", action="created", sender=OWNER, body=None, signal=None, key="a1"):
    session = {"id": sid, "appUserId": APP, "creatorId": sender, "issue": {"identifier": ticket} if ticket else None}
    out = {"action": action, "agentSession": session}
    if action == "prompted":
        out["agentActivity"] = {"id": key, "userId": sender, "signal": signal, "content": {"body": body or ""}}
    return out


class FakeLinear:
    token = "token"

    def __init__(self, labels=()):
        self.state, self.labels, self.said, self.moves = "Backlog", set(labels), [], []

    def issue(self, ticket):
        labels = [{"id": name, "name": name} for name in self.labels]
        return {"state": {"name": self.state}, "delegate": {"id": APP}, "labels": {"nodes": labels}}

    def move(self, ticket, state, assignee=None):
        self.state = state
        self.moves.append((state, assignee))

    def remove_label(self, issue, name):
        self.labels.discard(name)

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


def test_claim_caps(db):
    for n in range(1, 5):
        receiver.receive(db, event(sid=f"s{n}", ticket=f"ABC-{n}"), OWNER)
    receiver.receive(db, event(sid="s1b", ticket="ABC-1"), OWNER)
    db.execute("update jobs set kind = 'build' where session_id = 's2'")
    # A build waits behind messages, and at the open-PR cap it is passed over.
    assert receiver.claim(db, open_prs=receiver.MAX_OPEN_PRS)["session_id"] == "s1"
    # s1b shares ABC-1's worktree, so it waits for s1.
    assert receiver.claim(db, open_prs=0)["session_id"] == "s3"
    assert receiver.claim(db, open_prs=0) is None
    receiver.receive(db, event(sid="s1", action="prompted", signal="stop"), OWNER)
    assert receiver.claim(db, open_prs=0)["kind"] == "stop"


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A cloned project, with a stub `claude` on PATH and an empty home."""
    origin, root, stubs = tmp_path / "origin", tmp_path / "root", tmp_path / "stubs"
    stubs.mkdir()
    (tmp_path / "home").mkdir()
    write_executable(stubs / "claude", CLAUDE_STUB)
    for name, value in {"STUB_DIR": stubs, "HOME": tmp_path / "home", "PATH": f"{stubs}:{runner.os.environ['PATH']}"}.items():
        monkeypatch.setenv(name, str(value))
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "t")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "t@example.com")
    subprocess.run(["git", "init", "-q", "-b", "main", origin], check=True)
    (origin / ".korg.yml").write_text(
        "commands:\n  worktree_setup: 'touch \"{root}/../setup-ran\"'\n"
        "linear:\n  team: ABC\n  agent: Robin\nplanning:\n  hazards: docs/hazards.md\n"
    )
    subprocess.run(["git", "add", "-A"], cwd=origin, check=True)
    subprocess.run(["git", "commit", "-qm", "first"], cwd=origin, check=True)
    subprocess.run(["git", "clone", "-q", origin, root], check=True)
    monkeypatch.setattr(runner, "ROOT", root)
    return root


def service(tmp_path, linear):
    return runner.Runner(tmp_path / "agent.db", linear, OWNER)


def work_next(service, db):
    job = receiver.claim(db, open_prs=0)
    service.work(job)
    return job["kind"]


def argv(tmp_path):
    return [json.loads(line) for line in (tmp_path / "stubs/claude_argv").read_text().splitlines()]


def test_delegated_ticket_is_planned_then_built(tmp_path, db, project):
    linear = FakeLinear(["agent-ready", "model:haiku"])
    agent = service(tmp_path, linear)
    answers = [{"reply": "Planned.", "next": "build"}, {"reply": "PR is open.", "next": "In Review"}]
    (tmp_path / "stubs/answers").write_text("\n".join(map(json.dumps, answers)))
    receiver.receive(db, event(), OWNER)

    assert work_next(agent, db) == "start"
    assert "agent-ready" not in linear.labels
    assert work_next(agent, db) == "build"

    assert linear.moves == [("In Progress", None), ("In Review", None)]
    assert [body for kind, body in linear.said if kind == "response"] == ["Planned.", "PR is open."]
    plan, build = argv(tmp_path)
    assert plan[plan.index("--model") + 1] == "sonnet"
    assert build[build.index("--model") + 1] == "haiku"
    prompt = plan[plan.index("--append-system-prompt") + 1]
    assert "docs/hazards.md" in prompt and "You are Robin." in prompt
    assert plan[plan.index("--plugin-dir") + 1] == str(BIN.parent)
    assert plan[plan.index("--mcp-config") + 1] == str(project / ".mcp.json")
    assert (tmp_path / "setup-ran").exists()


def test_question_moves_nothing(tmp_path, db, project):
    linear = FakeLinear()
    (tmp_path / "stubs/answers").write_text(json.dumps({"reply": "Yes.", "next": "none"}))
    receiver.receive(db, event(), OWNER)
    work_next(service(tmp_path, linear), db)
    assert linear.said == [("response", "Yes.")]
    assert linear.moves == []


def test_another_teams_ticket_is_refused(tmp_path, db, project):
    linear = FakeLinear()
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
    assert not (tmp_path / "stubs/claude_argv").exists()


def test_stop_ends_a_build_and_restores_the_state(tmp_path, db, project):
    linear = FakeLinear()
    agent = service(tmp_path, linear)
    (tmp_path / "stubs/hang").touch()
    receiver.receive(db, event(), OWNER)
    db.execute("update jobs set kind = 'build'")
    build = threading.Thread(target=agent.work, args=(receiver.claim(db, open_prs=0),), daemon=True)
    build.start()
    deadline = time.time() + 20
    while not (tmp_path / "stubs/claude_argv").exists() and time.time() < deadline:
        time.sleep(0.05)
    assert linear.state == "In Progress"

    receiver.receive(db, event(action="prompted", signal="stop"), OWNER)
    work_next(agent, db)
    build.join(10)
    assert not build.is_alive()
    assert linear.state == "Backlog"
    assert linear.said[-1] == ("response", "Stopped.")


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
