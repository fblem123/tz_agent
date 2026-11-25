#!/usr/bin/env bash
# Disposable fixtures, bound to loopback. Never point this suite at a deployed database.
set -euo pipefail
cd "$(dirname "$0")/../.."
export PYTHONPATH="$PWD/backend"
# Eliminate inherited deployment settings before any Python process imports the app.
while IFS= read -r name; do
  case "$name" in
    AI_*|RAG_*|REPORT_*|OBS_*|MODEL_*|LANGFUSE_*|DATABASE_URL) unset "$name" ;;
  esac
done < <(compgen -e)
python_bin=${PYTHON_BIN:-python3}
pg="tz-reg-pg-$$"
redis="tz-reg-redis-$$"
logs=${TEST_LOG_DIR:-$(mktemp -d)}
mkdir -p "$logs"
trap 'docker stop "$pg" "$redis" >/dev/null 2>&1 || true' EXIT
docker run --rm -d --name "$pg" -p 127.0.0.1::5432 -e POSTGRES_PASSWORD=obs-fixture pgvector/pgvector:0.8.2-pg16 >/dev/null
docker run --rm -d --name "$redis" -p 127.0.0.1::6379 redis:7-alpine >/dev/null
for attempt in {1..60}; do
  if docker exec "$pg" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; then break; fi
  sleep .25
done
for db in verify_pdf text_retest report_observability telemetry_final; do
  docker exec "$pg" createdb -U postgres "$db"
done
export TEST_PG_PORT=$(docker port "$pg" 5432 | awk -F: '{print $NF}')
export PG_TEST_PORT=$TEST_PG_PORT OBS_TEST_PG=$TEST_PG_PORT
export REDIS_TEST_PORT=$(docker port "$redis" 6379 | awk -F: '{print $NF}')
export OBS_TEST_REDIS=$REDIS_TEST_PORT

suites=(core asset_audit assistant assistant_disconnect pdf_rag text_rag report_agent telemetry)
pids=()
for suite in "${suites[@]}"; do
  "$python_bin" "tests/regression/$suite.py" >"$logs/$suite.log" 2>&1 &
  pids+=("$!")
done
failed=0
if bash tests/regression/backup.sh "$pg" "$python_bin" >"$logs/backup.log" 2>&1; then
  printf "PASS backup\n"
else
  printf "FAIL backup\n"
  tail -20 "$logs/backup.log"
  failed=1
fi
for i in "${!suites[@]}"; do
  if wait "${pids[$i]}"; then
    printf 'PASS %s\n' "${suites[$i]}"
  else
    printf 'FAIL %s\n' "${suites[$i]}"
    tail -20 "$logs/${suites[$i]}.log"
    failed=1
  fi
done
printf 'Logs %s\n' "$logs"
exit "$failed"
