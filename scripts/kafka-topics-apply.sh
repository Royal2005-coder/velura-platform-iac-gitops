#!/usr/bin/env bash
# Provision Velura Kafka topics with Terraform (Strimzi KafkaTopic CRs).
# The Strimzi Topic Operator creates the real topics on the velura-kafka cluster.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/terraform/kafka"
terraform init -input=false
terraform plan -input=false -out=tfplan
terraform apply -input=false -auto-approve tfplan
rm -f tfplan
