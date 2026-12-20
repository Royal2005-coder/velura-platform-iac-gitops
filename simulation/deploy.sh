#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
k(){ kubectl -n velura-sim "$@" 2> >(grep -v 'config.yaml.d: permission denied' >&2); }
u=../../card-fraud-platform
[[ $(git -C "$u" rev-parse HEAD) == 7d98a161de54e34230b429293e6a4315e0c8ed3f ]]
git -C "$u" diff --quiet HEAD -- generator ml/fraud_ml/profile.py
config(){
 local name=$1; shift
 k create configmap "$name" "${@/#/--from-file=}" --dry-run=client -o yaml | k apply -f -
}
config generator "$u"/generator/{generate.py,app_events.py,config.yaml}
config provinces "$u"/generator/ref/province_mapping.csv
config profile "$u"/ml/fraud_ml/{__init__.py,profile.py}
config replay-code replay.py sources.py model.py schema.sql verify.py
k apply -f cron.yaml
