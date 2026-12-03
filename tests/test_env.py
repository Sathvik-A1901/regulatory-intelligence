"""The local .env loader: values, quotes, comments, and the shell always winning."""

import subprocess
from pathlib import Path

from answer.env import load_env

ROOT = Path(__file__).resolve().parent.parent


def test_loads_values_without_overriding_the_shell(tmp_path, monkeypatch):
    for k in ("A_KEY", "B_KEY", "C_KEY", "D_KEY", "E_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("D_KEY", "from-shell")
    f = tmp_path / ".env"
    f.write_text('# comment\n\nA_KEY=plain\nB_KEY="has # hash"\nexport C_KEY=x  # trailing note\n'
                 "D_KEY=from-file\nE_KEY=\n# F_KEY=commented\n", encoding="utf-8")
    import os

    assert load_env(f) == ["A_KEY", "B_KEY", "C_KEY"]
    assert (os.environ["A_KEY"], os.environ["B_KEY"], os.environ["C_KEY"]) == ("plain", "has # hash", "x")
    assert os.environ["D_KEY"] == "from-shell"  # the shell wins
    assert "E_KEY" not in os.environ and "F_KEY" not in os.environ  # empty and commented lines skipped


def test_missing_file_is_fine(tmp_path):
    assert load_env(tmp_path / "nope.env") == []


def test_dotenv_is_gitignored_but_the_example_is_not():
    def ignored(name):
        return subprocess.run(["git", "check-ignore", "-q", name], cwd=ROOT).returncode == 0

    assert ignored(".env") and ignored(".env.local")
    assert not ignored(".env.example")
