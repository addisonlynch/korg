"""linear-create-guard: the PreToolUse hook that lets a Linear issue be created only with
/korg:roadmap's footer, and lets every update through."""

import json
from pathlib import Path

import pytest
from helpers import run, stub_dir

FOOTER = "*Filed through /korg:roadmap.*"


def _guard(tmp_path: Path, tool: str, tool_input: dict) -> int:
    payload = json.dumps({"tool_name": tool, "tool_input": tool_input})
    return run("linear-create-guard", [], stub_dir(tmp_path), stdin=payload).returncode


@pytest.mark.parametrize("tool", ["mcp__linear__save_issue", "mcp__linear-other__create_issue"])
def test_a_create_without_the_footer_is_blocked(tmp_path: Path, tool: str) -> None:
    assert _guard(tmp_path, tool, {"team": "ABC", "title": "t", "description": "## What\nx"}) == 2


def test_a_create_with_no_description_is_blocked(tmp_path: Path) -> None:
    assert _guard(tmp_path, "mcp__linear__save_issue", {"team": "ABC", "title": "t"}) == 2


def test_a_create_ending_in_the_footer_passes(tmp_path: Path) -> None:
    desc = f"*Filed by Claude in an interactive session.*\n\n## What\nx\n\n{FOOTER}\n"
    assert _guard(tmp_path, "mcp__linear__save_issue", {"team": "ABC", "title": "t", "description": desc}) == 0


def test_the_footer_must_be_the_last_line(tmp_path: Path) -> None:
    desc = f"{FOOTER}\n\n## What\nx"
    assert _guard(tmp_path, "mcp__linear__save_issue", {"team": "ABC", "title": "t", "description": desc}) == 2


def test_unparseable_input_is_blocked(tmp_path: Path) -> None:
    assert run("linear-create-guard", [], stub_dir(tmp_path), stdin="not json").returncode == 2


def test_an_update_passes_without_the_footer(tmp_path: Path) -> None:
    assert _guard(tmp_path, "mcp__linear__save_issue", {"id": "ABC-12", "state": "Done"}) == 0


def test_a_footer_with_trailing_whitespace_or_crlf_passes(tmp_path: Path) -> None:
    desc = f"## What\r\nx\r\n{FOOTER}  \r\n"
    assert _guard(tmp_path, "mcp__linear__save_issue", {"team": "ABC", "title": "t", "description": desc}) == 0


def test_the_block_message_does_not_print_the_footer(tmp_path: Path) -> None:
    payload = json.dumps({"tool_name": "mcp__linear__save_issue", "tool_input": {"team": "ABC", "title": "t"}})
    result = run("linear-create-guard", [], stub_dir(tmp_path), stdin=payload)
    assert result.returncode == 2
    assert "/korg:roadmap" in result.stderr
    assert FOOTER not in result.stderr
