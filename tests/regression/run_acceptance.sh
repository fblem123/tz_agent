#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
net="tz-accept-$$"
pg="$net-pg"
api="$net-api"
web="$net-web"
fixture=$(mktemp -d)
cleanup() {
  docker stop "$web" "$api" "$pg" >/dev/null 2>&1 || true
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
printf "%s\n" "FROM mcr.microsoft.com/playwright/python:v1.56.0-noble" "RUN pip install -q --disable-pip-version-check playwright==1.56.0" | docker build -q -t tz-accept-browser -
docker network create --internal "$net" >/dev/null
docker run --rm -d --network "$net" --network-alias pg --name "$pg" \
  -e POSTGRES_DB=acceptance -e POSTGRES_PASSWORD=fixture postgres:16-alpine >/dev/null
until docker exec "$pg" pg_isready -h 127.0.0.1 -U postgres -d acceptance >/dev/null; do sleep 1; done
docker run --rm -d --network "$net" --network-alias backend --name "$api" \
  -e PYTHONPATH=/app -e WORKSPACE_ISOLATION=true -e WORKSPACE_SESSION_SECRET=isolated-acceptance-signing-key-fixture \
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
docker run --rm -d --network "$net" --network-alias web --name "$web" \
  -v "$fixture:/fixture:ro" -v "$fixture/site.conf:/etc/nginx/conf.d/default.conf:ro" tz-accept-web >/dev/null
docker run --rm --network "$net" -v "$fixture:/fixture:ro" \
  -v "$PWD/tests/regression:/tests:ro" tz-accept-browser \
  python /tests/acceptance_browser.py
