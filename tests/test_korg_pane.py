"""korg-pane's shell half: what it asks Rex for, and how Rex's answers become exit codes. The Lua it
hands to `rex do` needs a real Rex server, so it is proven by a run, not here."""

import json
from pathlib import Path

import pytest
from helpers import run, stub_dir

PANE = "block:abc"
# Whether this machine has a user systemd must not decide what the tests see.
SYSTEMCTL_STUB = """#!/usr/bin/env bash
exit "$STUB_SYSTEMD_EXIT"
"""
REX_STUB = """#!/usr/bin/env bash
printf '%s\\0' "$@" > "$STUB_DIR/rex_argv"
printf '%s' "$STUB_REX_OUT"
exit "$STUB_REX_EXIT"
"""


def _run(
    tmp_path: Path,
    args: list[str],
    *,
    out: str = "",
    code: int = 0,
    stdin: str = "",
    block: str = "block:me",
    systemd: bool = False,
):
    stubs = stub_dir(tmp_path, {"rex": REX_STUB, "systemctl": SYSTEMCTL_STUB})
    env = {"REX_BLOCK": block, "STUB_REX_OUT": out, "STUB_REX_EXIT": str(code), "STUB_SYSTEMD_EXIT": "0" if systemd else "1"}
    r = run("korg-pane", args, stubs, env, cwd=tmp_path, stdin=stdin)
    argv = stubs / "rex_argv"
    return r, argv.read_text().split("\0")[:-1] if argv.exists() else []


def test_start_opens_a_pane_beside_the_caller_and_prints_its_id(tmp_path: Path) -> None:
    (tmp_path / "brief.md").write_text("do it")
    (tmp_path / "out").mkdir()
    created = json.dumps({"block_ids": [PANE]})
    r, argv = _run(tmp_path, ["start", "ABC-1", "brief.md", "out/review.md", "--model", "opus"], out=created)
    assert (r.returncode, r.stdout.strip()) == (0, PANE)
    assert "--focus=false" in argv
    assert argv[argv.index("-b") + 1] == "block:me"
    command = argv[argv.index("--") + 1 :]
    assert command[:2] == ["claude", f"Read {tmp_path / 'brief.md'} and do what it says."]
    assert command[-2:] == ["--model", "opus"]
    # Only these two files: another worker's report may sit beside them.
    report = tmp_path / "out/review.md"
    allowed = json.loads(command[command.index("--settings") + 1])["permissions"]["allow"]
    assert allowed == [f"Read(/{tmp_path / 'brief.md'})", f"Read(/{report})", f"Edit(/{report})"]


@pytest.mark.parametrize(("out", "code"), [("", 3), ("{}", 0)])
def test_start_fails_when_rex_opens_no_pane(tmp_path: Path, out: str, code: int) -> None:
    (tmp_path / "brief.md").write_text("do it")
    r, _ = _run(tmp_path, ["start", "ABC-1", "brief.md", "report.md"], out=out, code=code)
    assert (r.returncode, r.stdout) == (2, "")
    assert "korg-pane: rex" in r.stderr


def test_start_refuses_a_report_in_a_missing_directory(tmp_path: Path) -> None:
    (tmp_path / "brief.md").write_text("do it")
    r, argv = _run(tmp_path, ["start", "ABC-1", "brief.md", "absent/report.md"])
    assert (r.returncode, argv) == (2, [])


def test_start_limits_the_worker_s_memory_where_systemd_runs(tmp_path: Path) -> None:
    (tmp_path / "brief.md").write_text("do it")
    _, argv = _run(tmp_path, ["start", "ABC-1", "brief.md", "report.md"], out=json.dumps({"block_ids": [PANE]}), systemd=True)
    command = argv[argv.index("--") + 1 :]
    assert command[0] == "systemd-run"
    assert "MemoryMax=4G" in command
    assert command[command.index("--") + 1] == "claude"


def test_start_refuses_a_missing_or_empty_brief(tmp_path: Path) -> None:
    (tmp_path / "empty.md").touch()
    for brief in ("absent.md", "empty.md"):
        r, argv = _run(tmp_path, ["start", "ABC-1", brief, "report.md"])
        assert (r.returncode, argv) == (2, [])


@pytest.mark.parametrize(
    ("out", "code", "want", "line"),
    [
        ("done\n", 0, 0, "done"),
        ("blocked permission Bash\n", 4, 4, "blocked permission Bash"),
        ("exited 1\n", 1, 1, "exited 1"),
        ("", 3, 1, "closed"),  # Rex's own "not found", not korg-pane's "not in Rex"
        ("", 1, 2, ""),
        ("", 0, 2, ""),
    ],
)
def test_wait_maps_what_rex_answers(tmp_path: Path, out: str, code: int, want: int, line: str) -> None:
    r, _ = _run(tmp_path, ["wait", PANE], out=out, code=code)
    assert (r.returncode, r.stdout.strip()) == (want, line)


def test_send_passes_a_multiline_message_whole(tmp_path: Path) -> None:
    text = 'one "quoted"\ntwo $HOME'
    _, argv = _run(tmp_path, ["send", PANE], out="done\n", stdin=text)
    assert json.loads(argv[argv.index("--args") + 1]) == {"text": text, "after": ""}


def test_the_known_block_reaches_the_script(tmp_path: Path) -> None:
    _, argv = _run(tmp_path, ["wait", PANE, "--after", "T1"], out="done\n")
    assert json.loads(argv[argv.index("--args") + 1])["after"] == "T1"


def test_refuses_outside_rex_and_on_bad_usage(tmp_path: Path) -> None:
    r, argv = _run(tmp_path, ["wait", PANE], block="")
    assert (r.returncode, argv) == (3, [])
    for args in ([], ["wait"], ["wait", PANE, "--bogus"], ["wait", PANE, "--after"], ["send", PANE], ["start", "ABC-1"], ["start", "ABC-1", "brief.md", "--model"], ["nope", PANE]):
        r, argv = _run(tmp_path, args)
        assert (r.returncode, argv) == (2, []), args
