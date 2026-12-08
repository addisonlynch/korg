"""scripts/lint-text: a violation fails the lint even when another file breaks the scan."""

import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Built at runtime so this file does not itself trip the ticket-id check.
TICKET = "QQQ" + "-123"


def _clone(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    subprocess.run(["git", "clone", "-q", str(ROOT), str(repo)], check=True)
    shutil.copy(ROOT / "scripts/lint-text", repo / "scripts/lint-text")
    return repo


def _lint(repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(repo / "scripts/lint-text")], cwd=repo, capture_output=True, text=True)


def test_violation_fails_beside_an_unstaged_delete(tmp_path: Path) -> None:
    repo = _clone(tmp_path)
    (repo / "README.md").unlink()  # still in the index: grep errors on it
    (repo / "plant.md").write_text(f"{TICKET}\n")

    result = _lint(repo)
    assert result.stdout == f"lint-text: ticket id: plant.md:1:{TICKET}\n"
    assert result.returncode == 1


def test_unstaged_delete_alone_passes(tmp_path: Path) -> None:
    repo = _clone(tmp_path)
    (repo / "README.md").unlink()

    result = _lint(repo)
    assert result.returncode == 0, result.stdout + result.stderr
