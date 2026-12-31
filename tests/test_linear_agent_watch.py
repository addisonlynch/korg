"""The Linear agent's Rex tab: what watch.py prints for a run, and that a run never depends on its tab."""

import io
import json
import logging
import sys
import threading

import pytest

from helpers import BIN, write_executable

sys.path.insert(0, str(BIN.parent / "linear-agent"))
import runner  # noqa: E402
import watch  # noqa: E402


def said(role, *parts):
    return {"type": role, "message": {"content": list(parts)}}


def test_shows_messages_commands_and_the_start_of_results():
    assert watch.render(said("assistant", {"type": "text", "text": "Looking."})) == (["Looking."], None)
    lines, doing = watch.render(said("assistant", {"type": "tool_use", "name": "Bash", "input": {"command": "make test"}}))
    assert "make test" in lines[0] and doing == "Bash make test"
    lines, _ = watch.render(said("user", {"type": "tool_result", "content": "\n".join(map(str, range(50)))}))
    assert "\n5\n… 44 more lines" in lines[0]


def test_shows_what_a_linear_tool_was_given_and_a_pass_s_result():
    update = {"type": "tool_use", "name": "mcp__linear__UpdateIssue", "input": {"id": "ABC-1"}}
    assert "ABC-1" in watch.render(said("assistant", update))[0][0]
    result = {"type": "tool_use", "name": "StructuredOutput", "input": {"edits": [], "ready": ["ABC-2"], "note": "", "questions": []}}
    assert "ABC-2" in watch.render(said("assistant", result))[0][0]


def test_a_tool_s_output_cannot_drive_the_terminal():
    evil = "a\x1b]52;c;aGk=\x07b\x1b[2Jc\x9b31md"
    lines, _ = watch.render(said("user", {"type": "tool_result", "content": evil}))
    assert not watch.CONTROL.search(lines[0].replace(watch.DIM, "").replace(watch.PLAIN, ""))


def test_a_line_still_being_written_waits():
    file = io.BytesIO(b'{"n": 1}\n{"n": ')
    assert list(watch.entries(file)) == [{"n": 1}]
    at = file.tell()
    file.seek(0, io.SEEK_END)
    file.write(b"2}\n")
    file.seek(at)
    assert list(watch.entries(file)) == [{"n": 2}]


@pytest.fixture
def ended(tmp_path, monkeypatch):
    """Runs the viewer on a transcript of `entries` whose run has ended, from the byte where `skip` entries end."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(watch, "LINGER_S", 0)
    monkeypatch.setattr(watch, "running", lambda _: False)

    def view(entries, skip=0):
        lines = [json.dumps(entry) + "\n" for entry in entries]
        project = tmp_path / ".claude/projects/p"
        project.mkdir(parents=True)
        (project / "c1.jsonl").write_text("".join(lines))
        watch.main("ABC-1 builder", "c1", 7, len("".join(lines[:skip])))

    return view


def test_a_resumed_run_does_not_replay_the_earlier_turn(ended, capsys):
    ended([said("assistant", {"type": "text", "text": text}) for text in ("Old turn.", "This turn.")], skip=1)
    out = capsys.readouterr().out
    assert "This turn." in out and "Old turn." not in out


def test_what_it_cannot_read_is_announced_and_the_rest_is_shown(ended, capsys):
    bad = {"type": "tool_use", "name": "Bash"}
    ended([said("assistant", bad), said("assistant", {"type": "text", "text": "half \ud83d pair"})])
    out = capsys.readouterr().out
    assert "Leaving out" in out and "half  pair" in out


def test_a_missing_transcript_is_said(tmp_path, ended, capsys):
    watch.main("ABC-1 builder", "c1", 7, 0)
    assert "Found no transcript" in capsys.readouterr().out


@pytest.fixture
def tabs(tmp_path, monkeypatch):
    """A Runner with only what `show` uses, and an empty PATH directory for a stub `rex`."""
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.setenv("STUB_DIR", str(tmp_path))
    monkeypatch.setattr(runner, "ROOT", tmp_path)
    it = object.__new__(runner.Runner)
    it.tabs = threading.Lock()
    return it


def test_the_tab_watches_the_run(tabs, tmp_path):
    write_executable(tmp_path / "rex", '#!/bin/sh\nfor a; do last=$a; done\nprintf %s "$last" > "$STUB_DIR/args"\n')
    tabs.show("Agent", "ABC-1 builder", "c1", 7, 90, tmp_path)
    args = json.loads((tmp_path / "args").read_text())
    assert (args["label"], args["name"], args["command"][2:]) == ("Agent", "ABC-1 builder", ["ABC-1 builder", "c1", "7", "90"])


def test_a_rex_failure_is_logged_and_does_not_reach_the_run(tabs, tmp_path, caplog):
    write_executable(tmp_path / "rex", "#!/bin/sh\necho no server >&2\nexit 1\n")
    with caplog.at_level(logging.WARNING):
        tabs.show("Agent", "ABC-1 builder", "c1", 7, 90, tmp_path)
    assert "no Rex tab: no server" in caplog.text
