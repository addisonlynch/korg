"""korg-config reads the project's .korg.yml with whichever YAML reader the machine has."""

import subprocess

from helpers import BIN, stub_dir


def test_reads_the_config_when_the_first_python_has_no_yaml(tmp_path):
    (tmp_path / ".korg.yml").write_text("linear:\n  team: ABC\n")
    fails = "#!/usr/bin/env bash\nexit 1\n"
    stubs = stub_dir(tmp_path, {"python3": fails, "yq": fails})
    env = {"PATH": f"{stubs}:/usr/bin:/bin", "CLAUDE_PROJECT_DIR": str(tmp_path)}
    out = subprocess.run([BIN / "korg-config", "linear.team"], env=env, capture_output=True, text=True)
    assert (out.returncode, out.stdout) == (0, "ABC\n"), out.stderr
