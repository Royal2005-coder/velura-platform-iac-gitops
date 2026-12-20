#!/usr/bin/env bash
# Idempotent bootstrap of the KFP training prerequisites for the banking ML pipeline.
# Run on the k3s host (kubernet1). No secret value is ever printed.
#   scripts/kubeflow_ml_bootstrap.sh
# Creates/updates:
#   kubeflow/s3-credentials      access_key, secret_key        (from mlpipeline-minio-artifact)
#   kubeflow/feast-credentials   ml_db_password, redis_password (from velura-sim/replay-db)
#   kubeflow/ghcr-pull           dockerconfigjson for ghcr.io  (token from ~/.docker/config.json)
#   SA kubeflow/pipeline-runner  imagePullSecrets: ghcr-pull
#   velura-sim NetworkPolicy kubeflow-ml-ingress (kubeflow -> pg:5432, redis:6379)
set -euo pipefail
K=/usr/local/bin/kubectl
k() { $K "$@" 2> >(grep -v 'config.yaml.d: permission denied' >&2); }

echo "== secrets in kubeflow =="
AK="$(k -n kubeflow get secret mlpipeline-minio-artifact -o jsonpath='{.data.accesskey}' | base64 -d)"
SK="$(k -n kubeflow get secret mlpipeline-minio-artifact -o jsonpath='{.data.secretkey}' | base64 -d)"
PGP="$(k -n velura-sim get secret replay-db -o jsonpath='{.data.PGPASSWORD}' | base64 -d)"
RP="$(k -n velura-sim get secret replay-db -o jsonpath='{.data.REDIS_PASSWORD}' | base64 -d)"
[ -n "$AK" ] && [ -n "$SK" ] && [ -n "$PGP" ] && [ -n "$RP" ] || { echo "source secrets missing" >&2; exit 1; }
k -n kubeflow create secret generic s3-credentials \
  --from-literal=access_key="$AK" --from-literal=secret_key="$SK" \
  --dry-run=client -o yaml | k apply -f - >/dev/null
k -n kubeflow create secret generic feast-credentials \
  --from-literal=ml_db_password="$PGP" --from-literal=redis_password="$RP" \
  --dry-run=client -o yaml | k apply -f - >/dev/null
k -n kubeflow get secret s3-credentials feast-credentials \
  -o go-template='{{range .items}}{{.metadata.name}}: {{range $k,$v := .data}}{{$k}} {{end}}{{"\n"}}{{end}}'

if [ -f "$HOME/.docker/config.json" ]; then
  TOK="$(python3 - <<'PY'
import base64, json, os
d = json.load(open(os.path.expanduser("~/.docker/config.json")))
auth = d.get("auths", {}).get("ghcr.io", {}).get("auth")
print(base64.b64decode(auth).decode().split(":", 1)[1] if auth else "")
PY
)"
  if [ -n "$TOK" ]; then
    k -n kubeflow create secret docker-registry ghcr-pull \
      --docker-server=ghcr.io --docker-username=Royal2005-coder --docker-password="$TOK" \
      --dry-run=client -o yaml | k apply -f - >/dev/null
    echo "ghcr-pull updated"
  else
    echo "WARN: no ghcr.io auth in ~/.docker/config.json, keeping existing ghcr-pull" >&2
  fi
fi
k -n kubeflow patch sa pipeline-runner -p '{"imagePullSecrets":[{"name":"ghcr-pull"}]}' >/dev/null
k -n kubeflow get sa pipeline-runner -o jsonpath='pipeline-runner imagePullSecrets: {.imagePullSecrets}{"\n"}'

echo "== network policy kubeflow -> velura-sim feature store =="
k apply -f - >/dev/null <<'YAML'
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: kubeflow-ml-ingress
  namespace: velura-sim
spec:
  podSelector:
    matchExpressions:
      - key: app
        operator: In
        values: [pg, redis]
  policyTypes: [Ingress]
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: kubeflow
      ports:
        - protocol: TCP
          port: 5432
        - protocol: TCP
          port: 6379
YAML
k -n velura-sim get netpol kubeflow-ml-ingress --no-headers
echo "done"
