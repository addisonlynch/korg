"""evals/pr-review/shim/gh: reads reach the real gh, writes never do."""

import json
import os
import subprocess
from pathlib import Path

import pytest
from helpers import write_executable

SHIM = Path(__file__).resolve().parents[1] / "evals" / "pr-review" / "shim" / "gh"
PR_VIEW = {"title": "T", "body": "B", "comments": [{"body": "a finding from another bot"}],
           "reviews": [{"body": "a review from another bot"}]}
REAL_GH = f"""#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$STUB_DIR/real_argv"
echo "$GH_TOKEN" > "$STUB_DIR/real_token"
echo '{json.dumps(PR_VIEW)}'
"""


def shim(tmp_path: Path, *argv: str) -> subprocess.CompletedProcess:
    write_executable(tmp_path / "real-gh", REAL_GH)
    env = os.environ | {"GH_SHIM_LOG": str(tmp_path / "gh.jsonl"),
                        "GH_SHIM_REAL": str(tmp_path / "real-gh"),
                        "GH_SHIM_TOKEN": "real-token", "STUB_DIR": str(tmp_path)}
    return subprocess.run([str(SHIM), *argv], env=env, capture_output=True, text=True)


def logged(tmp_path: Path) -> list[dict]:
    return [json.loads(line) for line in (tmp_path / "gh.jsonl").read_text().splitlines()]


def forwarded(tmp_path: Path) -> bool:
    return (tmp_path / "real_argv").exists()


@pytest.mark.parametrize("argv", [
    ["api", "repos/o/r/pulls/1/comments", "-X", "POST", "-f", "body=[fix here] x", "-f", "path=a.py"],
    ["api", "repos/o/r/pulls/1/comments", "-f", "body=no explicit method"],
    ["api", "--method", "DELETE", "repos/o/r/issues/1/labels/needs-review"],
    ["api", "repos/o/r/check-runs/1", "-X", "PATCH", "-f", "conclusion=failure"],
    # Every spelling gh accepts for a flag and its value.
    ["api", "-XDELETE", "repos/o/r/issues/1/labels/x"],
    ["api", "-X=POST", "repos/o/r/issues"],
    ["api", "--method=PUT", "repos/o/r/issues/1/labels"],
    ["api", "repos/o/r/issues", "-ftitle=x"],
    ["api", "repos/o/r/issues", "-Fnumber=1"],
    ["api", "repos/o/r/issues", "--field=title=x"],
    ["api", "repos/o/r/issues", "--raw-field=title=x"],
    ["api", "repos/o/r/issues", "--input=body.json"],
    # The last method named is not the one gh uses when a flag swallows it as its value.
    ["api", "-X", "POST", "repos/o/r/issues", "-f", "title=x", "-p", "-XGET"],
    ["pr", "review", "1", "--repo", "o/r", "--comment", "--body", "summary"],
    ["pr", "comment", "1", "--repo", "o/r", "--body", "x"],
    ["pr", "edit", "1", "--repo", "o/r", "--add-label", "x"],
])
def test_a_write_is_recorded_and_never_forwarded(tmp_path: Path, argv: list[str]) -> None:
    result = shim(tmp_path, *argv)
    assert result.returncode == 0
    assert [(c["kind"], c["args"]) for c in logged(tmp_path)] == [("write", argv)]
    assert not forwarded(tmp_path)


def test_a_write_records_its_fields(tmp_path: Path) -> None:
    shim(tmp_path, "api", "repos/o/r/pulls/1/comments", "-X", "POST", "-f", "body=[nit] a=b",
         "-fpath=a.py", "-F", "line=3")
    assert logged(tmp_path)[0]["fields"] == {"body": "[nit] a=b", "path": "a.py", "line": "3"}


@pytest.mark.parametrize("argv", [
    ["issue", "create", "--title", "x"],
    ["api", "graphql", "-f", "query=query { viewer { login } }"],
    ["repo", "delete", "o/r"],
    ["api", "/graphql", "-f", "query=query { viewer { login } }"],
    ["api", "https://example.com/x"],
    # gh reads a boolean shorthand and a value flag out of one clustered token.
    ["api", "-iXDELETE", "repos/o/r/issues/1/labels/x"],
    ["api", "-iftitle=x", "repos/o/r/issues"],
    ["api", "repos/o/r/commits", "--cache", "1h"],
    ["api", "-X", "GET", "repos/o/r/commits", "-f", "per_page=1"],
    ["pr", "view", "1", "--comments"],
    ["pr", "view", "1", "-wc"],
    ["pr", "view", "1", "--json", "comments", "--template", "{{.comments}}"],
    ["pr", "view", "1", "--json", "comments", "-q.comments"],
    [],
])
def test_a_command_off_the_read_allowlist_is_refused(tmp_path: Path, argv: list[str]) -> None:
    result = shim(tmp_path, *argv)
    assert result.returncode == 1
    assert not forwarded(tmp_path)


@pytest.mark.parametrize(("argv", "sent"), [
    (["pr", "diff", "1", "--repo", "o/r", "--name-only"], "pr diff 1 --repo o/r --name-only"),
    (["api", "repos/o/r/contents/a.py"], "api -X GET repos/o/r/contents/a.py"),
    (["api", "--method=get", "repos/o/r/commits", "--paginate", "--jq", ".[].sha"],
     "api -X GET repos/o/r/commits --paginate --jq .[].sha"),
    (["pr", "view", "1", "-R", "o/r"], "pr view 1 --repo o/r"),
])
def test_a_read_is_forwarded_rebuilt_with_the_real_token(tmp_path: Path, argv: list[str], sent: str) -> None:
    result = shim(tmp_path, *argv)
    assert result.returncode == 0
    assert (tmp_path / "real_argv").read_text().strip() == sent
    assert (tmp_path / "real_token").read_text().strip() == "real-token"


@pytest.mark.parametrize("argv", [
    ["repos/o/r/pulls/1/comments", "--paginate"],
    ["repos/o/r/issues/1/comments"],
    ["repos/o/r/pulls/1/reviews"],
    ["repos/o/r/issues/1/timeline"],
    # A value flag ahead of the endpoint must not hide it.
    ["-X", "GET", "repos/o/r/pulls/1/reviews"],
])
def test_existing_comments_and_reviews_read_as_empty(tmp_path: Path, argv: list[str]) -> None:
    result = shim(tmp_path, "api", *argv)
    assert result.stdout.strip() == "[]"
    assert not forwarded(tmp_path)


def test_an_empty_read_goes_through_the_callers_jq(tmp_path: Path) -> None:
    result = shim(tmp_path, "api", "repos/o/r/pulls/1/comments", "--jq", ".[].body")
    assert result.returncode == 0
    assert result.stdout == ""


def test_pr_view_drops_other_reviewers_comments(tmp_path: Path) -> None:
    result = shim(tmp_path, "pr", "view", "1", "--repo", "o/r", "--json", "title,body,comments,reviews")
    assert json.loads(result.stdout) == PR_VIEW | {"comments": [], "reviews": []}


@pytest.mark.parametrize("jq_flag", [
    ["-q", '"\\(.title) \\(.comments | length)"'],
    ['--jq="\\(.title) \\(.comments | length)"'],
])
def test_pr_view_applies_the_callers_jq_after_dropping_them(tmp_path: Path, jq_flag: list[str]) -> None:
    result = shim(tmp_path, "pr", "view", "1", "--repo", "o/r", "--json", "title,comments", *jq_flag)
    assert result.stdout.strip() == "T 0"
    assert "jq" not in (tmp_path / "real_argv").read_text()
