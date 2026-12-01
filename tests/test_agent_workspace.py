"""agent-workspace: a ticket's local worktree, its ports and Rex tab (open), and its removal behind
a confirmation for unpublished work (cleanup). Runs against a real repo with a bare origin."""

import subprocess
from pathlib import Path

import pytest
from helpers import TEAM, run, stub_dir

_CONFIG_STUB = f"""#!/usr/bin/env bash
case "$1" in
  linear.team) echo {TEAM} ;;
  workspace.ports) echo "${{STUB_PORTS-}}" ;;
  commands.worktree_setup) echo "${{STUB_SETUP-}}" ;;
  commands.worktree_cleanup) echo "${{STUB_CLEANUP-}}" ;;
esac
"""
_REX_STUB = '#!/usr/bin/env bash\nprintf \'%s\\n\' "$@" > "$STUB_DIR/rex_argv"\n'


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def _commit(cwd: Path, *args: str) -> None:
    _git(cwd, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", *args)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    root = tmp_path / "repo"
    _git(tmp_path, "clone", "-q", str(origin), str(root))
    _commit(root, "--allow-empty", "-m", "init")
    _git(root, "push", "-q", "origin", "HEAD:main")
    return root


def _ws(repo: Path, tmp_path: Path, *args: str, **env: str):
    stubs = stub_dir(tmp_path, {"korg-config": _CONFIG_STUB, "rex": _REX_STUB})
    return run("agent-workspace", list(args), stubs, env={"REX_SESSION": "s1"} | env, cwd=repo), stubs


def _wt(repo: Path, n: int) -> Path:
    return repo / ".claude" / "worktrees" / f"agent-{TEAM}-{n}"


@pytest.mark.parametrize("ticket", ["5", f"{TEAM}-5", "05"])
def test_open_normalizes_the_ticket_id(repo, tmp_path, ticket):
    result, _ = _ws(repo, tmp_path, "open", ticket)
    assert result.returncode == 0, result.stderr
    assert _git(_wt(repo, 5), "branch", "--show-current").strip() == f"agent/{TEAM}-5"


@pytest.mark.parametrize("ticket", ["XYZ-5", "five", f"{TEAM}-"])
def test_open_rejects_a_foreign_or_malformed_id(repo, tmp_path, ticket):
    result, _ = _ws(repo, tmp_path, "open", ticket)
    assert result.returncode == 2
    assert not (repo / ".claude").exists()


def test_open_starts_from_the_pushed_branch(repo, tmp_path):
    _commit(repo, "--allow-empty", "-m", "wip")
    _git(repo, "push", "-q", "origin", f"HEAD:agent/{TEAM}-7")
    pushed = _git(repo, "rev-parse", "HEAD").strip()
    _git(repo, "reset", "-q", "--hard", "HEAD~1")

    result, _ = _ws(repo, tmp_path, "open", "7")

    assert result.returncode == 0, result.stderr
    assert _git(_wt(repo, 7), "rev-parse", "HEAD").strip() == pushed


def test_open_writes_ports_runs_setup_and_opens_one_rex_tab(repo, tmp_path):
    result, stubs = _ws(
        repo, tmp_path, "open", "142", STUB_PORTS="API_PORT=8000 VITE_PORT=5100", STUB_SETUP="echo {root} > setup-root"
    )

    assert result.returncode == 0, result.stderr
    wt = _wt(repo, 142)
    assert (wt / ".korg-ports.env").read_text() == "API_PORT=8042\nVITE_PORT=5142\n"
    assert (wt / "setup-root").read_text().strip() == str(repo)
    rex = (stubs / "rex_argv").read_text().splitlines()
    assert rex[:7] == ["window", "new", "-s", "s1", f"{TEAM}-142", "--cwd", str(wt)]
    assert rex[7:11] == ["--", "env", "API_PORT=8042", "VITE_PORT=5142"]


def test_open_rejects_a_malformed_port_before_creating_anything(repo, tmp_path):
    result, _ = _ws(repo, tmp_path, "open", "5", STUB_PORTS="api=8000")
    assert result.returncode == 2
    assert not _wt(repo, 5).exists()


def test_open_outside_rex_warns_and_keeps_the_worktree(repo, tmp_path):
    result, stubs = _ws(repo, tmp_path, "open", "5", REX_SESSION="")
    assert result.returncode == 0
    assert "warning: not in a Rex session" in result.stderr
    assert _wt(repo, 5).is_dir()
    assert not (stubs / "rex_argv").exists()


def test_cleanup_removes_a_clean_worktree_and_its_branch_after_the_cleanup_command(repo, tmp_path):
    _ws(repo, tmp_path, "open", "5", STUB_PORTS="API_PORT=8000")
    marker = tmp_path / "stopped"

    result, _ = _ws(repo, tmp_path, "cleanup", f"{TEAM}-5", STUB_CLEANUP=f'echo "$API_PORT" > {marker}')

    assert result.returncode == 0, result.stderr
    assert marker.read_text().strip() == "8005"
    assert not _wt(repo, 5).exists()
    assert _git(repo, "branch", "--list", f"agent/{TEAM}-5").strip() == ""


@pytest.mark.parametrize("work", ["uncommitted", "unpushed"])
def test_cleanup_with_unpublished_work_changes_nothing_without_force(repo, tmp_path, work):
    _ws(repo, tmp_path, "open", "5")
    wt = _wt(repo, 5)
    (wt / "new.txt").write_text("x")
    if work == "unpushed":
        _git(wt, "add", "new.txt")
        _commit(wt, "-m", "local")
    marker = tmp_path / "stopped"

    result, _ = _ws(repo, tmp_path, "cleanup", "5", STUB_CLEANUP=f"touch {marker}")

    assert result.returncode == 3
    assert "unpublished work" in result.stderr
    assert (wt / "new.txt").exists()
    assert _git(repo, "branch", "--list", f"agent/{TEAM}-5").strip() != ""
    assert not marker.exists()

    forced, _ = _ws(repo, tmp_path, "cleanup", "5", "--force")
    assert forced.returncode == 0, forced.stderr
    assert not wt.exists()


def test_cleanup_command_runs_without_the_scripts_strict_mode(repo, tmp_path):
    _ws(repo, tmp_path, "open", "5", STUB_PORTS="API_PORT=8000")
    result, _ = _ws(repo, tmp_path, "cleanup", "5", STUB_CLEANUP="false | true")
    assert result.returncode == 0, result.stderr
    assert not _wt(repo, 5).exists()


def test_cleanup_keeps_the_worktree_when_the_cleanup_command_fails(repo, tmp_path):
    _ws(repo, tmp_path, "open", "5")
    result, _ = _ws(repo, tmp_path, "cleanup", "5", STUB_CLEANUP="false")
    assert result.returncode == 1
    assert _wt(repo, 5).is_dir()
