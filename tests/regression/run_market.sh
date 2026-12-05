#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."

project="tz-market-test-$$"
net="${MARKET_API_NETWORK:-$project-api}"
pg="$project-pg"
python_bin=${PYTHON_BIN:-python3}
fixture=$(mktemp -d)
image="${MARKET_SERVICE_IMAGE:-$project-market:local}"

export MARKET_API_NETWORK="$net"
export MARKET_SERVICE_IMAGE="$image"
export MARKET_POSTGRES_HOST="$pg"
export TZAGENT_MARKET_POSTGRES_PASSWORD_FILE="$fixture/market.password"
export MARKET_INTERNAL_TOKEN_FILE="$fixture/internal.token"

printf '%s\n' "isolated-market-fixture" >"$TZAGENT_MARKET_POSTGRES_PASSWORD_FILE"
printf '%s\n' "isolated-market-token" >"$MARKET_INTERNAL_TOKEN_FILE"
chmod 644 "$TZAGENT_MARKET_POSTGRES_PASSWORD_FILE" "$MARKET_INTERNAL_TOKEN_FILE"
fixture_token=$(cat "$MARKET_INTERNAL_TOKEN_FILE")
auth_header="Authorization: Bearer ${fixture_token}"

compose=(docker compose -p "$project" -f compose.market.yml)

cleanup() {
  "${compose[@]}" down --volumes >/dev/null 2>&1 || true
  docker rm -f "$pg" >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
  rm -rf -- "$fixture"
}
trap cleanup EXIT

if [[ -z "${MARKET_SERVICE_IMAGE_PREBUILT:-}" ]]; then
  docker build -q -t "$image" -f collector/Dockerfile . >/dev/null
fi

"${compose[@]}" config --quiet
docker network create "$net" >/dev/null
docker run --rm -d --network "$net" --network-alias "$pg" --name "$pg" \
  -e POSTGRES_DB=tzagent -e POSTGRES_PASSWORD=fixture postgres:16-alpine >/dev/null
until docker exec "$pg" pg_isready -h 127.0.0.1 -U postgres -d tzagent >/dev/null 2>&1; do
  sleep 1
done

docker exec -i -e MARKET_DB_PASSWORD="isolated-market-fixture" "$pg" \
  psql -v ON_ERROR_STOP=1 -U postgres -d tzagent <deploy/market-postgres-role.sql >/dev/null

"${compose[@]}" up -d --wait --wait-timeout 60

docker exec "${project}-market-service-1" python -c \
  'from urllib.request import urlopen; urlopen("http://127.0.0.1:8100/health", timeout=2).close()'

# Seed deterministic observations into the isolated PostgreSQL market schema and Redis cache.
docker run --rm --network "$net" \
  -e PYTHONPATH=/app:/app/backend \
  -e TZAGENT_POSTGRES_HOST="$pg" \
  -e TZAGENT_MARKET_POSTGRES_PASSWORD_FILE=/fixture/market.password \
  -e MARKET_DATABASE_SCHEMA=market \
  -e MARKET_REDIS_URL="redis://${project}-market-cache-1:6379/0" \
  -v "$PWD/tests/regression:/tests:ro" \
  -v "$fixture:/fixture" \
  "$image" python /tests/seed_market_candidate.py

ip=$(docker inspect "${project}-market-service-1" --format "{{(index .NetworkSettings.Networks \"$net\").IPAddress}}")
base="http://$ip:8100"
export NO_PROXY="${NO_PROXY:-},$ip" no_proxy="${no_proxy:-},$ip"

# Verify auth enforcement and seeded internal-v1 query response.
test "$(curl -s -o /dev/null -w '%{http_code}' -X POST "$base/internal/v1/quotes/batch" \
  -H 'Content-Type: application/json' -d '{"codes":["sh600036"]}')" = 401
response=$(curl -fsS -X POST "$base/internal/v1/quotes/batch" \
  -H "$auth_header" \
  -H 'Content-Type: application/json' \
  -d '{"codes":["600036.SH","600000"],"scope":"portfolio"}')
printf '%s\n' "$response" | "$python_bin" -c \
  'import json,sys; j=json.load(sys.stdin); assert j["items"]["sh600036"]["status"] == "recent"; assert j["items"]["sh600036"]["quote"]["price"] == "12"'

# Verify Redis cache population and PostgreSQL fallback when market-cache stops.
"${compose[@]}" stop market-cache >/dev/null
fallback=$(curl -fsS -X POST "$base/internal/v1/quotes/batch" \
  -H "$auth_header" \
  -H 'Content-Type: application/json' \
  -d '{"codes":["sh600036"],"scope":"portfolio"}')
printf '%s\n' "$fallback" | "$python_bin" -c \
  'import json,sys; j=json.load(sys.stdin); assert j["items"]["sh600036"]["status"] == "recent"'
"${compose[@]}" start market-cache >/dev/null

# Run internal-v1 contract and end-to-end backend integration against the live market stack.
PYTHONPATH=backend:. MARKET_SERVICE_URL="$base" MARKET_INTERNAL_TOKEN="$fixture_token" \
  "$python_bin" tests/regression/market_batch_contract.py
PYTHONPATH=backend:. MARKET_SERVICE_URL="$base" MARKET_INTERNAL_TOKEN="$fixture_token" \
  "$python_bin" tests/regression/market_candidate_e2e.py

echo "PASS v32 compose.market.yml auth, internal-v1 query, PostgreSQL fallback, and backend e2e"
