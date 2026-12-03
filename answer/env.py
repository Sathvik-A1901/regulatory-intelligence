"""Load the local .env file (gitignored) into the environment, without overriding what is already set.

    KEY=value            # plain
    KEY="value with #"   # quoted values keep # and spaces
    # comment lines and blank lines are skipped

Used at service start (api.app.default_service, evals.answer_eval) so API keys live in one local file
instead of being typed into each shell. A variable already set in the shell wins over the file.
"""

from __future__ import annotations

import os
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def load_env(path: Path = ENV_FILE) -> list[str]:
    """Set each KEY=value from `path` that is not already in os.environ. Returns the names it set."""
    if not path.exists():
        return []
    loaded = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()
        if key and value and key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded
