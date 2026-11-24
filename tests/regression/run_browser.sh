#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
net="tz-reg-ui-$$"
api="tz-reg-ui-api-$$"
web="tz-reg-ui-web-$$"
trap 'docker stop "$web" "$api" >/dev/null 2>&1 || true; docker network rm "$net" >/dev/null 2>&1 || true' EXIT
docker build -q -t tz-regression-api backend
docker build -q -t tz-regression-web frontend
docker network create "$net" >/dev/null
docker run --rm -d --network "$net" --network-alias backend --name "$api" \
  -e DATABASE_URL=sqlite:////tmp/regression.db tz-regression-api >/dev/null
docker run --rm -d --network "$net" --name "$web" tz-regression-web >/dev/null
docker run --rm --network "$net" -e REG_BROWSER_URL="http://$web" \
  -v "$PWD/tests/regression:/tests:ro" mcr.microsoft.com/playwright/python:v1.56.0-noble \
  sh -c 'pip install -q --disable-pip-version-check playwright==1.56.0 && python /tests/browser.py'
