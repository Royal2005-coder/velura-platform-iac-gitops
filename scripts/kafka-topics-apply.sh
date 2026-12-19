#!/usr/bin/env bash
# Provision Velura Kafka topics with Terraform through a local port-forward.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
KUBECTL="${KUBECTL:-kubectl}"
PORT="${KAFKA_LOCAL_PORT:-19092}"

$KUBECTL -n streaming-data port-forward svc/velura-kafka-kafka-bootstrap "${PORT}:9092" >/tmp/velura-kafka-pf.log 2>&1 &
PF=$!
trap 'kill "$PF" 2>/dev/null || true' EXIT
sleep 3

cd "$ROOT/terraform/kafka"
terraform init -input=false
terraform plan -input=false -out=tfplan
terraform apply -input=false -auto-approve tfplan
rm -f tfplan
