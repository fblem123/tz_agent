"""Provision a private signing key and authenticated gateway assertion."""
import re
import secrets
import sys
from pathlib import Path


def provision(path, value):
    if path.exists():
        if path.read_text() != value:
            raise RuntimeError(f"Workspace authentication configuration differs: {path.name}")
        return
    with path.open("x") as stream:
        path.chmod(0o600)
        stream.write(value)


def main():
    env, caddy = map(Path, sys.argv[1:])
    name = "WORKSPACE_SESSION_SECRET"
    if env.exists():
        match = re.fullmatch(rf"{name}=([A-Za-z0-9_-]{{43,}})\n", env.read_text())
        if not match:
            raise RuntimeError("Invalid workspace session configuration")
        key = match.group(1)
    else:
        key = secrets.token_urlsafe(48)
    provision(env, f"{name}={key}\n")
    provision(caddy, f"header_up X-Tzagent-Login-Secret {key}\n")


if __name__ == "__main__":
    main()
