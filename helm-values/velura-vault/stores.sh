#!/usr/bin/env bash
set -euo pipefail
k(){ kubectl "$@" 2> >(grep -v 'config.yaml.d: permission denied' >&2); }
k apply -f - <<'YAML'
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: eso-to-velura-vault, namespace: observability-sec}
spec:
  podSelector:
    matchLabels: {app.kubernetes.io/name: external-secrets}
  policyTypes: [Egress]
  egress:
    - to:
        - namespaceSelector:
            matchLabels: {kubernetes.io/metadata.name: velura-vault}
          podSelector:
            matchLabels: {app.kubernetes.io/name: vault}
      ports: [{port: 8200, protocol: TCP}]
YAML
for ns in banking-core risk-hotpath streaming-data aiops-agents data-platform datahub observability card-fraud; do
k apply -f - <<YAML
apiVersion: v1
kind: ServiceAccount
metadata: {name: velura-$ns, namespace: observability-sec}
automountServiceAccountToken: false
---
apiVersion: external-secrets.io/v1beta1
kind: ClusterSecretStore
metadata: {name: velura-$ns}
spec:
  conditions:
    - namespaces: [$ns]
  provider:
    vault:
      server: https://vault.velura-vault.svc:8200
      path: velura
      version: v2
      caProvider: {type: ConfigMap, name: vault-ca, namespace: velura-vault, key: ca.crt}
      auth:
        kubernetes:
          mountPath: kubernetes
          role: eso-$ns
          serviceAccountRef:
            name: velura-$ns
            namespace: observability-sec
            audiences: [vault]
YAML
done
k get clustersecretstore
