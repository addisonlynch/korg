"""korg-format-on-edit: runs commands.format_file on the edited file and never blocks the edit."""

import json
from pathlib import Path

from helpers import run, stub_dir

# The hook calls its sibling korg-config by path, so the config is a real .korg.yml.
FORMAT_FILE = """commands:
  format_file: printf "%s" {file} > formatted; exit 3
"""


def _edit(tmp_path: Path, korg_yml: str | None):
    if korg_yml is not None:
        (tmp_path / ".korg.yml").write_text(korg_yml)
    event = json.dumps({"tool_input": {"file_path": "src/a b.py"}})
    result = run("korg-format-on-edit", [], stub_dir(tmp_path), {"CLAUDE_PROJECT_DIR": str(tmp_path)},
                 stdin=event)
    out = tmp_path / "formatted"
    return result, out.read_text() if out.exists() else None


def test_formats_the_edited_file_quoted_and_never_blocks(tmp_path: Path) -> None:
    result, formatted = _edit(tmp_path, FORMAT_FILE)
    assert result.returncode == 0
    assert formatted == "src/a b.py"


def test_no_format_command_does_nothing(tmp_path: Path) -> None:
    result, formatted = _edit(tmp_path, None)
    assert result.returncode == 0
    assert formatted is None
