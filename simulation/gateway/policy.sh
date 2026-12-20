#!/bin/bash
# Invoked under the phase lock. Questions travel via stdin, never via process arguments.
set -euo pipefail
cd "$(dirname "$0")/../support"
upstream=$(realpath ../../../card-fraud-platform)
k() { kubectl -n velura-sim --request-timeout=15s "$@"; }

# Budget four minutes before :07 and reserve the replay's full deadline plus start grace.
minute=$(TZ=Asia/Ho_Chi_Minh date +%-M)
if (( minute >= 3 && minute < 24 )); then exit 75; fi
k get jobs -o json | jq -e 'all(.items[]; (.status.active // 0) == 0)' >/dev/null || exit 75

# Reuse the pinned images, resource limits, read-only assets and localhost decoder.
pod=$(k create --dry-run=client -f pod.yaml -o json |
  jq 'del(.metadata.name) | .metadata.generateName="gateway-policy-" | .spec.activeDeadlineSeconds=180' |
  k create -o name -f -)
trap 'k delete "$pod" --ignore-not-found --grace-period=1 --timeout=12s >/dev/null' EXIT
k wait "$pod" --for=condition=Ready --timeout=90s --request-timeout=95s >/dev/null
tar -cf - agent.py models.sha256 -C "$upstream" generator/knowledge/{authentication_rules,card_terms,dispute_policy,faq,fee_schedule}.md ml/jobs/rag_ingest.py ml/fraud_ml/steps.py agents/eval/run_eval.py |
  k exec -i "$pod" -c agent -- tar xf - -C /tmp
k exec -i "$pod" -c agent --request-timeout=75s -- sh -ec '
  cd /assets; sha256sum -c /tmp/models.sha256 >/dev/null
  cd /tmp; exec python -B -c "
import contextlib, json, sys
from agent import Policies, ask
with contextlib.redirect_stdout(sys.stderr):
    policies = Policies()
print(json.dumps(ask(policies, sys.stdin.read())))"
'
