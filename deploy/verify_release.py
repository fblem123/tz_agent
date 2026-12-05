"""Verify the public frontend, retained assets, and API access after cutover."""
import gzip
import os
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

from publish_assets import asset_names

WORKSPACE_ROUTES = {
    "/health": {"get"},
    "/ready": {"get"},
    "/api/access": {"get"},
    "/api/logout": {"post"},
    "/api/portfolio": {"get", "post"},
    "/api/portfolio/{holding_id}": {"put", "delete"},
    "/api/portfolio/demo": {"post"},
    "/api/portfolio/import": {"post"},
    "/api/portfolio/export/csv": {"get"},
    "/api/watchlist": {"get", "post"},
    "/api/watchlist/{item_id}": {"delete"},
    "/api/watchlist/search": {"get"},
    "/api/watchlist/fund/{code}/analysis": {"get"},
    "/api/watchlist/stock/{code}/analysis": {"get"},
    "/api/market/indices": {"get"},
    "/api/market/stock/{code}": {"get"},
    "/api/market/fund/{code}": {"get"},
    "/api/strategy/daily": {"get"},
    "/api/strategy/algorithms": {"get"},
    "/api/strategy/screen": {"get"},
    "/api/strategy/presets": {"get", "post"},
    "/api/strategy/presets/{preset_id}": {"delete"},
    "/api/transactions": {"get", "post"},
    "/api/transactions/{tid}": {"put", "delete"},
    "/api/transactions/import": {"post"},
    "/api/transactions/{tid}/sync": {"post"},
    "/api/assistant/status": {"get"},
    "/api/assistant/documents": {"get", "post"},
    "/api/assistant/documents/{document_id}": {"get", "put", "delete"},
    "/api/assistant/conversations": {"get"},
    "/api/assistant/conversations/{conversation_id}": {"get"},
    "/api/assistant/session": {"post"},
    "/api/assistant/query": {"post"},
    "/api/mcp/token": {"post"},
    "/mcp/portfolio": {"get"},
}


def check_contract(paths):
    missing = sorted(f"{method.upper()} {path}" for path, methods in WORKSPACE_ROUTES.items()
                     for method in methods - paths.get(path, {}).keys())
    if missing:
        raise RuntimeError("Missing workspace API routes: " + ", ".join(missing))


def check(base, path, method="GET", accept_encoding="identity", data=None):
    headers = {"Cache-Control": "no-cache", "Accept-Encoding": accept_encoding}
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = Request(base + path, method=method, headers=headers, data=data)
    try:
        response = urlopen(request, timeout=8)
    except HTTPError as error:
        response = error
    with response:
        return response.status, response.headers, response.read()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def main():
    paused = os.getenv("TZAGENT_VERIFY_WRITE_PAUSED") == "true"
    base, release, previous_file, cover_file, workspace_file, assets_dir = sys.argv[1:]
    previous = asset_names(Path(previous_file).read_text())
    current = set()
    for path, file in (("/", cover_file), ("/portfolio-assistant", workspace_file)):
        expected = asset_names(Path(file).read_text())
        current.update(expected)
        status, headers, body = check(base, path)
        assert status == 200 and headers["X-Tzagent-Release"] == release, (path, status)
        assert headers["Cache-Control"] == "no-store" and asset_names(body.decode()) == expected, path
        assert ("让投资账本".encode() in body) == (path == "/"), path
    status, headers, body = check(base, "/", accept_encoding="gzip")
    assert status == 200 and headers["Content-Encoding"] == "gzip"
    assert "让投资账本".encode() in gzip.decompress(body)
    for name in previous | current:
        status, headers, body = check(base, "/assets/" + name)
        assert status == 200 and body and headers.get_content_type() != "text/html", name
    for asset in Path(assets_dir).iterdir():
        if asset.is_file() and asset.name not in current:
            status, headers, _ = check(base, "/assets/" + asset.name, "HEAD")
            assert status == 200 and headers.get_content_type() != "text/html", asset.name
    try:
        with build_opener(NoRedirect()).open(base + "/refresh", timeout=8):
            raise AssertionError("Refresh endpoint did not redirect")
    except HTTPError as response:
        with response:
            assert response.code == 303 and response.headers["Location"] == f"/portfolio?release={release}"
            assert response.headers["Clear-Site-Data"] == '"cache"'
    status, headers, body = check(base, "/assets/index-DIkG2vYq.js")
    assert status == 200 and headers["Cache-Control"] == "no-store" and b"location.replace('/refresh')" in body
    for path, method in (("/api/access", "GET"), ("/api/portfolio", "GET"), ("/api/transactions", "POST")):
        status, headers, _ = check(base, path, method)
        assert status == (503 if paused and method == "POST" else 403) and "WWW-Authenticate" not in headers, path
        assert headers["X-Tzagent-Release"] == release, path
        if path == "/api/portfolio":
            assert headers["Clear-Site-Data"] == '"cache"', path
    status, headers, _ = check(base, "/login")
    assert status == (503 if paused else 401)
    if not paused:
        assert "Basic" in headers["WWW-Authenticate"]
    status, _, _ = check(base, "/ready")
    assert status == 403
    status, _, _ = check(base, "/internal/workspace-login")
    assert status == 404
    for path in ("/login/register/code", "/login/reset/code", "/login/reset"):
        status, headers, _ = check(base, path, "POST", data=b"{}")
        assert status == (503 if paused else 422), path
        if not paused:
            assert headers["Cache-Control"] == "no-store", path
    status, _, _ = check(base, "/mcp/portfolio?operation=top_weights")
    assert status == 401
    print(f"Verified {len(current)} current and {len(previous)} previous asset references, public navigation, and private APIs.")


if __name__ == "__main__":
    main()
