# Legacy project cleanup — 2026-12-21 (Velura k3s)

User request: remove unused pre-data-platform projects to free RAM/disk for the
production data platform. Scope: five namespaces plus one stale APIService.
Full YAML backups of every removed namespace were written on `kubernet1` to
`$HOME/backups/legacy-cleanup-20261221/` before deletion.

## Removed (0 running pods after deletion, no references found)

| Namespace | Workloads removed | PVCs reclaimed | Reason |
| --- | --- | --- | --- |
| `video-studio` | `dramahub` Deployment/Service, `comfyui` (0 replicas), `drama-admin` Secret, netpols | `dramahub` 30Gi + `studio` 60Gi | Explicitly retired video/drama project; no consumers |
| `ai-staging` | `ai-worker` (0 replicas) | `ai-worker-private` 10Gi + `ai-worker-weights` 10Gi | Flux Kustomization `velura-ai-worker` already suspended |
| `odoo-verify` | `odoo-stable/canary/agent-runtime` + `odoo-db` (all 0 replicas) | `data-odoo-db-0` 10Gi + `odoo-filestore` 10Gi | Old Odoo HRM verification, 0 pods for weeks |
| `velura-staging` | `velura-admin/api/storefront` (0 replicas) | `ai-private-data` 20Gi | Flux Kustomization `velura-staging` already suspended |
| `bi-dss` | `bi-dss-refresh` CronJob (suspended 60d), `bi-dss-build-v2` completed Job, netpol | `bi-dss-data` 20Gi | Old BI platform superseded by DataHub + Trino/dbt; Flux Kustomization `bi-dss` suspended (reversible) |

The orphan `observability/drama-report` CronJob (every 5 minutes, calling the
retired drama API) was suspended and its two failed Jobs deleted; no more
`drama-report-*` pods are created.

Also deleted the stale `v1beta1.metrics.k8s.io` APIService (metrics-server
Deployment absent; discovery failure was blocking namespace finalization). It
can be recreated if metrics-server is reintroduced.

## Kept (verified active, not redundant)

- `risk-hotpath`: 7 pods with live serving traffic — `scoring-api`, `auth-gateway`,
  `drift-api`, `feast-redis`, and `velura-scorer-{champion,canary,shadow}` all
  answer `/healthz`, `/readyz` and `/v1/models/velura_m01_card_fraud_xgb`.
  This is the **consumer/serving layer** of the first banking project on the
  data platform, not a duplicate of the old BI project.
- `bankops-serving/card-fraud-predictor`, `banking-core/*`, `auth/keycloak`,
  `velura/*` shop, `aiops-agents`, `observability`, `streaming-data`, `data-platform`,
  `datahub`, `kubeflow`, `kserve`, `velura-sim`, `velura-vault`, `storage`, `database`.
- `velura-sim/batch-medallion` remains at 0 replicas on purpose: `simulation/batch/run.sh`
  and `simulation/kfp/export_gold.sh` scale it up and back down. `velura/ai-private-data`
  (20Gi) is actively used by `velura-api` and was kept.

## Result

- Disk on `kubernet1`: 195G used → 177G used (about **18 GiB freed**; PVCs were
  thin-provisioned). Disk now 40% of 468G.
- PVC count: 42 → 35. Running pods in the removed namespaces: 0.
- `kubectl get ns` no longer shows the five legacy namespaces; no terminating
  namespaces remain.
- Reversibility: the three Flux Kustomizations are suspended, not deleted;
  YAML backups on `kubernet1` can restore resources if ever needed (PVC data
  itself was intentionally discarded).
