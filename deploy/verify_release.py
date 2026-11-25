"""Verify the public frontend, retained assets, and API access after cutover."""
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from publish_assets import asset_names


def check(base, path, method="GET"):
    request = Request(base + path, method=method, headers={"Cache-Control": "no-cache"})
    try:
        response = urlopen(request, timeout=8)
    except HTTPError as error:
        response = error
    with response:
        return response.status, response.headers, response.read()


def main():
    base, release, previous_file, current_file = sys.argv[1:]
    previous = asset_names(Path(previous_file).read_text())
    current = asset_names(Path(current_file).read_text())
    for path in ("/", "/portfolio-assistant"):
        status, headers, body = check(base, path)
        assert status == 200 and headers["X-Tzagent-Release"] == release, (path, status)
        assert headers["Cache-Control"] == "no-store" and asset_names(body.decode()) == current, path
    for name in previous | current:
        status, headers, body = check(base, "/assets/" + name)
        assert status == 200 and body and headers.get_content_type() != "text/html", name
    for path, method in (("/api/access", "GET"), ("/api/portfolio", "GET"), ("/api/transactions", "POST")):
        status, headers, _ = check(base, path, method)
        assert status == 403 and "WWW-Authenticate" not in headers, path
        assert headers["X-Tzagent-Release"] == release, path
    status, headers, _ = check(base, "/login")
    assert status == 401 and "Basic" in headers["WWW-Authenticate"]
    status, _, _ = check(base, "/internal/workspace-login")
    assert status == 404
    print(f"Verified {len(current)} current and {len(previous)} previous asset references, public navigation, and private APIs.")


if __name__ == "__main__":
    main()
