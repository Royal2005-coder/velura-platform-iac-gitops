#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
case "$1" in
  batch) flock -w 600 /tmp/velura-phase.lock bash batch/run.sh; bash catalog/run.sh ;;
  stream|support) flock -w 600 /tmp/velura-phase.lock bash "$1/run.sh" ;;
  feast) bash feast/run.sh ;;
  *) exit 64 ;;
esac
