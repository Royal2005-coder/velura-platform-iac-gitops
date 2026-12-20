#!/usr/bin/env bash
# Release only an unavailable auth-gateway duplicate; never scale an available workload.
set -euo pipefail
k() { kubectl -n risk-hotpath --request-timeout=6s "$@" 2> >(grep -v 'open /etc/rancher/k3s/config.yaml.d: permission denied' >&2); }
redis() { k exec "$1" -- redis-cli --raw "${@:2}"; }
quota=velura-memory-quota
auth=deployment/auth-gateway
services='["drift-api","feast-redis","scoring-api","velura-scorer-canary","velura-scorer-champion","velura-scorer-gateway","velura-scorer-shadow"]'
healthy() {
  k get node "$node" -o json | jq -e 'all(.status.conditions[]; if .type=="Ready" then .status=="True" elif (.type|endswith("Pressure")) then .status=="False" else true end)' >/dev/null
  k get endpointslice -o json | jq -e --argjson wanted "$services" '
    ($wanted - [.items[] | select(any(.endpoints[]?; .conditions.ready==true)) | .metadata.labels["kubernetes.io/service-name"]]) == []' >/dev/null
}
state=$(k get "$auth" -o json)
version=$(jq -er 'select(.spec.replicas==1 and .spec.strategy.type=="RollingUpdate" and .status.replicas==2 and .status.updatedReplicas==1 and .status.unavailableReplicas==2) | .metadata.resourceVersion' <<<"$state")
k get pods -l app=auth-gateway -o json | jq -e '(.items|length)==2 and all(.items[]; .status.phase=="Pending" and .status.containerStatuses[0].state.waiting.reason=="CreateContainerConfigError")' >/dev/null
original=$(jq -c '.spec.strategy.rollingUpdate' <<<"$state")
temporary='{"maxSurge":0,"maxUnavailable":1}'
path=/spec/strategy/rollingUpdate
restore=$(jq -cn --arg path "$path" --argjson old "$original" --argjson temp "$temporary" '[{op:"test",$path,value:$temp},{op:"replace",$path,value:$old}]')
change=$(jq -cn --arg path "$path" --arg v "$version" --argjson temp "$temporary" '[{op:"test",path:"/metadata/resourceVersion",value:$v},{op:"replace",$path,value:$temp}]')
old=$(k get pod -l app=feast-redis -o name)
node=$(k get "$old" -o jsonpath='{.spec.nodeName}')
healthy
k get quota "$quota" -o json | jq -e '.status.hard["requests.memory"]=="2Gi" and .status.hard["limits.memory"]=="4Gi" and .status.used["requests.memory"]=="1920Mi" and .status.used["limits.memory"]=="3840Mi"' >/dev/null
quiet() {
  [[ $(redis "$old" INFO keyspace | tr -d '\r\n') == '# Keyspace' ]]
  [[ $(redis "$old" CLIENT LIST | wc -l) == 1 ]]
  [[ $(redis "$old" INFO clients | tr -d '\r' | grep '^blocked_clients:') == blocked_clients:0 ]]
}
quiet
stamp=$(date +%s)
remove_retry() {
  if [[ -n ${rs:-} ]] && [[ $(k get "rs/$rs" -o json | jq -r '.metadata.annotations["velura.io/retry-quota"]') == "$stamp" ]]; then
    k annotate "rs/$rs" velura.io/retry-quota-
  fi
  rs=''
}
cleanup() {
  if [[ ${patched:-} == yes ]]; then
    current=$(k get "$auth" -o json | jq -c '.spec.strategy.rollingUpdate')
    if [[ $current != "$original" ]]; then k patch "$auth" --type=json -p "$restore"; fi
    k get "$auth" -o json | jq -e --argjson old "$original" '.spec.strategy.rollingUpdate==$old' >/dev/null
  fi
  if [[ -n $(k get "$old" --ignore-not-found -o name) ]]; then redis "$old" CLIENT UNPAUSE; fi
  remove_retry
}
trap cleanup EXIT
trap 'exit 1' INT TERM
[[ $(redis "$old" CLIENT PAUSE 195000 WRITE) == OK ]]
quiet
echo 'Old Redis: empty across databases, no other clients, writes fenced.'
deadline=$((SECONDS+180))
patched=yes
k patch "$auth" --type=json -p "$change"
# Quota admits a single 256Mi surge. Requeue only a failed, zero-current
# ReplicaSet after quota is free; never change a pod template or replica count.
while (( SECONDS < deadline )); do
  healthy
  used=$(k get quota "$quota" -o jsonpath='{.status.used.pods}')
  if [[ $used == 7 ]]; then
    deployments=$(k get deploy -o json)
    if jq -e '([.items[]|select(.metadata.name!="auth-gateway")]|length)==6 and all(.items[]|select(.metadata.name!="auth-gateway"); .status.updatedReplicas==1 and .status.availableReplicas==1 and .status.replicas==1)' <<<"$deployments" >/dev/null; then
      [[ $(redis deploy/feast-redis PING) == PONG ]]
      (( SECONDS <= deadline ))
      echo 'Redis PONG; six deployments updated and available, seven services ready.'
      exit 0
    fi
    next=$(k get rs -o json | jq -r '[.items[] | select(.metadata.ownerReferences[0].name | IN("feast-redis","scoring-api","velura-scorer-canary","velura-scorer-champion","velura-scorer-shadow")) |
      select(.spec.replicas==1 and .status.replicas==0 and any(.status.conditions[]?; .reason=="FailedCreate" and (.message|contains("exceeded quota: velura-memory-quota")))) |
      select(.metadata.annotations["velura.io/retry-quota"]==null)] | sort_by(.metadata.name) | .[0] | select(.) | [.metadata.name,.metadata.resourceVersion]|@tsv')
    if [[ -n $next ]]; then
      read -r rs rv <<<"$next"
      k annotate "rs/$rs" --resource-version="$rv" velura.io/retry-quota="$stamp"
      remove_retry
    fi
  fi
  sleep 2
done
echo 'Rollout deadline exceeded' >&2
exit 1
