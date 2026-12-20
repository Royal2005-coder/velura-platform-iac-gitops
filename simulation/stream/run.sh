#!/usr/bin/env bash
# From simulation: flock -w 600 /tmp/velura-phase.lock bash stream/run.sh
set -euo pipefail
cd "$(dirname "$0")"
upstream=../../../card-fraud-platform
bootstrap=${KAFKA_BOOTSTRAP_SERVERS:-velura-kafka-kafka-bootstrap.streaming-data.svc.cluster.local:9092}
k(){ kubectl -n velura-sim "$@" 2> >(grep -v 'config.yaml.d: permission denied' >&2); }
work=$(mktemp -d)
pod=
stop(){
  k delete "$pod" --ignore-not-found --wait --timeout=90s
  pod=
}
cleanup(){
  local status=$?
  rm -rf "$work"
  if [[ -n $pod ]]; then
    if (( status != 0 )); then
      k get "$pod" -o wide || :
      k exec "$pod" -c replay -- tail -35 /tmp/cli.log || :
      k exec "$pod" -c replay -- bash -c 'grep -hE "Restoring job|FINISHED|ERROR|WARN|stopping|Stopping|finished" /tmp/flink-*-sql-client-*.log | tail -25' || :
    fi
    stop
  fi
}
trap cleanup EXIT
trap 'exit 130' INT TERM
fetch(){
  curl -fsSL --max-time 45 "$1" -o "$work/$2"
  echo "$3  $work/$2" | sha256sum --check --status
}
# 5.1.0 signals end-of-input to a bounded enumerator restored from a checkpoint (FLINK-31006); 5.0.0 never finishes.
fetch https://repo.maven.apache.org/maven2/org/apache/flink/flink-sql-connector-kafka/5.1.0-2.2/flink-sql-connector-kafka-5.1.0-2.2.jar kafka.jar f3db8802b23523d6dbc2142ac6c6a5fecdc99881b24d5e1db82256aa32568b6e
fetch https://files.pythonhosted.org/packages/7d/61/f9bbb1b5c52656ecd5397d9ac6db26ed5f03824c92e7ecd17a8c31b0d572/confluent_kafka-2.8.2-cp312-cp312-manylinux_2_28_x86_64.whl client.whl 9ca5a6ddd6401684d6e7237e11efb112087e4c4c4535503e07fc3385e52b2f16
replay(){ k exec "$pod" -c replay -- python -u "$@"; }
start(){
  pod=$(k create -f pod.yaml -o name)
  echo "$pod"
  k wait --for=condition=Ready --timeout=240s "$pod"
  tar cf - batch.py -C "$work" client.whl kafka.jar -C "$PWD/$upstream" generator/{config.yaml,producer.py} pipelines/flink/{ato_cep,check_ato_cep,check_windows}.py | k exec -i "$pod" -c replay -- tar xf - -C /tmp
  # Upstream producer.py hardcodes the local dev broker; point the copy in the pod at Strimzi.
  k exec "$pod" -c replay -- sed -i "s#127.0.0.1:9092#${bootstrap}#g" /tmp/generator/producer.py
  replay -m zipfile -e /tmp/client.whl /tmp
}
k apply -f netpol.yaml
k apply -f storage.yaml
start
replay /tmp/batch.py prepare
replay /tmp/batch.py checkpoint
# Replace the Flink + replay processes and the scratch filesystem. Kafka state and
# the Flink checkpoint PVC survive; the job restores and finishes on the same Strimzi topics.
stop
start
replay /tmp/batch.py recover
replay /tmp/batch.py verify
