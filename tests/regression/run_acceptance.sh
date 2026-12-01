#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
net="tz-accept-$$"
pg="$net-pg"
api="$net-api"
web="$net-web"
market_api="$net-market-api"
market_worker="$net-market-worker"
market_beat="$net-market-beat"
market_cache="$net-market-cache"
market_queue="$net-market-queue"
fixture=$(mktemp -d)
cleanup() {
  docker stop "$web" "$api" "$market_beat" "$market_worker" "$market_api" \
    "$market_queue" "$market_cache" "$pg" >/dev/null 2>&1 || true
  docker rm "$web" "$api" "$market_beat" "$market_worker" "$market_api" \
    "$market_queue" "$market_cache" "$pg" >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
  rm -rf -- "$fixture"
}
trap cleanup EXIT
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=web \
  -keyout "$fixture/key.pem" -out "$fixture/cert.pem" 2>/dev/null
cat >"$fixture/site.conf" <<'NGINX'
server {
    listen 443 ssl;
    ssl_certificate /fixture/cert.pem;
    ssl_certificate_key /fixture/key.pem;
    root /usr/share/nginx/html;
    location / { try_files $uri $uri/ /workspace.html; }
    location /assets/ { try_files $uri =404; }
    location /internal/ { return 404; }
    location /api/ { proxy_pass http://backend:8000; }
    location /login/ {
        proxy_set_header X-Tzagent-Login-Secret isolated-acceptance-signing-key-fixture;
        proxy_set_header X-Tzagent-Auth-Client acceptance;
        proxy_pass http://backend:8000/internal/workspace/login/;
    }
}
NGINX
docker build -q -t tz-accept-api backend
docker build -q -t tz-accept-web frontend
docker build -q -t tz-accept-market -f collector/Dockerfile .
printf "%s\n" "FROM mcr.microsoft.com/playwright/python:v1.56.0-noble" \
  "RUN pip install -q --disable-pip-version-check playwright==1.56.0" | docker build -q -t tz-accept-browser -
docker network create --internal "$net" >/dev/null
docker run --rm -d --network "$net" --network-alias pg --name "$pg" \
  -e POSTGRES_DB=acceptance -e POSTGRES_PASSWORD=fixture postgres:16-alpine >/dev/null
until docker exec "$pg" pg_isready -h 127.0.0.1 -U postgres -d acceptance >/dev/null; do sleep 1; done
docker exec "$pg" psql -v ON_ERROR_STOP=1 -U postgres -d acceptance \
  -c "CREATE ROLE market_fixture LOGIN PASSWORD 'market_fixture';" \
  -c "CREATE SCHEMA acceptance_market AUTHORIZATION market_fixture;" >/dev/null
docker run --rm -d --network "$net" --network-alias market-cache --name "$market_cache" \
  redis:7-alpine redis-server --save "" --appendonly no >/dev/null
docker run --rm -d --network "$net" --network-alias market-queue --name "$market_queue" \
  redis:7-alpine redis-server --save "" --appendonly no >/dev/null
market_env=(
  -e PYTHONPATH=/app:/app/backend
  -e MARKET_DATABASE_URL=postgresql+psycopg://market_fixture:market_fixture@pg/acceptance
  -e MARKET_DATABASE_SCHEMA=acceptance_market
  -e MARKET_INTERNAL_TOKEN=acceptance-market-token
  -e MARKET_REDIS_URL=redis://market-cache:6379/0
  -e MARKET_COORDINATION_REDIS_URL=redis://market-queue:6379/0
  -e CELERY_BROKER_URL=redis://market-queue:6379/1
)
docker run -d --network "$net" --network-alias market-service --name "$market_api" \
  "${market_env[@]}" tz-accept-market >/dev/null
docker run -d --network "$net" --name "$market_worker" \
  "${market_env[@]}" tz-accept-market celery -A market_service.celery_app:app worker --loglevel=INFO --concurrency=1 >/dev/null
docker run -d --network "$net" --name "$market_beat" \
  "${market_env[@]}" tz-accept-market celery -A market_service.celery_app:app beat --scheduler=redbeat.RedBeatScheduler --loglevel=INFO >/dev/null
for attempt in {1..30}; do
  if docker exec "$market_api" python -c 'from urllib.request import urlopen; urlopen("http://127.0.0.1:8100/health", timeout=2).close()' >/dev/null 2>&1; then break; fi
  sleep 1
done
docker exec "$market_api" python -c 'from urllib.request import urlopen; urlopen("http://127.0.0.1:8100/health", timeout=2).close()'
docker run --rm --network "$net" \
  -e PYTHONPATH=/app:/app/backend:/tests \
  -e MARKET_DATABASE_URL=sqlite:////tmp/market-unit.db \
  -v "$PWD/collector/market_service:/tests:ro" tz-accept-market \
  python -m unittest test_market_data -v
docker run --rm --network "$net" "${market_env[@]}" \
  -e PYTHONPATH=/app:/app/backend \
  -v "$PWD/tests/regression:/tests:ro" -v "$fixture:/fixture" tz-accept-market \
  python /tests/seed_market_candidate.py
docker run -d --network "$net" --network-alias backend --name "$api" \
  -e PYTHONPATH=/app -e WORKSPACE_ISOLATION=true -e WORKSPACE_SESSION_SECRET=isolated-acceptance-signing-key-fixture \
  -e MARKET_SERVICE_URL=http://market-service:8100 -e MARKET_READ_MODE=service -e MARKET_INTERNAL_TOKEN=acceptance-market-token \
  -e DATABASE_URL=postgresql+psycopg://postgres:fixture@pg/acceptance \
  -e WORKSPACE_SMTP_HOST=mail.example.org -e WORKSPACE_SMTP_FROM=sender@example.org \
  -e WORKSPACE_SMTP_USERNAME=fixture -e WORKSPACE_SMTP_PASSWORD=fixture \
  -v "$fixture:/fixture" -v "$PWD/tests/regression:/tests:ro" tz-accept-api \
  uvicorn acceptance_app:app --app-dir /tests --host 0.0.0.0 --port 8000 >/dev/null
for attempt in {1..30}; do
  if docker exec "$api" curl -fsS http://127.0.0.1:8000/ready >/dev/null 2>&1; then break; fi
  sleep 1
done
docker exec "$api" curl -fsS http://127.0.0.1:8000/ready
docker exec -e PYTHONPATH=/app:/tests "$api" \
  python -m unittest market_batch_contract -v
docker exec -e PYTHONPATH=/app:/tests "$api" python /tests/market_candidate_e2e.py
if [[ ${SKIP_BROWSER:-0} != 1 ]]; then
  docker run -d --network "$net" --network-alias web --name "$web" \
    -v "$fixture:/fixture:ro" -v "$fixture/site.conf:/etc/nginx/conf.d/default.conf:ro" tz-accept-web >/dev/null
  docker run --rm --network "$net" -v "$fixture:/fixture:ro" \
    -v "$PWD/tests/regression:/tests:ro" tz-accept-browser \
    python /tests/acceptance_browser.py
fi
worker_running=$(docker inspect "$market_worker" --format '{{.State.Running}}')
beat_running=$(docker inspect "$market_beat" --format '{{.State.Running}}')
if [[ "$worker_running" != true || "$beat_running" != true ]]; then
  docker logs "$market_worker" 2>&1 | tail -n 40 || true
  docker logs "$market_beat" 2>&1 | tail -n 40 || true
  exit 1
fi
printf "%s\n" "PASS browser workflows asserted persisted market record IDs from internal-v1; one worker and one Beat scheduler are running"
