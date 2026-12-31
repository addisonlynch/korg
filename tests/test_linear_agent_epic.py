"""The timed passes over an epic: when one is made, what it may move to Ready, and that a question is pushed once."""

import http.client
import io
import json
import sys
import urllib.error

import pytest

from helpers import BIN

sys.path.insert(0, str(BIN.parent / "linear-agent"))
import epic  # noqa: E402

CONFIG = {"epic.parent": "ABC-1", "epic.also": "['ABC-3']", "epic.push_url_env": "PUSH", "linear.team": "ABC", "linear.agent": "Robin", "linear.owner": "Ada"}  # fmt: skip


class FakeLinear:
    """An epic, ABC-1, with one child, and ABC-3 beside it. ABC-9 is only related."""

    token = "token"

    def __init__(self):
        self.tickets, self.moves = {}, []
        for n in (1, 2, 3, 9):
            self.add(f"ABC-{n}")
        self.children = ["ABC-2"]

    def add(self, name, state="Backlog", labels=(), children=(), blockers=(), description="## Done when\n\nIt works.", comments=()):
        self.tickets[name] = {
            "identifier": name, "url": f"https://linear.example/{name}", "description": description, "state": {"name": state, "type": "x"},
            "labels": {"nodes": [{"name": label} for label in labels]}, "comments": {"nodes": list(comments)},
            "children": {"nodes": [{"identifier": child, "state": {"name": "Backlog", "type": "backlog"}} for child in children]},
            "inverseRelations": {"nodes": [{"type": "blocks", "issue": {"identifier": b, "state": {"name": "Backlog", "type": "backlog"}}} for b in blockers]},
        }  # fmt: skip

    def graphql(self, query, id):
        parent = self.tickets[id] | {"children": {"nodes": [self.tickets[child] for child in self.children]}}
        return {"viewer": {"id": "me"}, "issue": parent, "t0": self.tickets["ABC-3"]}

    def read_states(self, team):
        pass

    def issue(self, name):
        return self.tickets[name]

    def comment(self, comment_id):
        if comment_id == "gone":
            raise RuntimeError("no such comment")
        return {"body": "?", "user": {"id": "ada" if comment_id == "hers" else "me"}, "issue": {"identifier": "ABC-2"}}

    def move(self, issue, state):
        issue["state"] = {"name": state, "type": "unstarted"}
        self.moves.append(issue["identifier"])


@pytest.fixture
def world(tmp_path, monkeypatch):
    """What a pass did. `answer` is what its session returns, or raises."""

    class World:
        linear, answer, prompts, pushes = FakeLinear(), {"asks": [], "ready": []}, [], []

    def session(prompt, *_):
        World.prompts.append(prompt)
        if isinstance(World.answer, BaseException):
            raise World.answer
        return World.answer

    World.linear, World.prompts, World.pushes = FakeLinear(), [], []
    monkeypatch.setattr(epic, "config", lambda key: CONFIG.get(key, ""))
    monkeypatch.setattr(epic, "read_secrets", lambda path: {"LINEAR_CLIENT_ID": "", "LINEAR_CLIENT_SECRET": ""})
    monkeypatch.setattr(epic, "Linear", lambda *_: World.linear)
    monkeypatch.setattr(epic, "session", session)
    monkeypatch.setattr(epic.urllib.request, "urlopen", lambda request, timeout: World.pushes.append(request) or io.BytesIO())
    monkeypatch.setenv("LINEAR_AGENT_SECRETS", "unused")
    monkeypatch.setenv("STATE_DIRECTORY", str(tmp_path))
    monkeypatch.setenv("PUSH", "https://push.example/topic")
    return World


def ask(comment="c1", ticket="ABC-2"):
    return {"asks": [{"ticket": ticket, "ask": "Which?", "comment_id": comment}], "ready": []}


def test_a_pass_is_made_only_when_a_ticket_of_the_epic_changed(world):
    epic.main()
    epic.main()
    assert len(world.prompts) == 1 and "{" not in world.prompts[0]
    world.linear.add("ABC-9", state="Done")  # related only
    world.linear.add("ABC-2", comments=[{"id": "n", "updatedAt": "t", "user": {"id": "me"}}])  # the agent's own note
    epic.main()
    assert len(world.prompts) == 1
    world.linear.add("ABC-3", state="Done")
    epic.main()
    world.linear.add("ABC-1", comments=[{"id": "n", "updatedAt": "t", "user": {"id": "ada"}}])
    epic.main()
    assert len(world.prompts) == 3


def test_a_failed_pass_is_made_again(world):
    world.answer = SystemExit("failed")
    with pytest.raises(SystemExit):
        epic.main()
    world.answer = {"asks": [], "ready": []}
    epic.main()
    epic.main()
    assert len(world.prompts) == 2


def test_the_day_s_limit_stops_passes_and_is_pushed_once(world, tmp_path):
    state = {"seen": None, "pushed": [], "runs": epic.PASSES_A_DAY, "cap_pushed": False}
    epic.save(tmp_path / "state.json", epic.load(tmp_path / "state.json") | state)
    epic.main()
    epic.main()
    assert not world.prompts and len(world.pushes) == 1
    epic.save(tmp_path / "state.json", state | {"day": "2000-01-01"})
    epic.main()
    assert len(world.prompts) == 1


def test_a_question_is_pushed_once_and_a_new_one_still_is(world):
    for comment in ("c1", "c1", "c2"):
        world.answer = ask(comment)
        world.linear.tickets["ABC-2"]["description"] += "."
        epic.main()
    assert [(p.data, p.headers["Click"]) for p in world.pushes] == [(b"Which?", "https://linear.example/ABC-2")] * 2


@pytest.mark.parametrize("answer", [ask("hers"), ask("gone"), ask(ticket="ABC-3"), ask(ticket="ABC-9")])
def test_only_its_own_question_on_its_ticket_is_pushed_and_the_rest_still_are(world, answer):
    world.answer = {"asks": answer["asks"] + ask("c1")["asks"], "ready": []}
    epic.main()
    assert len(world.pushes) == 1


@pytest.mark.parametrize("error", [urllib.error.URLError("https://push.example/topic"), ValueError("https://push.example/topic"), http.client.InvalidURL("https://push.example/topic")])
def test_a_failed_push_is_sent_again_and_never_shows_its_url(world, monkeypatch, error):
    sent = epic.urllib.request.urlopen

    def fail(*_, **__):
        raise error

    world.answer = ask()
    monkeypatch.setattr(epic.urllib.request, "urlopen", fail)
    with pytest.raises(SystemExit) as e:
        epic.main()
    assert "push.example" not in str(e.value) and e.value.__suppress_context__
    monkeypatch.setattr(epic.urllib.request, "urlopen", sent)
    epic.main()
    assert len(world.pushes) == 1


def test_a_push_channel_that_is_named_but_not_set_is_refused(world, monkeypatch):
    monkeypatch.delenv("PUSH")
    with pytest.raises(SystemExit, match="PUSH, which is not set"):
        epic.main()


def test_a_pass_moves_no_more_than_its_cap(world):
    more = [f"ABC-{n}" for n in range(10, 15)]
    for name in more:
        world.linear.add(name)
    world.linear.children += more
    world.answer = {"asks": [], "ready": [more[0], *more]}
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
    world.answer = {"asks": [], "ready": ["ABC-1", "ABC-9", "ABC-2", "ABC-3"]}
    epic.main()
    assert world.linear.moves == ["ABC-3"]


def test_the_session_gets_linear_alone_and_no_push_url(tmp_path, monkeypatch):
    stub = tmp_path / "claude"
    stub.write_text(
        "#!/usr/bin/env python3\nimport json, os, sys\n"
        f"json.dump([sys.argv, dict(os.environ)], open({str(tmp_path / 'seen')!r}, 'w'))\n"
        "print(json.dumps({'structured_output': {'asks': [], 'ready': []}}))\n"
    )
    stub.chmod(0o755)
    servers = {"tracker": {"url": "https://mcp.linear.app/mcp"}, "other": {"command": "x"}}
    (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": servers}))
    monkeypatch.setattr(epic, "ROOT", tmp_path)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.setenv("PUSH", "https://push.example/topic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "bills")
    monkeypatch.delenv("LINEAR_AGENT_REX_SESSION", raising=False)
    assert epic.session("p", "token", "ABC-1 epic", ("LINEAR_AGENT_SECRETS", "PUSH")) == {"asks": [], "ready": []}
    argv, env = json.loads((tmp_path / "seen").read_text())
    assert "other" not in json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"]
    assert "mcp__tracker__UpdateIssue" in argv[argv.index("--allowedTools") + 1]
    assert env["LINEAR_API_KEY"] == "token" and not {"PUSH", "ANTHROPIC_API_KEY"} & env.keys()
