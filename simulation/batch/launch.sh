#!/usr/bin/env bash
set -euo pipefail
mkdir -p "$AIRFLOW_HOME" "$AIRFLOW__CORE__DAGS_FOLDER"
# Do not let Airflow traverse Kubernetes ConfigMap revision symlinks.
cp /app/medallion.py "$AIRFLOW__CORE__DAGS_FOLDER/"
airflow db migrate
exec airflow scheduler --skip-serve-logs
