#!/bin/bash
set -euo pipefail
k() { kubectl -n velura-sim "$@"; }
probe=$(k create -o name -f - <<'YAML'
apiVersion: v1
kind: Pod
metadata:
  generateName: db-check-
  labels: {app: replay}
spec:
  nodeSelector: {kubernetes.io/hostname: kubernet1-optiplex-tower-plus-7020}
  automountServiceAccountToken: false
  restartPolicy: Never
  activeDeadlineSeconds: 120
  containers:
    - name: pg
      image: postgres:16-alpine
      readinessProbe:
        exec: {command: [pg_isready, -h, pg, -U, replay, -d, simulation]}
        periodSeconds: 2
      command: [sleep, '120']
      envFrom: [{secretRef: {name: replay-db}}]
    - name: redis
      image: redis:7-alpine
      command: [sleep, '120']
      envFrom: [{secretRef: {name: replay-db}}]
YAML
)
trap 'k delete "$probe" --grace-period=1 --wait=false' EXIT
k wait "$probe" --for=condition=Ready --timeout=60s
k exec -i "$probe" -c pg -- sh -se <<'CHECK'
export PGCONNECT_TIMEOUT=4
unset PGPASSFILE
PGPASSWORD='' psql -w -c 'select 1' 2>&1 | grep 'no password supplied'
psql -XAtw -v ON_ERROR_STOP=1 -c "SELECT rolname,rolsuper,rolcreatedb,rolcreaterole FROM pg_roles WHERE rolname=current_user" | grep -Fx 'replay|f|f|f'
psql -Xw -v ON_ERROR_STOP=1 -c 'BEGIN; CREATE TABLE isolation_probe(id integer); INSERT INTO isolation_probe VALUES(1); ROLLBACK;'
CHECK
k exec -i "$probe" -c redis -- sh -se <<'CHECK'
redis-cli -h redis ping | grep NOAUTH
REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli -h redis ping | grep -x PONG
CHECK
blocked() {
  k exec "$1" -- sh -c 'command -v nc >/dev/null || exit 1; timeout 3 nc -w 2 "$1" "$2" </dev/null && exit 1; echo "blocked $1:$2"' sh "$2" "$3"
}
pg=$(k get svc pg -o jsonpath='{.spec.clusterIP}')
redis=$(k get svc redis -o jsonpath='{.spec.clusterIP}')
blocked "$probe" "$(kubectl get svc kubernetes -n default -o jsonpath='{.spec.clusterIP}')" 443
k exec deployment/pg -- bash -ec 'if timeout 3 bash -c "exec 3<>/dev/tcp/$1/6379"; then exit 1; fi; echo "blocked $1:6379"' bash "$redis"
blocked deployment/redis "$pg" 5432
k label "$probe" app=untrusted --overwrite
blocked "$probe" "$pg" 5432
blocked "$probe" "$redis" 6379
