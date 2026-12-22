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
# Records its arguments, GitHub token and memory limit, then answers with the next line of `answers`. Like Claude Code, it
# leaves a transcript under the session's id. `hang` makes a builder run until it is killed.
CLAUDE_STUB = """#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
d, argv = Path(os.environ["STUB_DIR"]), sys.argv[1:]
with (d / "runs").open("a") as f:
    f.write(json.dumps({"argv": argv, "token": os.environ["GH_TOKEN"], "memory": os.environ["MEMORY"]}) + "\\n")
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
command = sys.argv[sys.argv.index("claude"):]
os.execvpe("claude", command, os.environ | {"MEMORY": memory})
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


def queue(db, sid, ticket, kind):
    db.execute("insert or ignore into sessions values (?, ?, null, null, 0, 0)", (sid, ticket))
    db.execute("insert into jobs (session_id, kind, payload, created_at) values (?, ?, '{}', 0)", (sid, kind))


def claimed(db, open_prs=()):
    job = receiver.claim(db, open_prs)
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


def test_open_pr_cap_holds_back_only_a_new_build(db):
    queue(db, "s1", "ABC-1", "build")
    queue(db, "s2", "ABC-2", "build")
    assert claimed(db, None) is None
    assert claimed(db, {"ABC-2", "ABC-8", "ABC-9"}) == ("s2", "build")
    assert claimed(db, {"ABC-2", "ABC-8", "ABC-9"}) is None
    assert claimed(db, {"ABC-2", "ABC-8"}) == ("s1", "build")


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A cloned project, with a stub `claude` on PATH and an empty home."""
    origin, root, stubs = tmp_path / "origin", tmp_path / "root", tmp_path / "stubs"
    stubs.mkdir()
    (tmp_path / "home").mkdir()
    write_executable(stubs / "claude", CLAUDE_STUB)
    write_executable(stubs / "systemd-run", SYSTEMD_RUN_STUB)
    write_executable(stubs / "systemctl", '#!/bin/sh\necho "$@" >> "$STUB_DIR/systemctl_argv"\n')
    for name, value in {"STUB_DIR": stubs, "GH_TOKEN": "read", "HOME": tmp_path / "home", "PATH": f"{stubs}:{runner.os.environ['PATH']}"}.items():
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
    return runner.Runner(tmp_path / "agent.db", linear, OWNER, "push")


def work_next(service, db):
    job = receiver.claim(db, open_prs=())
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
    answer(tmp_path, ("Planned.", "build", "Keep the old name."), ("PR is open.", "In Review", ""))
    receiver.receive(db, event(), OWNER)

    assert work_next(agent, db) == "start"
    assert "agent-ready" not in linear.labels
    assert not (tmp_path / "setup-ran").exists()
    assert work_next(agent, db) == "build"
    assert (tmp_path / "setup-ran").exists()

    assert linear.moves == [("In Progress", None), ("In Review", None)]
    assert [body for kind, body in linear.said if kind == "response"] == ["Planned.", "PR is open."]
    plan, build = runs(tmp_path)
    assert (option(plan, "--model"), plan["token"], plan["memory"]) == ("sonnet", "read", "2G")
    assert (option(build, "--model"), build["token"], build["memory"]) == ("opus", "push", "4G")
    assert "Skill(korg:agent-ticket)" in option(plan, "--disallowedTools")
    assert "Skill" not in option(build, "--disallowedTools")
    assert option(plan, "--session-id") != option(build, "--session-id")
    assert option(build, "-p").endswith("Keep the old name.")
    for run in (plan, build):
        prompt = option(run, "--append-system-prompt")
        assert "docs/hazards.md" in prompt and "You are Robin." in prompt
        assert option(run, "--plugin-dir") == str(BIN.parent)
        assert option(run, "--mcp-config") == str(project / ".mcp.json")


def test_builder_session_lasts_until_its_model_changes(tmp_path, db, project):
    linear = FakeLinear(["model:haiku"])
    agent = service(tmp_path, linear)
    answer(tmp_path, *[("Built.", "In Review", "")] * 3)
    for labels in ({"model:haiku"}, set(), {"model:opus"}):
        linear.labels = labels
        queue(db, "s1", "ABC-1", "build")
        work_next(agent, db)
    first, again, new = runs(tmp_path)
    assert option(again, "--resume") == option(first, "--session-id")
    assert [option(run, "--model") for run in (first, again, new)] == ["haiku", "haiku", "opus"]
    assert option(new, "--session-id") != option(first, "--session-id")


def test_fable_ticket_is_not_built(tmp_path, db, project):
    linear = FakeLinear(["model:fable"])
    queue(db, "s1", "ABC-1", "build")
    work_next(service(tmp_path, linear), db)
    assert linear.said[-1][0] == "error" and "model:fable" in linear.said[-1][1]
    assert linear.moves == []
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
    assert linear.moves == [("In Progress", None), ("Needs Human", OWNER)]
    answer(tmp_path, ("It failed.", "none", ""))
    receiver.receive(db, event(action="prompted", body="what happened?"), OWNER)
    work_next(agent, db)
    assert "ended without an answer" in option(runs(tmp_path)[-1], "-p")


def test_running_builds_count_as_open_prs(tmp_path, db, project):
    heads = [{"headRefName": f"agent/ABC-{n}"} for n in (1, 2)] + [{"headRefName": "agent/not-ours"}]
    write_executable(tmp_path / "stubs/gh", f"#!/bin/sh\necho '{json.dumps(heads)}'\n")
    db.execute("insert into builders values ('ABC-2', 'opus', 'b', null)")
    queue(db, "s1", "ABC-1", "build")
    db.execute("update jobs set status = 'done'")
    db.execute("insert into runs values (1, 'ABC-1', 'build', 'opus', 'a', 0, 0, 'In Review', 0)")
    for n in (2, 3, 4):
        queue(db, f"s{n}", f"ABC-{n}", "build")
    claimed(db)
    claimed(db)
    assert service(tmp_path, FakeLinear()).open_prs() == {"ABC-1", "ABC-2", "ABC-3"}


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
    config.write_text(config.read_text().replace("'touch", "'echo bad lockfile >&2; exit 1; touch"))
    linear = FakeLinear()
    answer(tmp_path, ("PR is open.", "In Review", ""))
    queue(db, "s1", "ABC-1", "build")
    work_next(service(tmp_path, linear), db)
    assert option(runs(tmp_path)[0], "-p").endswith("bad lockfile\n")
    assert linear.state == "In Review"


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
    assert not (tmp_path / "stubs/runs").exists()


def test_message_during_a_build_is_answered_and_stop_ends_the_build(tmp_path, db, project):
    linear = FakeLinear()
    agent = service(tmp_path, linear)
    (tmp_path / "stubs/hang").touch()
    queue(db, "s1", "ABC-1", "build")
    build = threading.Thread(target=agent.work, args=(receiver.claim(db, open_prs=()),), daemon=True)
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
