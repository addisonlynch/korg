"""korg-changed-tests: the test files the uncommitted change touches, new files included."""

import subprocess
from pathlib import Path

from helpers import run, stub_dir


def _git(repo: Path, *argv: str) -> None:
    subprocess.run(["git", "-C", str(repo), *argv], check=True, capture_output=True)


def test_lists_changed_and_untracked_tests_only(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "src").mkdir()
    for f in ("tests/test_a.py", "tests/test_b.py", "src/main.py"):
        (repo / f).write_text("x\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "files")
    (repo / "tests/test_a.py").write_text("y\n")
    (repo / "src/main.py").write_text("y\n")
    (repo / "src/widget.test.ts").write_text("new\n")

    result = run("korg-changed-tests", [], stub_dir(tmp_path), cwd=repo)
    assert result.returncode == 0, result.stderr
    assert sorted(result.stdout.split()) == ["src/widget.test.ts", "tests/test_a.py"]


def test_no_test_change_prints_nothing(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "main.py").write_text("x\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
    (repo / "main.py").write_text("y\n")

    result = run("korg-changed-tests", [], stub_dir(tmp_path), cwd=repo)
    assert result.returncode == 0
    assert result.stdout.strip() == ""


def test_outside_a_repo_fails(tmp_path: Path) -> None:
    result = run("korg-changed-tests", [], stub_dir(tmp_path), cwd=tmp_path)
    assert result.returncode != 0
