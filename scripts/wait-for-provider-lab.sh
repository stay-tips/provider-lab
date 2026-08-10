#!/bin/sh
set -eu

url="${PROVIDER_LAB_HEALTH_URL:-http://127.0.0.1:9091/api/health}"
attempt=0
while [ "$attempt" -lt 30 ]; do
  if curl --fail --silent "$url" >/dev/null; then
    exit 0
  fi
  attempt=$((attempt + 1))
  sleep 1
done
echo "Provider Lab did not become ready at $url" >&2
exit 1

