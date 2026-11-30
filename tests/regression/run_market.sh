#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
export MARKET_DB_PASSWORD=isolated-market-fixture
export MARKET_API_NETWORK="tz-market-test-$$-api"
project="tz-market-test-$$"
fixture="$project-fixture"
python_bin=${PYTHON_BIN:-python3}
compose=(docker compose -p "$project" -f compose.market.yml)
cleanup() {
  docker rm -f "$fixture" >/dev/null 2>&1 || true
  "${compose[@]}" down --volumes >/dev/null 2>&1 || true
}
trap cleanup EXIT
"${compose[@]}" build market
"${compose[@]}" up -d --wait --wait-timeout 45 market-db market-redis
start_fixture() {
  "${compose[@]}" run -d --no-deps --name "$fixture" -e PYTHONPATH=/app -e "MARKET_FIXTURE_FAIL=$1" \
    -v "$PWD/tests/regression:/tests:ro" market uvicorn market_fixture:app \
    --app-dir /tests --host 0.0.0.0 --port 8100 >/dev/null
  ip=$(docker inspect "$fixture" --format "{{(index .NetworkSettings.Networks \"$MARKET_API_NETWORK\").IPAddress}}")
  base="http://$ip:8100"
  export NO_PROXY="${NO_PROXY:-},$ip" no_proxy="${no_proxy:-},$ip"
  for attempt in {1..30}; do
    if curl -fsS --max-time 2 "$base/ready" >/dev/null 2>&1; then break; fi
    sleep 1
  done
  curl -fsS --max-time 2 "$base/ready" >/dev/null || { docker logs --tail 40 "$fixture" >&2; return 1; }
}
start_fixture ""
response=$(curl -fsS "$base/v1/query" -H 'Content-Type: application/json' \
  -d '{"operation":"stocks","keys":["600036.SH","600000"]}')
printf '%s\n' "$response" | "$python_bin" -c 'import json,sys; j=json.load(sys.stdin); assert j["missing"] == ["sh600000"] and not j["stale"]; assert j["records"]["sh600036"]["source"] == "tencent.stock"'
test "$(curl -s -o /dev/null -w '%{http_code}' "$base/v1/query" -H 'Content-Type: application/json' \
  -d '{"operation":"funds","keys":["000001"],"holding_id":1}')" = 422
"${compose[@]}" exec -T market-redis redis-cli EXISTS 'tz:market:v1:stocks:sh600036' | grep -qx 1
PYTHONPATH=backend MARKET_SERVICE_URL="$base" "$python_bin" tests/regression/market_remote.py
docker rm -f "$fixture" >/dev/null
"${compose[@]}" stop market-redis >/dev/null
"${compose[@]}" exec -T market-db psql -U market -d market -v ON_ERROR_STOP=1 -c \
  "UPDATE market_snapshots_v1 SET fetched_at = fetched_at - interval '1 minute' WHERE key = 'stocks:sh600036';" >/dev/null
start_fixture 1
response=$(curl -fsS --max-time 10 "$base/v1/query" -H 'Content-Type: application/json' \
  -d '{"operation":"stocks","keys":["600036","600000"]}')
printf '%s\n' "$response" | "$python_bin" -c 'import json,sys; j=json.load(sys.stdin); assert j["stale"] == ["sh600036"] and j["missing"] == ["sh600000"]; assert j["records"]["sh600036"]["value"]["price"] == 12'
"${compose[@]}" exec -T market-db psql -U market -d market -v ON_ERROR_STOP=1 -c \
  "UPDATE market_snapshots_v1 SET fetched_at = fetched_at - interval '5 days' WHERE key = 'stocks:sh600036';" >/dev/null
response=$(curl -fsS --max-time 10 "$base/v1/query" -H 'Content-Type: application/json' \
  -d '{"operation":"stocks","keys":["600036"]}')
printf '%s\n' "$response" | "$python_bin" -c 'import json,sys; j=json.load(sys.stdin); assert j["missing"] == ["sh600036"] and not j["records"]'
echo 'PASS validation, Redis cache, PostgreSQL restart fallback and expiration'
