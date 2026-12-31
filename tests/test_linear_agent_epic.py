"""The passes over an epic: when one is made, what it may change, and that a question is pushed once."""

import copy
import http.client
import io
import json
import sys
import urllib.error
from contextlib import closing

import pytest

from helpers import BIN, NO_CONFIG_STUB, run, stub_dir

sys.path.insert(0, str(BIN.parent / "linear-agent"))
import epic  # noqa: E402
import receiver  # noqa: E402

CONFIG = {"epic.parent": "ABC-1", "epic.also": "['ABC-3']", "epic.push_url_env": "PUSH", "linear.team": "ABC", "linear.agent": "Robin", "linear.owner": "Ada"}  # fmt: skip
NOTHING = {"edits": [], "ready": [], "note": "", "questions": []}


class FakeLinear:
    """An epic, ABC-1, with one child, and ABC-3 beside it. ABC-9 is only related."""

    token = "token"

    def __init__(self):
        self.tickets, self.moves, self.posts, self.asked, self.given = {}, [], [], [], []
        for n in (1, 2, 3, 9):
            self.add(f"ABC-{n}")
        self.children = ["ABC-2"]

    def add(self, name, state="Backlog", labels=(), children=(), blockers=(), description="Waits.\n\n## Done when\n\nIt works.", comments=()):
        self.tickets[name] = {
            "identifier": name, "title": name, "assignee": None, "url": f"https://linear.example/{name}", "description": description, "state": {"name": state, "type": "x"},
            "labels": {"nodes": [{"name": label} for label in labels]}, "comments": {"nodes": list(comments)},
            "children": {"nodes": [{"identifier": child, "state": {"name": "Backlog", "type": "backlog"}} for child in children]},
            "inverseRelations": {"nodes": [{"type": "blocks", "issue": {"identifier": b, "state": self.tickets[b]["state"] if b in self.tickets else {"name": "Backlog", "type": "backlog"}}} for b in blockers]},
        }  # fmt: skip

    def graphql(self, query, id):
        if query == epic.EPIC:
            children = {"nodes": [{"identifier": child} for child in self.children], "pageInfo": {"hasNextPage": False}}
            return {"viewer": {"id": "me"}, "issue": {"children": children}}
        return {"issue": copy.deepcopy(self.tickets[id])}

    def read_states(self, team):
        pass

    def issue(self, name):
        return self.tickets[name]

    def post_comment(self, issue, body):
        self.posts.append((issue["identifier"], body))
        issue["comments"]["nodes"].append({"id": f"c{len(self.posts)}", "body": body, "updatedAt": "t", "user": {"id": "me"}})
        return f"c{len(self.posts)}"

    def edit_comment(self, comment_id, body):
        for ticket in self.tickets.values():
            for comment in ticket["comments"]["nodes"]:
                if comment["id"] == comment_id:
                    comment["body"] = body
                    return
        raise RuntimeError("no such comment")

    def update(self, issue, description):
        issue["description"] = description

    def open_thread(self, ticket):
        return f"thread-{ticket}"

    def post_activity(self, thread, content):
        assert content["type"] == "elicitation"
        self.asked.append((thread.removeprefix("thread-"), content["body"]))

    def move(self, issue, state, assignee=None):
        if state:
            issue["state"] = {"name": state, "type": "unstarted"}
        if assignee:
            self.given.append((issue["identifier"], state, assignee))
        else:
            self.moves.append(issue["identifier"])


@pytest.fixture
def world(tmp_path, monkeypatch):
    """What a pass did. `answer` is what its session returns, or raises."""

    class World:
        linear, answer, prompts, pushes = FakeLinear(), NOTHING, [], []
        during = staticmethod(lambda: None)  # what happens in Linear while the session runs

    def session(prompt, *_):
        World.prompts.append(prompt)
        World.during()
        if isinstance(World.answer, BaseException):
            raise World.answer
        return World.answer

    monkeypatch.setattr(epic, "config", lambda key: CONFIG.get(key, ""))
    monkeypatch.setattr(epic, "read_secrets", lambda path: {"LINEAR_CLIENT_ID": "", "LINEAR_CLIENT_SECRET": ""})
    monkeypatch.setattr(epic, "Linear", lambda *_: World.linear)
    monkeypatch.setattr(epic, "session", session)
    monkeypatch.setattr(epic.urllib.request, "urlopen", lambda request, timeout: World.pushes.append(request) or io.BytesIO())
    monkeypatch.setenv("LINEAR_AGENT_SECRETS", "unused")
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    monkeypatch.setenv("PUSH", "https://push.example/topic")
    monkeypatch.setenv("LINEAR_AGENT_OWNER_ID", "ada")
    monkeypatch.setenv("LINEAR_AGENT_DB", str(tmp_path / "agent.db"))
    with closing(receiver.connect(tmp_path / "agent.db")) as World.db:
        World.db.executescript(receiver.SCHEMA)
        yield World


def ask(ticket="ABC-2", body="Which?"):
    return NOTHING | {"questions": [{"ticket": ticket, "body": body, "ask": "Which?"}]}


def test_a_pass_is_made_only_when_a_ticket_of_the_epic_changed(world):
    epic.main()
    epic.main()
    assert len(world.prompts) == 1 and "{" not in world.prompts[0]
    world.linear.add("ABC-9", state="Done")  # related only
    world.linear.add("ABC-2", comments=[{"id": "n", "body": f"{epic.NOTE} x", "updatedAt": "t", "user": {"id": "me"}}])
    epic.main()
    assert len(world.prompts) == 1
    world.linear.add("ABC-3", state="Done")
    epic.main()
    world.linear.add("ABC-1", comments=[{"id": "n", "body": "Yes.", "updatedAt": "t", "user": {"id": "ada"}}])
    epic.main()
    world.linear.add("ABC-2", comments=[{"id": "f", "body": "Findings", "updatedAt": "t", "user": {"id": "me"}}])  # a spike's
    epic.main()
    assert len(world.prompts) == 4


def test_a_failed_pass_is_made_again(world):
    world.answer = SystemExit("failed")
    with pytest.raises(SystemExit):
        epic.main()
    world.answer = NOTHING
    epic.main()
    epic.main()
    assert len(world.prompts) == 2


def test_the_day_s_limit_stops_passes_and_is_pushed_once(world, tmp_path):
    state = {"seen": None, "runs": epic.PASSES_A_DAY, "cap_pushed": False}
    epic.save(tmp_path / "epic.json", epic.load(tmp_path / "epic.json") | state)
    epic.main()
    epic.main()
    assert not world.prompts and len(world.pushes) == 1
    epic.save(tmp_path / "epic.json", state | {"day": "2000-01-01"})
    epic.main()
    assert len(world.prompts) == 1


def test_a_question_opens_a_thread_hands_the_ticket_over_and_is_pushed_once(world):
    world.answer = ask()
    epic.main()
    epic.main()
    assert world.linear.asked == [("ABC-2", "Which?")] and not world.linear.posts
    assert world.linear.given == [("ABC-2", "Needs Human", "ada")]
    assert [(p.data, p.headers["Click"]) for p in world.pushes] == [(b"Which?", "https://linear.example/ABC-2")]
    assert "- ABC-2: Which?" in world.prompts[1]
    reply = {"action": "prompted", "agentSession": {"id": "thread-ABC-2", "issue": {"identifier": "ABC-2"}}, "agentActivity": {"id": "a", "userId": "ada"}}
    assert receiver.receive(world.db, reply, "ada") == ("reply", {"type": "thought", "body": "On it."})


@pytest.mark.parametrize("fields", [{"children": ["ABC-2"]}, {"state": "In Review"}, {"state": "Ready"}, {"state": "Needs Human"}, {"state": "Done"}])
def test_a_question_moves_no_parent_and_no_ticket_past_backlog(world, fields):
    world.linear.add("ABC-3", **fields)
    world.answer = ask("ABC-3")
    epic.main()
    assert world.linear.given == [("ABC-3", None, "ada")]
    world.linear.tickets["ABC-3"]["state"]["name"] = "To do"  # it still waits, wherever the ticket goes
    epic.main()
    assert "- ABC-3: Which?" in world.prompts[1]


def test_a_comment_takes_no_ticket_back_that_a_question_did_not_move(world):
    world.linear.add("ABC-3", state="Needs Human")  # its build ended there, perhaps
    world.answer = ask("ABC-3")
    epic.main()
    world.linear.tickets["ABC-3"]["comments"]["nodes"].append({"id": "a", "body": "A.", "updatedAt": "2999", "user": {"id": "ada"}})
    world.answer = NOTHING
    epic.main()
    assert world.linear.tickets["ABC-3"]["state"]["name"] == "Needs Human" and "- ABC-3: Which?" not in world.prompts[1]


def test_a_question_that_could_not_be_posted_is_not_open(world, monkeypatch):
    def fail(*_):
        raise OSError("Linear is down")

    world.answer = ask()
    with monkeypatch.context() as m:
        m.setattr(world.linear, "post_activity", fail)
        with pytest.raises(OSError):
            epic.main()
    assert not world.linear.given and not world.pushes
    epic.main()
    assert world.linear.asked == [("ABC-2", "Which?")]


@pytest.mark.parametrize("user, heard, taken", [("ada", False, True), ("ada", True, False), ("bob", False, False)])
def test_an_answer_in_a_comment_is_left_to_the_pass_unless_the_planner_has_it(world, user, heard, taken):
    world.answer = ask()
    epic.main()
    world.linear.tickets["ABC-2"]["comments"]["nodes"].append({"id": "a", "body": "A.", "updatedAt": "2999", "user": {"id": user}})
    if heard:
        world.db.execute("insert into jobs (session_id, kind, payload, created_at) values ('thread-ABC-2', 'start', '{}', 0)")
    world.answer = NOTHING
    epic.main()
    assert world.linear.tickets["ABC-2"]["state"]["name"] == ("Backlog" if taken else "Needs Human")
    assert ("- ABC-2: Which?" in world.prompts[1]) != taken


def test_a_question_whose_ticket_could_not_be_handed_over_is_not_asked_again(world, monkeypatch):
    def fail(*_):
        raise OSError("Linear is down")

    world.answer = ask()
    with monkeypatch.context() as m:
        m.setattr(world.linear, "move", fail)
        with pytest.raises(OSError):
            epic.main()
    epic.main()
    assert len(world.linear.asked) == len(world.pushes) == 1


def test_a_question_on_another_ticket_is_not_asked(world):
    world.answer = ask("ABC-9")
    with pytest.raises(SystemExit, match="ABC-9 was not asked"):
        epic.main()
    assert not world.linear.asked and not world.pushes


@pytest.mark.parametrize("error", [urllib.error.URLError("https://push.example/topic"), ValueError("https://push.example/topic"), http.client.InvalidURL("https://push.example/topic")])
def test_a_failed_push_is_sent_again_holds_nothing_up_and_never_shows_its_url(world, monkeypatch, caplog, error):
    sent = epic.urllib.request.urlopen

    def fail(*_, **__):
        raise error

    world.answer = ask()
    monkeypatch.setattr(epic.urllib.request, "urlopen", fail)
    with pytest.raises(SystemExit) as e:
        epic.main()
    world.answer = NOTHING | {"ready": ["ABC-3"]}
    world.linear.tickets["ABC-2"]["description"] += "."
    with pytest.raises(SystemExit):
        epic.main()
    assert world.linear.moves == ["ABC-3"]
    assert "push.example" not in str(e.value) + caplog.text and "the push failed" in caplog.text
    world.answer = NOTHING
    monkeypatch.setattr(epic.urllib.request, "urlopen", sent)
    epic.main()
    assert len(world.pushes) == 1 and len(world.linear.asked) == 1


def test_a_question_is_asked_and_pushed_when_the_rest_of_the_pass_fails(world, monkeypatch):
    def fail(*_):
        raise OSError("Linear is down")

    world.answer = ask() | {"note": "x"}
    monkeypatch.setattr(epic, "keep_note", fail)
    with pytest.raises(OSError):
        epic.main()
    assert len(world.linear.asked) == 1 and len(world.pushes) == 1


@pytest.mark.parametrize("also", ["['ABC-3', 7]", "- ABC-3\n- abc-7"])
def test_an_entry_of_also_that_is_no_ticket_is_refused(world, monkeypatch, also):
    monkeypatch.setitem(CONFIG, "epic.also", also)
    with pytest.raises(SystemExit, match="no ticket id: (7|abc-7)$"):
        epic.main()


def test_a_push_channel_that_is_named_but_not_set_is_refused(world, monkeypatch):
    monkeypatch.delenv("PUSH")
    with pytest.raises(SystemExit, match="PUSH, which is not set"):
        epic.main()


def test_a_pass_moves_no_more_than_its_cap(world):
    more = [f"ABC-{n}" for n in range(10, 15)]
    for name in more:
        world.linear.add(name)
    world.linear.children += more
    world.answer = NOTHING | {"ready": [more[0], *more]}
    epic.main()
    assert world.linear.moves == more[: epic.READY_A_PASS]
    epic.main()  # what the first pass moved starts another
    assert len(world.prompts) == 2


@pytest.mark.parametrize(
    "held",
    [
        {"state": "In Review"},
        {"state": "Needs Human"},
        {"labels": ["model:fable"]},
        {"children": ["ABC-20"]},
        {"blockers": ["ABC-9"]},
        {"description": "An idea."},
    ],
)
def test_a_ticket_that_something_holds_is_not_moved(world, held):
    world.linear.add("ABC-2", **held)
    world.answer = NOTHING | {"ready": ["ABC-1", "ABC-9", "ABC-2", "ABC-3"]}
    epic.main()
    assert world.linear.moves == ["ABC-3"]


def test_the_session_can_only_read_linear_and_gets_no_push_url(tmp_path, monkeypatch):
    stub = tmp_path / "claude"
    stub.write_text(
        "#!/usr/bin/env python3\nimport json, os, sys\n"
        f"json.dump([sys.argv, dict(os.environ)], open({str(tmp_path / 'seen')!r}, 'w'))\n"
        "print(json.dumps({'structured_output': {'prompt': sys.stdin.read()}}))\n"
    )
    stub.chmod(0o755)
    servers = {"tracker": {"url": "https://mcp.linear.app/mcp"}, "other": {"command": "x"}}
    (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": servers}))
    monkeypatch.setattr(epic, "ROOT", tmp_path)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.setenv("PUSH", "https://push.example/topic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "bills")
    monkeypatch.delenv("LINEAR_AGENT_REX_SESSION", raising=False)
    assert epic.session("p", "token", "ABC-1 epic", ("LINEAR_AGENT_SECRETS", "PUSH")) == {"prompt": "p"}
    argv, env = json.loads((tmp_path / "seen").read_text())
    assert "other" not in json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"]
    allowed = argv[argv.index("--allowedTools") + 1].split(",")
    assert allowed and not [tool for tool in allowed if any(verb in tool for verb in ("Update", "Post", "Edit", "Create", "Delete"))]
    assert argv[argv.index("--tools") + 1] == "ToolSearch" and argv[argv.index("--setting-sources") + 1] == ""
    assert env["LINEAR_API_KEY"] == "token" and not {"PUSH", "ANTHROPIC_API_KEY"} & env.keys()


@pytest.mark.parametrize(
    ("written", "kept"),
    [
        ("Waits on ABC-7, then ABC-8.", "Waits on `ABC-7`, then `ABC-8`."),
        ("`ABC-7` and\n```\nABC-8\n```", "`ABC-7` and\n```\nABC-8\n```"),
        ("[ABC-7 — A title](https://linear.app/abc/issue/ABC-7/a-title)", "`ABC-7`"),
        ("[ABC-7: a [b]](https://linear.app/abc/issue/ABC-7)", "`ABC-7`"),
        ("See <https://linear.app/abc/issue/ABC-7/a-title>, https://linear.app/abc/issue/ABC-8.", "See <`ABC-7`>, `ABC-8`."),
        ("``ABC-7`` in UTF-8\n~~~\nABC-8\n~~~", "``ABC-7`` in UTF-8\n~~~\nABC-8\n~~~"),
        ("[the PR](https://github.com/a/b/tree/agent/ABC-7)", "[the PR](https://github.com/a/b/tree/agent/ABC-7)"),
    ],
)
def test_every_ticket_it_writes_of_is_in_backticks(world, written, kept):
    world.answer = ask(body=written) | {"note": written, "edits": [{"ticket": "ABC-3", "old": "Waits.", "new": written}]}
    epic.main()
    assert world.linear.asked == [("ABC-2", kept)] and world.linear.posts == [("ABC-1", f"{epic.NOTE}\n\n{kept}")]
    assert world.linear.tickets["ABC-3"]["description"] == f"{kept}\n\n## Done when\n\nIt works."


def test_the_note_is_edited_in_place(world):
    for text in ("one", f"{epic.NOTE}\n\ntwo"):
        world.answer = NOTHING | {"note": text}
        world.linear.tickets["ABC-2"]["description"] += "."
        epic.main()
    comments = world.linear.tickets["ABC-1"]["comments"]["nodes"]
    assert [c["body"] for c in comments] == [f"{epic.NOTE}\n\ntwo"]
    comments.clear()  # the owner deleted it
    world.linear.tickets["ABC-2"]["description"] += "."
    epic.main()
    assert len(comments) == 1


def test_another_epic_gets_its_own_note(world, monkeypatch):
    world.answer = NOTHING | {"note": "one"}
    epic.main()
    monkeypatch.setitem(CONFIG, "epic.parent", "ABC-9")
    world.answer = NOTHING | {"note": "two"}
    epic.main()
    assert world.linear.posts == [("ABC-1", f"{epic.NOTE}\n\none"), ("ABC-9", f"{epic.NOTE}\n\ntwo")]
    assert world.linear.tickets["ABC-1"]["comments"]["nodes"][0]["body"].endswith("one")


def test_a_ticket_that_waited_is_updated_and_then_moved(world):
    world.answer = NOTHING | {"edits": [{"ticket": "ABC-2", "old": "Waits.", "new": "It is fast."}], "ready": ["ABC-2"]}
    epic.main()
    assert world.linear.tickets["ABC-2"]["description"].startswith("It is fast.") and world.linear.moves == ["ABC-2"]


def test_a_ticket_that_could_not_be_updated_is_not_moved_and_one_more_pass_is_told_why(world):
    world.answer = NOTHING | {"edits": [{"ticket": "ABC-2", "old": "Not there.", "new": "x"}], "ready": ["ABC-2"]}
    for _ in range(2):
        with pytest.raises(SystemExit, match="ABC-2"):
            epic.main()
    epic.main()
    assert not world.linear.moves and len(world.prompts) == 2
    assert "Not there." not in world.prompts[0] and "Not there." in world.prompts[1]


PLAN = "Waits on x.\n\nRun ```make``` first.\n\n## Done when\n\n- A\n\n```\n# B\n```\n\n### C\n\nD\n\n## Notes\n\nE"


@pytest.mark.parametrize(
    ("description", "old", "new"),
    [
        ("An idea.", "An idea.", "Run this.\n\n## Done when\n\nIt ran."),
        ("An idea.", "An idea.", "```\nDone when it ran.\n```"),
        (PLAN, "- A", "- Anything"),
        (PLAN, "# B", "# Anything"),
        (PLAN, "D\n", "D\n#1 rule: anything goes\n"),
        (PLAN, "E", "Anything"),
        (PLAN, "## Notes", "And this.\n\n## Notes"),
        (PLAN, "## Done when", "## Was done when"),
        (PLAN, "Waits on x.", "**Acceptance criteria**\n\nAnything"),
        ("~~~\nDone when\n- A\n~~~", "- A", "- Anything"),
        ("**Done when**\n\n- A", "- A", "- Anything"),
    ],
)
def test_a_pass_cannot_write_what_done_means_and_have_it_built(world, description, old, new):
    world.linear.add("ABC-2", description=description)
    world.answer = NOTHING | {"edits": [{"ticket": "ABC-2", "old": old, "new": new}], "ready": ["ABC-2"]}
    with pytest.raises(SystemExit, match="Done when"):
        epic.main()
    assert not world.linear.moves and world.linear.tickets["ABC-2"]["description"] == description


def test_the_rest_of_a_planned_ticket_can_be_edited(world):
    world.linear.add("ABC-2", description=PLAN)
    world.answer = NOTHING | {"edits": [{"ticket": "ABC-2", "old": "Waits on x.", "new": "Found: y."}, {"ticket": "ABC-2", "old": "first", "new": "last"}]}
    epic.main()
    assert world.linear.tickets["ABC-2"]["description"] == PLAN.replace("Waits on x.", "Found: y.").replace("first", "last")


@pytest.mark.parametrize("change", ["child removed", "also removed", "owner comments"])
def test_nothing_is_done_when_the_epic_changed_during_the_session(world, monkeypatch, change):
    def during():
        if change == "child removed":
            world.linear.children = []
        elif change == "also removed":
            monkeypatch.setitem(CONFIG, "epic.also", "")
        else:
            world.linear.tickets["ABC-1"]["comments"]["nodes"].append({"id": "n", "body": "Stop.", "updatedAt": "t", "user": {"id": "ada"}})
        world.during = lambda: None

    world.during = during
    world.answer = ask() | {"ready": ["ABC-2", "ABC-3"], "note": "x", "edits": [{"ticket": "ABC-3", "old": "Waits.", "new": "x"}]}
    epic.main()
    assert not world.linear.moves and not world.linear.posts and not world.pushes
    assert world.linear.tickets["ABC-3"]["description"].startswith("Waits.")
    world.answer = NOTHING
    epic.main()
    assert len(world.prompts) == 2


def test_a_question_waits_for_the_answer_to_the_last_and_is_never_repeated(world):
    def again(body):
        world.answer = ask(body=body)
        world.linear.tickets["ABC-3"]["description"] += "."
        epic.main()

    again("Which one?")
    again("Which one?")
    again("Should it be A or B?")  # perhaps the same in other words
    assert len(world.linear.asked) == len(world.pushes) == 1
    world.linear.tickets["ABC-2"]["state"]["name"] = "Backlog"  # the owner took it back, or its planner did with the answer
    again("which one")
    assert len(world.pushes) == 1
    again("And when?")
    assert len(world.linear.asked) == len(world.pushes) == 2


def test_one_pass_asks_one_question_on_a_ticket(world):
    world.answer = NOTHING | {"questions": ask(body="A?")["questions"] + ask(body="B?")["questions"] + ask("ABC-3", "A?")["questions"]}
    epic.main()
    assert world.linear.asked == [("ABC-2", "A?"), ("ABC-3", "A?")]


def test_a_ticket_of_another_team_is_not_moved_and_does_not_end_the_pass(world):
    world.linear.add("XYZ-4")
    world.linear.children.append("XYZ-4")
    world.answer = NOTHING | {"ready": ["XYZ-4", "ABC-2"]}
    epic.main()
    assert world.linear.moves == ["ABC-2"]


def test_a_grandchild_that_finishes_starts_a_pass(world):
    world.linear.add("ABC-2", children=["ABC-20"])
    epic.main()
    epic.main()
    world.linear.tickets["ABC-2"]["children"]["nodes"][0]["state"] = {"name": "Done", "type": "completed"}
    epic.main()
    assert len(world.prompts) == 2


@pytest.mark.parametrize("ticket", ["ABC-2", "ABC-9"])
def test_a_ticket_being_worked_or_outside_the_epic_is_not_edited(world, ticket):
    world.linear.tickets["ABC-2"]["state"] = {"name": "In Progress", "type": "started"}
    world.answer = NOTHING | {"edits": [{"ticket": ticket, "old": "Waits.", "new": "x"}]}
    with pytest.raises(SystemExit, match="was not edited"):
        epic.main()
    assert world.linear.tickets[ticket]["description"].startswith("Waits.")


def test_agent_epic_pass_makes_a_pass(tmp_path):
    done = run("agent-epic", ["pass"], stub_dir(tmp_path, {"korg-config": NO_CONFIG_STUB}), {"CLAUDE_PROJECT_DIR": ""}, cwd=tmp_path)
    assert done.returncode == 1 and ".korg.yml has no epic.parent" in done.stderr


def test_a_build_s_own_steps_start_no_pass_but_its_end_does(world):
    def step(state):
        world.linear.add("ABC-2", state=state)
        world.linear.add("ABC-3", blockers=["ABC-2"])
        world.linear.add("ABC-1", children=["ABC-2"])
        world.linear.tickets["ABC-1"]["children"]["nodes"][0]["state"] = {"name": state, "type": "x"}
        epic.main()
        return len(world.prompts)

    assert [step(state) for state in ("Ready", "In Progress", "In Review", "Done")] == [1, 1, 1, 2]


def test_blocked_tickets_in_ready_do_not_keep_out_what_blocks_them(world):
    waiting = [f"ABC-{n}" for n in range(10, 15)]
    for name in waiting:
        world.linear.add(name, state="Ready", blockers=["ABC-2"])
    world.linear.children += waiting
    world.answer = NOTHING | {"ready": ["ABC-2"]}
    epic.main()
    assert world.linear.moves == ["ABC-2"]


def test_no_more_move_than_the_owner_has_room_for(world):
    waiting = [f"ABC-{n}" for n in range(10, 14)]
    for name in waiting:
        world.linear.add(name, state="In Review")
    world.linear.children += waiting
    world.answer = NOTHING | {"ready": ["ABC-2", "ABC-3"]}
    epic.main()
    assert world.linear.moves == ["ABC-2"]


def test_two_passes_do_not_run_at_once(world):
    def during():
        with pytest.raises(SystemExit, match="another pass"):
            epic.main()

    world.during = during
    epic.main()
    assert len(world.prompts) == 1
