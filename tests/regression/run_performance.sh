#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
stack="tz-perf-$$"
pg="$stack-pg"
api="$stack-api"
gateway="$stack-gw"
fixture=$(mktemp -d)
cleanup() {
  if [[ -n ${sampler:-} ]]; then kill "$sampler" 2>/dev/null || true; fi
  docker stop "$gateway" "$api" "$pg" >/dev/null 2>&1 || true
  docker network rm "$stack" >/dev/null 2>&1 || true
  rm -rf -- "$fixture"
}
trap cleanup EXIT
cat >"$fixture/Caddyfile" <<'CADDY'
{
    admin off
}
:8080 {
    @fixture {
        path /fixture/login
        method POST
    }
    handle @fixture {
        rewrite * /internal/workspace-login
        reverse_proxy backend:8000 {
            header_up X-Tzagent-Login-Secret isolated-performance-signing-key-fixture
            header_up X-Tzagent-Workspace-User {http.request.header.X-Fixture-User}
        }
    }
    handle /api/* {
        route {
            header Cache-Control "no-store"
            forward_auth backend:8000 {
                uri /internal/workspace-auth
            }
            request_body {
                max_size 11MB
            }
            reverse_proxy backend:8000 {
                header_up -Authorization
            }
        }
    }
    handle {
        respond 404
    }
}
CADDY
docker build -q -t tz-perf-api backend >&2
docker network create --internal "$stack" >/dev/null
docker run --rm -d --network "$stack" --network-alias pg --name "$pg" \
  --cpus .23 --memory 256m -e POSTGRES_DB=performance -e POSTGRES_PASSWORD=fixture postgres:16-alpine >/dev/null
for attempt in {1..30}; do
  if docker exec "$pg" pg_isready -h 127.0.0.1 -U postgres -d performance >/dev/null; then break; fi
  sleep 1
done
docker run --rm -d --network "$stack" --network-alias backend --name "$api" \
  --cpus .45 --memory 384m -e PYTHONPATH=/app -e WORKSPACE_ISOLATION=true \
  -e WORKSPACE_SESSION_SECRET=isolated-performance-signing-key-fixture \
  -e DATABASE_URL=postgresql+psycopg://postgres:fixture@pg/performance \
  -v "$PWD/tests/regression:/tests:ro" tz-perf-api \
  sh -c 'python /tests/perf_app.py && exec uvicorn perf_app:app --app-dir /tests --host 0.0.0.0 --port 8000 --no-access-log' >/dev/null
for attempt in {1..45}; do
  if docker exec "$api" curl -fsS http://127.0.0.1:8000/ready >/dev/null 2>&1; then break; fi
  sleep 1
done
docker exec "$api" curl -fsS http://127.0.0.1:8000/ready >&2
docker run --rm -d --network "$stack" --network-alias gateway --name "$gateway" \
  --cpus .15 --memory 64m -v "$fixture/Caddyfile:/etc/caddy/Caddyfile:ro" caddy:2-alpine >/dev/null
groups=()
for container in "$api" "$pg" "$gateway"; do
  pid=$(docker inspect --format '{{.State.Pid}}' "$container")
  group=$(awk -F: '$1==0 {print $3}' "/proc/$pid/cgroup")
  test -r "/sys/fs/cgroup$group/cpu.stat"
  groups+=("/sys/fs/cgroup$group")
done
python3 -u - "${groups[@]}" >"${PERF_RESOURCE_FILE:-/tmp/tz-perf-resources.csv}" <<'PY' &
import csv
import sys
import time
from pathlib import Path
paths = [Path(path) for path in sys.argv[1:]]
writer = csv.writer(sys.stdout)
writer.writerow(["epoch", "service", "cpu_usec", "throttled", "memory_bytes", "peak_bytes", "oom_kill"])
while True:
    now = time.time()
    for name, path in zip(("api", "postgres", "gateway"), paths):
        cpu = dict(line.split() for line in (path / "cpu.stat").read_text().splitlines())
        events = dict(line.split() for line in (path / "memory.events").read_text().splitlines())
        writer.writerow([now, name, cpu["usage_usec"], cpu["nr_throttled"],
                         (path / "memory.current").read_text().strip(),
                         (path / "memory.peak").read_text().strip(), events["oom_kill"]])
    time.sleep(1)
PY
sampler=$!
docker run --rm --network "$stack" -e PERF_RATES -e PERF_SECONDS \
  -v "$PWD/tests/regression:/tests:ro" tz-perf-api python /tests/perf_client.py
