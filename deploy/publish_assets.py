"""Populate the gateway's shared immutable assets before a release is activated."""
import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.request import urlopen


ASSET_NAME = r"[A-Za-z0-9][A-Za-z0-9_.-]*"


def asset_names(html):
    return set(re.findall(rf'(?:src|href)="/assets/({ASSET_NAME})"', html))


def publish(destination, content):
    if destination.exists():
        if destination.read_bytes() != content:
            raise RuntimeError(f"Immutable asset collision: {destination.name}")
        return
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as temporary:
        staged = Path(temporary.name)
        try:
            temporary.write(content)
            temporary.flush()
            os.fchmod(temporary.fileno(), 0o644)
            os.replace(staged, destination)
        finally:
            staged.unlink(missing_ok=True)


def main():
    domain = sys.argv[1]
    root, source, previous, current = map(Path, sys.argv[2:])
    available = {path.name: path for path in source.iterdir() if path.is_file() and not path.is_symlink()}
    expected = asset_names(current.read_text())
    if not expected or not expected.issubset(available):
        raise RuntimeError("New HTML references assets missing from the frontend image")
    for name, path in available.items():
        if not re.fullmatch(ASSET_NAME, name):
            raise RuntimeError("Invalid release asset name")
        publish(root / "assets" / name, path.read_bytes())
    for name in asset_names(previous.read_text()):
        target = root / "assets" / name
        if target.exists():
            continue
        with urlopen(f"{domain}/assets/{name}", timeout=10) as response:
            content = response.read(16 * 1024 * 1024 + 1)
            if not content or len(content) > 16 * 1024 * 1024 or response.headers.get_content_type() == "text/html":
                raise RuntimeError(f"Could not seed previous asset: {name}")
        publish(target, content)


if __name__ == "__main__":
    main()
