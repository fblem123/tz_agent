#!/usr/bin/env bash
# Build one Git revision and switch both public routes with a single Caddy reload.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."

if [[ $# != 1 || ! -r $1 ]]; then
  echo "Usage: $0 /private/path/backend.env" >&2
  exit 2
fi
if [[ -n $(git status --porcelain) ]]; then
  echo "Commit the release changes before deploying." >&2
  exit 1
fi
backend_env=$(realpath "$1")
gateway=tz_agent-gateway-1
network=tz_agent_default
config=/opt/projects/tz_agent/Caddyfile
domain=https://agentzc.online
release_root=/etc/tzagent/releases
mkdir -p "$release_root"
exec 9>"$release_root/release.lock"
flock -n 9 || { echo "Another release is active." >&2; exit 1; }

# Count successful releases, including retired versions whose images were removed.
shopt -s nullglob
completed=("$release_root"/*/active)
shopt -u nullglob
image_version="v$((${#completed[@]} + 1))"
revision=$(git rev-parse --verify HEAD)
api_image=${TZAGENT_API_IMAGE:-"tzagent-api:$image_version"}
api_image_owned=0
web_image="tzagent-web:$image_version"
for image in "$web_image"; do
  if docker image inspect "$image" >/dev/null 2>&1; then
    echo "Release image already exists: $image" >&2
    exit 1
  fi
done
if [[ -n ${TZAGENT_API_IMAGE:-} ]]; then
  if [[ -z ${TZAGENT_API_IMAGE_DIGEST:-} ]]; then
    echo "Set TZAGENT_API_IMAGE_DIGEST when selecting a pinned API image." >&2
    exit 1
  fi
  if ! docker image inspect "$api_image" >/dev/null 2>&1; then
    echo "Pinned API image is not present locally: $api_image" >&2
    exit 1
  fi
  api_image_id=$(docker image inspect "$api_image" --format '{{.Id}}')
  if [[ $api_image_id != "$TZAGENT_API_IMAGE_DIGEST" ]]; then
    echo "Pinned API image digest does not match $TZAGENT_API_IMAGE_DIGEST." >&2
    exit 1
  fi
  api_revision=$(docker image inspect "$api_image" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')
  if [[ $api_revision != "$revision" ]]; then
    echo "Pinned API image revision does not match source revision $revision." >&2
    exit 1
  fi
else
  if docker image inspect "$api_image" >/dev/null 2>&1; then
    echo "Release image already exists: $api_image" >&2
    exit 1
  fi
  api_image_owned=1
fi

id="${revision:0:10}-$(date -u +%Y%m%dT%H%M%SZ)"
release="$release_root/$id"
api="tzagent-api-$id"
web="tzagent-web-$id"
mkdir "$release"
scratch=$(mktemp -d)
switched=0
published=0

cleanup() {
  local status=$?
  if (( status != 0 && switched && ! published )); then
    if ! (
      cat "$release/Caddyfile.before" > "$config" &&
        docker exec "$gateway" caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
    ) >"$release/rollback.log" 2>&1; then
      published=1
      echo "Automatic rollback failed. Candidate services remain running. See $release/rollback.log." >&2
    fi
  fi
  if (( ! published )); then
    docker rm -f "$web" "$api" >/dev/null 2>&1 || true
    docker image rm "$web_image" >/dev/null 2>&1 || true
    if (( api_image_owned )); then
      docker image rm "$api_image" >/dev/null 2>&1 || true
    fi
  fi
  rm -rf -- "$scratch"
}
trap cleanup EXIT

git archive "$revision" | tar -x -C "$scratch"
printf '%s\n' "$revision" > "$release/revision"
cp -p -- "$config" "$release/Caddyfile.before"
cp "$scratch/deploy/frontend-static.conf" "$release/frontend.conf"
if (( api_image_owned )); then
  docker build --label "org.opencontainers.image.revision=$revision" -t "$api_image" "$scratch/backend" >"$release/api-build.log" 2>&1 &
  api_build=$!
else
  printf 'Using pinned API image %s\n' "$api_image" >"$release/api-build.log"
  api_build=
fi
docker build --label "org.opencontainers.image.revision=$revision" -t "$web_image" "$scratch/frontend" >"$release/web-build.log" 2>&1 &
web_build=$!
build_failed=0
if [[ -n $api_build ]]; then
  wait "$api_build" || build_failed=1
fi
wait "$web_build" || build_failed=1
if (( build_failed )); then
  echo "Build failed. See $release/{api,web}-build.log." >&2
  exit 1
fi

asset_volume=$(docker inspect "$gateway" --format '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Source}}{{end}}{{end}}')
test -n "$asset_volume"
auth_env="$release_root/workspace-session.env"
python3 "$scratch/deploy/workspace_auth.py" "$auth_env" "$asset_volume/tzagent-workspace-auth.caddy"
reserved_users=$(awk 'NF && $1 !~ /^#/ {print $1}' /etc/tzagent/caddy-users | paste -sd, -)

api_networks=(--network "$network")
if [[ -n ${TZAGENT_MARKET_NETWORK:-} ]]; then
  docker network inspect "$TZAGENT_MARKET_NETWORK" >/dev/null
  api_networks+=(--network "$TZAGENT_MARKET_NETWORK")
fi

docker run -d --name "$api" --restart unless-stopped "${api_networks[@]}" --cpus 0.45 --memory 384m \
  --health-cmd 'curl -fsS http://127.0.0.1:8000/ready' --health-interval 30s --health-timeout 4s --health-retries 3 \
  --env-file "$backend_env" --env-file "$auth_env" -e "WORKSPACE_ISOLATION=${WORKSPACE_ISOLATION:-false}" \
  -e "WORKSPACE_RESERVED_USERS=$reserved_users" \
  --mount 'type=volume,source=tzagent_current_backend_data,target=/app/data' "$api_image" >/dev/null
docker run -d --name "$web" --restart unless-stopped --network "$network" --cpus 0.10 --memory 48m \
  --mount "type=bind,source=$release/frontend.conf,target=/etc/nginx/conf.d/default.conf,readonly" "$web_image" >/dev/null
ip() {
  docker inspect "$1" --format '{{(index .NetworkSettings.Networks "tz_agent_default").IPAddress}}'
}
api_url="http://$(ip "$api"):8000"
web_url="http://$(ip "$web")"
for attempt in {1..30}; do
  if curl -fsS --max-time 2 "$api_url/ready" >"$scratch/ready.json" &&
    curl -fsS --max-time 2 "$web_url/portfolio-assistant" >"$scratch/new.html"; then
    break
  fi
  sleep 1
done
curl -fsS --max-time 5 "$api_url/ready" >"$scratch/ready.json"
docker exec -i "$api" python - <<'PYMARKET'
import os
from urllib.request import urlopen

if url := os.getenv("MARKET_SERVICE_URL"):
    with urlopen(url.rstrip("/") + "/health", timeout=5) as response:
        assert response.status == 200
PYMARKET
curl -fsS --max-time 5 "$api_url/openapi.json" >"$scratch/openapi.json"
curl -fsS --max-time 5 "$web_url/portfolio-assistant" >"$scratch/new.html"
curl -fsS --max-time 5 "$web_url/" >"$scratch/new-cover.html"
curl -fsS --max-time 5 "$domain/" >"$scratch/previous.html"
curl -fsS --max-time 5 "$domain/portfolio-assistant" >>"$scratch/previous.html"
cat "$scratch/new-cover.html" "$scratch/new.html" >"$scratch/new-entries.html"

# Serve the assets referenced by both old and new HTML before changing either route.
asset_root="$asset_volume/tzagent-release-assets"
install -d -m 0755 "$asset_root" "$asset_root/assets"
mkdir "$scratch/assets"
docker cp "$web:/usr/share/nginx/html/assets/." "$scratch/assets"
python3 "$scratch/deploy/publish_assets.py" "$domain" "$asset_root" "$scratch/assets" "$scratch/previous.html" "$scratch/new-entries.html"
python3 - "$scratch" <<'PY'
import json
import sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root / "deploy"))
from verify_release import check_contract

assert json.loads((root / "ready.json").read_text()) == {"status": "ready", "database": "ok"}
paths = json.loads((root / "openapi.json").read_text())["paths"]
check_contract(paths)
assert "让投资账本" in (root / "new-cover.html").read_text()
assert "让投资账本" not in (root / "new.html").read_text()
assert any("AI小助手".encode() in asset.read_bytes() for asset in (root / "assets").glob("*.js"))
PY

python3 - "$scratch/deploy/Caddyfile" "$release/Caddyfile.next" "$id" "$api" "$web" <<'PY'
import sys
from pathlib import Path
source, target, release, api, web = sys.argv[1:]
config = Path(source).read_text()
for key, value in {
    "{$TZAGENT_RELEASE:local}": release,
    "{$TZAGENT_API_UPSTREAM:backend:8000}": f"{api}:8000",
    "{$TZAGENT_WEB_UPSTREAM:frontend:80}": f"{web}:80",
}.items():
    assert key in config, key
    config = config.replace(key, value)
Path(target).write_text(config)
PY
gateway_config="$release/Caddyfile.next"
if [[ -n ${TZAGENT_WRITE_PAUSE_FILE:-} ]]; then
  gateway_config="$release/Caddyfile.paused"
  python3 - "$release/Caddyfile.next" "$TZAGENT_WRITE_PAUSE_FILE" "$gateway_config" <<'PYPAUSE'
from pathlib import Path
import sys
source, pause, target = map(Path, sys.argv[1:])
config = source.read_text()
anchor = "        @internal path"
assert config.count(anchor) == 1
target.write_text(config.replace(anchor, pause.read_text() + "\n" + anchor, 1))
PYPAUSE
fi
docker exec -i "$gateway" caddy validate --config - --adapter caddyfile <"$gateway_config" >"$release/caddy-validate.log" 2>&1
cmp -s "$config" "$release/Caddyfile.before" || { echo "Gateway configuration changed during release." >&2; exit 1; }
switched=1
cat "$gateway_config" >"$config"
docker exec "$gateway" caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile >"$release/caddy-reload.log" 2>&1
if [[ -n ${TZAGENT_WRITE_PAUSE_FILE:-} ]]; then
  TZAGENT_VERIFY_WRITE_PAUSED=true python3 "$scratch/deploy/verify_release.py" "$domain" "$id" "$scratch/previous.html" "$scratch/new-cover.html" "$scratch/new.html" "$scratch/assets"
  docker exec -i "$gateway" caddy validate --config - --adapter caddyfile <"$release/Caddyfile.next" >>"$release/caddy-validate.log" 2>&1
  cat "$release/Caddyfile.next" >"$config"
  docker exec "$gateway" caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile >>"$release/caddy-reload.log" 2>&1
fi
python3 "$scratch/deploy/verify_release.py" "$domain" "$id" "$scratch/previous.html" "$scratch/new-cover.html" "$scratch/new.html" "$scratch/assets"
printf '%s\n' "$image_version" > "$release/image-version"
printf '%s\n' "$id" > "$release/active"
published=1

# Keep old containers available for manual rollback without keeping their database pools open.
running=$(docker ps --filter "network=$network" --format '{{.Names}}')
retired=()
while IFS= read -r name; do
  if [[ $name =~ ^tzagent-(api|web)-[0-9a-f]{10}-[0-9]{8}T[0-9]{6}Z$ && $name != "$api" && $name != "$web" ]]; then
    retired+=("$name")
  fi
done <<< "$running"
if (( ${#retired[@]} )); then
  if ! docker stop "${retired[@]}" >"$release/retired-containers.log" 2>&1; then
    echo "Release $id is live, but some old containers could not be stopped. See $release/retired-containers.log." >&2
    exit 1
  fi
fi
printf 'Released %s (%s). Previous upstreams stopped and retained for rollback. Release files: %s\n' "$id" "$image_version" "$release"
