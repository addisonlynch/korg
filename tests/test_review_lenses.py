"""review-lenses: which reviewers a PR gets, and the gate on their findings files."""

import json
from pathlib import Path

import pytest

from helpers import KORG_CONFIG_STUB, outputs, run, stub_dir

CURL_STUB = """#!/usr/bin/env bash
[ "${STUB_CURL_EXIT:-0}" -eq 0 ] || exit "$STUB_CURL_EXIT"
printf '%s' "$STUB_PULL"
"""


def _run(tmp_path: Path, title: str, branch: str, files: dict[str, str] | None = None,
         curl_exit: int = 0):
    stubs = stub_dir(tmp_path, {"curl": CURL_STUB, "korg-config": KORG_CONFIG_STUB})
    out = tmp_path / "out"
    env = {"GH_TOKEN": "t", "GITHUB_REPOSITORY": "o/r", "GITHUB_OUTPUT": str(out),
           "STUB_PULL": json.dumps({"title": title, "head": {"ref": branch}}),
           "STUB_CURL_EXIT": str(curl_exit)}
    args = ["5"]
    if files is not None:
        d = tmp_path / "findings"
        d.mkdir()
        for name, text in files.items():
            (d / f"{name}.json").write_text(text)
        args.append(str(d))
    return run("review-lenses", args, stubs, env), outputs(out)


@pytest.mark.parametrize("title,branch", [("[ABC-12] Fix it", "fix-it"), ("Fix it", "agent/ABC-12")])
def test_a_ticket_in_title_or_branch_adds_fitness(tmp_path: Path, title: str, branch: str) -> None:
    result, out = _run(tmp_path, title, branch)
    assert result.returncode == 0
    assert result.stdout.split() == ["fitness", "correctness", "altitude"]
    assert out == {"lenses": "fitness correctness altitude", "ticket": "ABC-12"}


@pytest.mark.parametrize("title,branch", [("Revert the ABC-3 fix", "fix-abc-3"), ("[XABC-3] x", "agent/XABC-3")])
def test_no_linked_ticket_gets_two_lenses(tmp_path: Path, title: str, branch: str) -> None:
    result, out = _run(tmp_path, title, branch)
    assert result.returncode == 0
    assert result.stdout.split() == ["correctness", "altitude"]
    assert out == {"lenses": "correctness altitude", "ticket": ""}


def test_an_unreadable_pr_fails(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, "", "", curl_exit=22)
    assert result.returncode != 0
    assert "could not read PR #5" in result.stdout


GOOD = '{"findings": [], "notes": []}'


def test_gate_passes_with_every_expected_file(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, "[ABC-1] x", "b", {"fitness": GOOD, "correctness": GOOD, "altitude": GOOD})
    assert result.returncode == 0


def test_gate_needs_only_two_files_without_a_ticket(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, "x", "b", {"correctness": GOOD, "altitude": GOOD})
    assert result.returncode == 0


@pytest.mark.parametrize("files,reason", [
    ({"correctness": GOOD, "altitude": GOOD}, "fitness reviewer left no findings"),
    ({"fitness": "", "correctness": GOOD, "altitude": GOOD}, "fitness reviewer left no findings"),
    ({"fitness": GOOD, "correctness": "{not json", "altitude": GOOD}, "correctness reviewer's findings are not a findings object"),
    ({"fitness": GOOD, "correctness": GOOD, "altitude": "null"}, "altitude reviewer's findings are not a findings object"),
])
def test_gate_fails_on_a_missing_empty_or_invalid_file(tmp_path: Path, files: dict[str, str], reason: str) -> None:
    result, _ = _run(tmp_path, "[ABC-1] x", "b", files)
    assert result.returncode == 1
    assert reason in result.stdout
