#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."

legacy=tz_agent-frontend-1
redirect=tzagent-canonical-redirect
gateway=tz_agent-gateway-1
config=/etc/tzagent/legacy-redirect.Caddyfile
if curl -fsS --max-time 8 https://tzagent.online/portfolio-assistant >/dev/null; then
  docker exec -i "$gateway" caddy validate --config - --adapter caddyfile < deploy/legacy-redirect.Caddyfile >/dev/null 2>&1
else
  echo "Canonical workspace unavailable." >&2
  exit 1
fi

install -m 0600 deploy/legacy-redirect.Caddyfile "$config"
if docker container inspect "$redirect" >/dev/null 2>&1; then
  docker start "$redirect" >/dev/null
else
  docker stop "$legacy" >/dev/null
  if ! docker run -d --name "$redirect" --restart unless-stopped -p 127.0.0.1:3000:3000 \
    --mount "type=bind,source=$config,target=/etc/caddy/Caddyfile,readonly" caddy:2-alpine >/dev/null; then
    docker rm -f "$redirect" >/dev/null 2>&1 || true
    docker start "$legacy" >/dev/null
    exit 1
  fi
fi

for attempt in {1..10}; do
  result=$(curl -sS --max-time 2 -o /dev/null -w '%{http_code} %{redirect_url}' http://127.0.0.1:3000/portfolio-assistant 2>/dev/null || true)
  if [[ $result == "308 https://tzagent.online/portfolio-assistant" ]]; then
    result=$(curl -sS --max-time 2 -o /dev/null -w '%{http_code}' http://127.0.0.1:3000/api/portfolio)
    [[ $result == 410 ]] && exit 0
  fi
  sleep 1
done
echo "Legacy redirect failed its smoke checks." >&2
docker rm -f "$redirect" >/dev/null
docker start "$legacy" >/dev/null
exit 1
