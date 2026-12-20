#!/usr/bin/env bash
# Register every JSON schema mounted at /schemas as subject <file name without .json>
# (value schema of the matching Kafka topic). Idempotent: re-posting an identical schema
# returns the existing id; a changed schema is rejected by the BACKWARD compatibility check.
set -euo pipefail
SR="${SCHEMA_REGISTRY_URL:-http://schema-registry.streaming-data.svc.cluster.local:8081}"

for i in $(seq 1 60); do
  if curl -fsS --max-time 3 "$SR/subjects" >/dev/null 2>&1; then
    break
  fi
  if [ "$i" = "60" ]; then
    echo "schema registry $SR not ready after 120s" >&2
    exit 1
  fi
  sleep 2
done

fail=0
for f in /schemas/*.json; do
  subject="$(basename "$f" .json)"
  compact="$(tr -d '\n\r' < "$f")"
  escaped="$(printf '%s' "$compact" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g')"
  body="{\"schema\":\"${escaped}\",\"schemaType\":\"JSON\"}"
  resp="$(curl -sS --max-time 10 -w '\n%{http_code}' -X POST \
    -H 'Content-Type: application/vnd.schemaregistry.v1+json' \
    --data "$body" "$SR/subjects/$subject/versions" || true)"
  code="$(printf '%s' "$resp" | tail -n1)"
  out="$(printf '%s' "$resp" | sed '$d')"
  if [ "$code" = "200" ]; then
    echo "registered $subject -> $(printf '%s' "$out" | tr -d '\n')"
  else
    echo "FAILED $subject http=$code $out" >&2
    fail=1
  fi
done
exit "$fail"
