#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
upstream=$(realpath ../../../card-fraud-platform)
k(){ kubectl -n velura-sim "$@"; }
clean(){ k delete pod support-agent --ignore-not-found --grace-period=1 --timeout=30s; }
clean
trap clean EXIT
k create -f pod.yaml
if ! k wait pod/support-agent --for=condition=Ready --timeout=150s; then
  k get pod support-agent -o wide
  k logs support-agent -c llm --tail=25
  exit 1
fi
tar -cf - agent.py models.sha256 -C "$upstream" generator/knowledge/{authentication_rules,card_terms,dispute_policy,faq,fee_schedule}.md ml/jobs/rag_ingest.py ml/fraud_ml/steps.py agents/eval/{dataset.jsonl,run_eval.py} | k exec -i support-agent -c agent -- tar xf - -C /tmp
k exec support-agent -c agent -- sh -ec 'cd /assets; sha256sum -c /tmp/models.sha256; cd /tmp; exec python -Bu agent.py "$@"' sh "$@"
printf "llm_peak_bytes: "
k exec support-agent -c llm -- cat /sys/fs/cgroup/memory.peak
