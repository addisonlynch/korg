"""post-cost-comment: the implementer's cost lands in its implementation notes comment."""

import json
from pathlib import Path

import pytest
from helpers import gh_calls, run, stub_dir

RESULT_LOG = [{"type": "result", "total_cost_usd": 1.234, "num_turns": 7, "duration_ms": 65000,
               "usage": {"input_tokens": 10, "output_tokens": 20}}]

# The edit's argv also goes to its own file: the body's `---` would split the gh_argv record.
GH_STUB = """#!/usr/bin/env bash
printf '%s\\n' "$@" >> "$STUB_DIR/gh_argv"; echo "---" >> "$STUB_DIR/gh_argv"
jqf=""; prev=""
for a in "$@"; do [ "$prev" = "--jq" ] && jqf="$a"; prev="$a"; done
case "$*" in
  *PATCH*)      printf '%s' "$*" > "$STUB_DIR/patch"; exit "${STUB_GH_PATCH_EXIT:-0}" ;;
  *--paginate*) printf '%s' "$STUB_GH_COMMENTS" | jq -r "$jqf" ;;
esac
"""
CURL_STUB = '#!/usr/bin/env bash\necho "$*" > "$STUB_DIR/curl_args"\n'

NOTES = {"id": 42, "user": {"type": "Bot"}, "body": "**Implementation notes - ABC-1**\n- a decision"}
OLDER_NOTES = {"id": 41, "user": {"type": "Bot"}, "body": "**Implementation notes - ABC-0**\n- stale"}
HUMAN_NOTES = {"id": 7, "user": {"type": "User"}, "body": "**Implementation notes** by hand"}


def _run(tmp_path: Path, phase: str, comments: list[dict], patch_exit: int = 0):
    stubs = stub_dir(tmp_path, {"gh": GH_STUB, "curl": CURL_STUB})
    log = tmp_path / "log.json"
    log.write_text(json.dumps(RESULT_LOG))
    env = {"GH_TOKEN": "t", "GITHUB_REPOSITORY": "o/r", "STUB_GH_COMMENTS": json.dumps(comments),
           "STUB_GH_PATCH_EXIT": str(patch_exit)}
    result = run("post-cost-comment", ["5", phase, "opus", str(log)], stubs, env)
    patch = stubs / "patch"
    return result, gh_calls(stubs), (stubs / "curl_args").exists(), patch.read_text() if patch.exists() else ""


def test_implementer_cost_is_appended_to_the_notes(tmp_path: Path) -> None:
    result, _, posted, patch = _run(tmp_path, "implementer", [OLDER_NOTES, HUMAN_NOTES, NOTES])
    assert result.returncode == 0
    assert "issues/comments/42" in patch and "stale" not in patch
    assert "- a decision" in patch and "**Implementation:** about" in patch and "$1.23" in patch
    assert not posted


def test_no_bot_notes_comment_warns_and_posts(tmp_path: Path) -> None:
    result, _, posted, patch = _run(tmp_path, "implementer", [HUMAN_NOTES])
    assert result.returncode == 0
    assert "::warning::" in result.stdout
    assert patch == ""
    assert posted


def test_a_failed_edit_warns_and_posts(tmp_path: Path) -> None:
    result, _, posted, _ = _run(tmp_path, "implementer", [NOTES], patch_exit=1)
    assert result.returncode == 0
    assert "::warning::" in result.stdout
    assert posted


def test_other_phases_post_their_own_comment(tmp_path: Path) -> None:
    result, calls, posted, _ = _run(tmp_path, "reviewer", [NOTES])
    assert result.returncode == 0
    assert calls == []
    assert posted


def test_several_logs_sum_into_one_comment(tmp_path: Path) -> None:
    stubs = stub_dir(tmp_path, {"gh": GH_STUB, "curl": CURL_STUB})
    logs = []
    for i, cost in enumerate([0.5, 0.25, 1.0]):
        log = tmp_path / f"log{i}.json"
        log.write_text(json.dumps([{"type": "system"}, {"type": "result", "total_cost_usd": cost,
                                    "num_turns": 2, "duration_ms": 30000,
                                    "usage": {"input_tokens": 10, "output_tokens": 5}}]))
        logs.append(str(log))
    missing = str(tmp_path / "absent.json")
    # "" is the orchestrator's log when its step never ran: the default path, absent here.
    env = {"GH_TOKEN": "t", "GITHUB_REPOSITORY": "o/r", "RUNNER_TEMP": str(tmp_path)}
    result = run("post-cost-comment", ["5", "reviewer", "opus", "", *logs, missing], stubs, env)
    assert result.returncode == 0
    body = json.loads((stubs / "curl_args").read_text().split(" -d ", 1)[1])["body"]
    assert "**Review:** about $1.75 at API prices · `opus` · 1m 30s" in body
    # Sessions, turns, tokens in and out, cache created and read (absent from these logs).
    assert "| 3 | 6 | 30 | 15 | ? | ? |" in body


@pytest.mark.parametrize(("phase", "label"), [("responder", "Fix round"), ("auditor", "auditor")])
def test_a_phase_without_a_round_number_is_named(tmp_path: Path, phase: str, label: str) -> None:
    stubs = stub_dir(tmp_path, {"gh": GH_STUB, "curl": CURL_STUB})
    log = tmp_path / "log.json"
    log.write_text(json.dumps(RESULT_LOG))
    run("post-cost-comment", ["5", phase, "opus", str(log)], stubs, {"GH_TOKEN": "t", "GITHUB_REPOSITORY": "o/r"})
    body = json.loads((stubs / "curl_args").read_text().split(" -d ", 1)[1])["body"]
    assert f"**{label}:** about $1.23" in body


def test_a_fix_round_is_named_and_large_counts_are_grouped(tmp_path: Path) -> None:
    stubs = stub_dir(tmp_path, {"gh": GH_STUB, "curl": CURL_STUB})
    log = tmp_path / "log.json"
    log.write_text(json.dumps([{"type": "result", "total_cost_usd": 0.54, "num_turns": 10, "duration_ms": 30000,
                                "usage": {"input_tokens": 14, "output_tokens": 2746,
                                          "cache_read_input_tokens": 1334312}}]))
    env = {"GH_TOKEN": "t", "GITHUB_REPOSITORY": "o/r"}
    run("post-cost-comment", ["5", "responder round 1", "opus", str(log)], stubs, env)
    body = json.loads((stubs / "curl_args").read_text().split(" -d ", 1)[1])["body"]
    assert "**Fix round 1:** about $0.54 at API prices · `opus` · 30s" in body
    assert "| 1 | 10 | 14 | 2,746 | ? | 1,334,312 |" in body
