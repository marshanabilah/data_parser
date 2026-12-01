"""Load optional dashboard settings from a local .env file."""

import os
import shlex
from pathlib import Path

DASHBOARD_KEYS = frozenset({"ADMIN_PASSWORD_HASH", "DASHBOARD_SECRET", "DASHBOARD_INSECURE_LOCAL", "DASHBOARD_DB", "OPENROUTER_API_KEY"})


def load_dashboard_env(path=".env"):
    env_file = Path(path)
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key not in DASHBOARD_KEYS or key in os.environ:
            continue
        parts = shlex.split(value, comments=True)
        if len(parts) > 1:
            raise ValueError(f"Invalid value for {key} in .env")
        os.environ[key] = parts[0] if parts else ""
