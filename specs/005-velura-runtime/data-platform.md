# Velura Data Platform runbook (Airflow, MLflow, Kubeflow Pipelines, DataHub)

Status as of 2026-12-19. All public UIs are served through a dedicated
Cloudflare tunnel and gated by Keycloak SSO (oauth2-proxy).

## Public endpoints (all HTTPS, all SSO-gated)

| Host | Upstream | Notes |
|---|---|---|
| https://airflow.royalai.dev | airflow.data-platform:8080 | Airflow 2.10.5 LocalExecutor; admin login also active |
| https://mlflow.royalai.dev | mlflow.data-platform:5000 | MLflow v2.19.0, sqlite backend + 5Gi PVC |
| https://kubeflow.royalai.dev | ml-pipeline-ui.kubeflow:80 | Kubeflow Pipelines standalone 2.5.0 |
| https://datahub.royalai.dev | datahub-datahub-frontend.datahub:9002 | DataHub v1.10.0 GMS + frontend-react |
| https://kafka.royalai.dev | kafka-console.streaming-data:8080 | Redpanda Console for Kafka topics/consumer groups |
| https://ansible.royalai.dev | oauth2-proxy-ansible.data-platform:4180 | Ansible Semaphore v2.10.43 (project `card-fraud-platform`) |
| https://clay.royalai.dev | velura-clay.b2b-leads:8000 | B2B enrichment UI |
| https://career.royalai.dev | velura-career-hub.b2b-leads:8010 | Career hub UI |
| https://leads-grafana.royalai.dev | velura-b2b-grafana.b2b-leads:3000 | B2B Grafana |
| https://bankops.royalai.dev | host systemd tunnel (bankops-tunnel.service) | unchanged, public read-only dashboard |

## SSO architecture

- Keycloak realm `velura`, issuer https://auth.royalai.dev/realms/velura.
- Client `oauth2-proxy` (confidential, standard flow). Explicit redirect URIs
  `https://<host>/oauth2/callback` are registered for all hosts above plus
  `kafka.royalai.dev` and `ansible.royalai.dev` (9+ hosts). Wildcard
  `https://*.royalai.dev/oauth2/callback` does NOT work in Keycloak (wildcards
  are only valid at the end of the URI), so add each new host explicitly.
- NetworkPolicy `platform-auth-proxies` egress includes `ansible-semaphore:3000`
  in the same namespace so `oauth2-proxy-ansible` can proxy to Semaphore.
- oauth2-proxy v7.8.1 instances run in namespace `data-platform` as
  `oauth2-proxy-<app>` (one per host, 20m/32Mi requests). Args include
  `--allowed-role=developer` (both realm users `admin` and `developer` have it).
- NetworkPolicy `data-platform/platform-auth-proxies` allows ingress from
  cloudflared pods (networking + data-platform) on 4180 and egress to the
  upstream namespaces plus internet:443 for OIDC.
- Secrets (provisioned out-of-band, not in git):
  - `data-platform/oauth2-proxy-platform-credentials` keys `client-secret`
    (from Keycloak client `oauth2-proxy`), `cookie-secret` (32 hex chars -
    oauth2-proxy requires a raw 16/24/32-byte string, NOT base64).
  - `data-platform/cloudflared-dataplatform-token` key `token`.
  - `datahub/mysql-secrets` keys `mysql-root-password`, `mysql-password`,
    `mysql-replication-password`.
  - `data-platform/airflow-secrets` (postgres/admin password, webserver secret key).

## Tunnel and DNS

- Dedicated tunnel `velura-dataplatform`, id `871a4282-9f18-4bfe-87dc-7db40c683ab1`,
  `config_src=cloudflare` (remote-managed ingress updated through the Cloudflare API:
  PUT /accounts/<acct>/cfd_tunnel/<id>/configurations).
- Connector: Deployment `data-platform/cloudflared-dataplatform` (2 replicas,
  `cloudflare/cloudflared:2026.10.0`, `TUNNEL_TOKEN` from the secret above).
- DNS: proxied CNAMEs `<host>.royalai.dev -> 871a4282-....cfargotunnel.com`.
- IMPORTANT: the shared `k3s-velura` tunnel secret
  `networking/cloudflare-tunnel-config` is Flux-managed from the
  Velura-Angular repo and reconciles every 2 min. Do not add routes there;
  use a dedicated tunnel or the Velura-Angular source repo.
- Additive NetworkPolicy `networking/tunnel-origins-dataplatform`
  (k8s/data-platform/03-tunnel-egress.yaml) allows the shared tunnel to reach
  data-platform/kubeflow/b2b-leads; harmless and kept for future shared routes.

## Manifests and Helm values (in this repo)

- `k8s/data-platform/00-namespace.yaml` - namespace data-platform
- `k8s/data-platform/01-mlflow.yaml` - PVC + Deployment + Service
- `k8s/data-platform/02-airflow.yaml` - Secret, Postgres, PVCs, DAG ConfigMap,
  Airflow Deployment/Service. DAG file is mounted with `subPath` (mounting the
  whole ConfigMap directory makes Airflow's DAG walker loop on `..data`).
- `k8s/data-platform/03-tunnel-egress.yaml` - additive NetworkPolicy in networking
- `k8s/data-platform/04-oauth2-proxy.yaml` - 7 oauth2-proxy Deployments/Services + policy
- `k8s/data-platform/05-cloudflared-tunnel.yaml` - connector Deployment
- `helm-values/datahub/prerequisites-values.yaml` - OpenSearch 2.19.5 single-node,
  KRaft Kafka 3.6.1, MySQL 8.0.40 (bitnamilegacy images)
- `helm-values/datahub/datahub-values.yaml` - GMS + frontend only (no actions/AI/cron),
  standalone consumers disabled, lean resources, system-update job 512Mi/1.2Gi

Install commands:
```
helm repo add datahub https://helm.datahubproject.io/ && helm repo update datahub
helm upgrade --install prerequisites datahub/datahub-prerequisites -n datahub -f helm-values/datahub/prerequisites-values.yaml
helm upgrade --install datahub datahub/datahub -n datahub -f helm-values/datahub/datahub-values.yaml
```

## Kubeflow Pipelines (namespace kubeflow)

Installed from upstream kustomize v2.5.0:
```
kubectl apply -k "github.com/kubeflow/pipelines/manifests/kustomize/cluster-scoped-resources?ref=2.5.0"
kubectl apply -k "github.com/kubeflow/pipelines/manifests/kustomize/env/platform-agnostic?ref=2.5.0"
```
Local patches required:
- deploy/minio image -> `bitnamilegacy/minio:2025.7.23-debian-12-r5`, env
  `MINIO_ROOT_USER`/`MINIO_ROOT_PASSWORD` from secret `mlpipeline-minio-artifact`
  (keys accesskey/secretkey), `MINIO_DEFAULT_BUCKETS=mlpipeline`.
- cluster-scoped CRDs must be applied before workflow-controller starts.
- 15/15 pods Running; API health at http://ml-pipeline.kubeflow:8888/apis/v1beta1/healthz.

## Airflow DAG

`velura_bankops_health` (hourly) fetches https://bankops.royalai.dev/metrics.json
with User-Agent `velura-airflow/1.0` (Cloudflare blocks python-urllib default UA
with HTTP 403), verifies replay/batch/stream/feast/bridge/shadow keys and
replay.total > 0. Tested: replay_total=378.

## Capacity notes

- Nodes after DataHub: AI1 ~80% memory used, kubernet1 ~72%, AWS ~65%.
- Paused to make room (state in `~/.local/state/velura-platform/paused-workloads.json`):
  `ai-staging/ai-worker` (replicas 0, Flux Kustomization `velura-ai-worker` suspended)
  and `video-studio/comfyui` (replicas 0). Restore only after freeing equivalent RAM:
  `flux resume kustomization velura-ai-worker -n flux-system` and
  `kubectl -n video-studio scale deploy/comfyui --replicas=1`.
- b2b-leads optimizations applied: searxng 2->1 replica; gmaps-scraper memory
  request 128Mi limit 512Mi.

## Health checks

```
kubectl get pods -n data-platform -o wide
kubectl get pods -n kubeflow -o wide
kubectl get pods -n datahub -o wide
curl -s https://auth.royalai.dev/realms/velura/.well-known/openid-configuration | head -c 120
curl -sI https://mlflow.royalai.dev/ | grep -i location   # 302 -> auth.royalai.dev
```


## Optimization and KFP execution verification (2026-12-19)

Memory tuning applied to fit the whole stack on the two K3s machines:

- MLflow: added `--workers=1` (gunicorn default was 4) and lowered resources to
  requests 100m/192Mi, limits 500m/640Mi. RSS 562Mi -> 262Mi.
- Airflow: `AIRFLOW__WEBSERVER__WORKERS=1` (default 4 gunicorn workers) plus
  `AIRFLOW__CORE__PARALLELISM=2`, `AIRFLOW__CORE__MAX_ACTIVE_TASKS_PER_DAG=2`,
  `AIRFLOW__CORE__MAX_ACTIVE_RUNS_PER_DAG=1`,
  `AIRFLOW__SCHEDULER__PARSING_PROCESSES=1`. Resources now requests 250m/384Mi,
  limits 1/1280Mi. Previously OOMKilled (exit 137) at the 1536Mi limit with RSS
  ~1491Mi; now RSS ~902Mi and stable. Also fixed the admin user bootstrap:
  `--password "$AIRFLOW_ADMIN_PASSWORD"` (was an expanded empty string) and
  `airflow users reset-password` on every start.

KFP execution check: created ExternalName Service `mlflow` in namespace
`kubeflow` (`k8s/data-platform/06-kubeflow-mlflow-alias.yaml`) pointing to
`mlflow.data-platform.svc.cluster.local`. Submitted a real pipeline through the
KFP API (`kfp==2.14.6` client via `kubectl port-forward svc/ml-pipeline 18888:8888`):
pipeline `velura-platform-probe`, experiment `velura-platform`, run
`46e85786-871b-41ec-909b-20ab0c85edd9` -> SUCCEEDED. The step pod ran in
`kubeflow` with image `python:3.12-slim`, resolved `http://mlflow:5000/health`
through the alias (`OK`), and its workflow pods completed cleanly.

The upstream 7-step `train_fraud_model` pipeline is still not runnable here for
two concrete reasons (not memory any more):
1. Its image `ghcr.io/cvinhnguyen/fraud-ml-train:7d98a161de54e34230b429293e6a4315e0c8ed3f`
   is private: anonymous manifest -> 401, and the host `~/.docker/config.json`
   token -> 403; the image is not cached on any node. To enable, either push it
   to GHCR with a PAT that has `read:packages`, or build it from
   `card-fraud-platform/ml/Dockerfile` (base `fraud/ml:0.1`) and load into
   containerd.
2. It expects in-cluster endpoints/secrets in namespace `kubeflow`:
   `lakehouse-s3:8333` (SeaweedFS S3), `ml-db:5432` (Feast registry), `redis`
   with `REDIS_PASSWORD`, and secrets `s3-credentials` (access_key/secret_key)
   plus `feast-credentials` (ml_db_password/redis_password), plus Spark
   executor RBAC for ServiceAccount `pipeline-runner`.
The equivalent Velura training already runs on the cluster through the
`velura-sim` namespace (`train20-*` Jobs driven by the host `velura-training`
timer) and `velura-phase@feast`; the KFP control plane is verified ready for the
pipeline once the image and those aliases/secrets are provided.

SSO notes confirmed during E2E login: Keycloak client `oauth2-proxy` needs the
`oidc-audience-mapper` (`included.custom.audience=oauth2-proxy`, access token
claim) or oauth2-proxy rejects `aud: account`; NetworkPolicy
`data-platform/platform-auth-proxies` must allow UDP/TCP 53 egress to kube-dns
for the token exchange.

Capacity snapshot after tuning (`kubectl top nodes`): AI1 10964Mi / 80%,
kubernet1 9279Mi / 70%, AWS 1187Mi / 62%; ~8GiB actual memory headroom across
the ~29GiB allocatable of the two Optiplex hosts plus AWS. Requests: AI1 63%,
kubernet1 ~69% (limits are deliberately overcommitted; actual RSS is what
matters). Paused workloads remain `ai-staging/ai-worker` and
`video-studio/comfyui`.


## Flux GitOps CI/CD and production Kafka streaming (2026-12-20)

Flux on this cluster only had source-controller + kustomize-controller v1.9.6;
helm-controller was missing (overlays deleted HelmReleases and charts were
installed with Helm CLI). Installed helm-controller v1.7.2 with
`flux install --export --components=helm-controller | kubectl apply -f -`
(flux CLI 2.10.1). HelmReleases for DataHub and Strimzi are now reconciled by
Flux.

GitOps layout:
- `k8s/data-platform/kustomization.yaml` + overlay
  `k8s/clusters/velura/overlays/data-platform` + Flux Kustomization
  `velura-data-platform` (in `k8s/clusters/velura/flux-system/gotk-sync.yaml`).
  The plaintext `airflow-secrets` Secret was removed from git (repo is public);
  it stays in-cluster and must be recreated with keys postgres-password,
  admin-password, webserver-secret-key.
- `helm-values/datahub/` is a kustomize base with Namespace, HelmRepository
  `datahub`, HelmReleases `prerequisites` (0.3.1) and `datahub` (1.1.16) using
  generated ConfigMaps for the values files.
- `velura-secrets` in gotk-sync.yaml points at OCIRepository `velura-config`
  path `./` (matches the live cluster; do not overwrite with the GitRepository).
- CI: `.github/workflows/data-platform-ci.yml` builds both kustomize overlays,
  runs `kubeconform -strict -ignore-missing-schemas` and `terraform fmt/validate`.

Production Kafka (namespace streaming-data):
- Strimzi 0.43.0 operator HelmRelease in `k8s/streaming-data/operator/`,
  reconciled first by Flux Kustomization `velura-streaming-operator` (`wait: true`)
  so the `kafka.strimzi.io` CRDs exist before the Kafka CRs are applied.
- `velura-streaming-data` applies `k8s/streaming-data/kafka-cluster.yaml`:
  3 combined controller+broker nodes (Kafka 3.8.0, KRaft), RF=3,
  min.insync.replicas=2, auto.create.topics.enable=false, 10Gi PVC per broker,
  JVM -Xms384m/-Xmx512m, requests 250m/512Mi limits 1/1Gi, topology spread,
  Entity Operator (topic + user operator). The live overlay re-enables Kafka;
  the Flink operator stays removed (streaming phase uses Flink SQL client in-pod),
  Schema Registry runs 1 replica on the signed mirror, and `outbox-s3-shipper`
  was retired (no producer in banking-core).
- Fixes needed to get Strimzi running on this cluster:
  - chart 0.43.0 renders duplicate RoleBindings when the release namespace is
    also in watchNamespaces -> omit watchNamespaces (operator watches its ns).
  - Kyverno `velura-pod-security-nonroot` requires explicit runAsNonRoot and
    allowPrivilegeEscalation:false -> HelmRelease `postRenderers` patch for the
    operator Deployment plus securityContext in KafkaNodePool and Entity
    Operator templates.
  - NetworkPolicy `streaming-data-allow-matrix`: add KRaft ports 9090/9091 and
    an explicit ipBlock 0.0.0.0/0 egress rule for 443/6443 (operator -> API).
  - ResourceQuota `velura-memory-quota` raised to requests 3Gi / limits 6Gi.
- Terraform (`terraform/kafka`, run via `scripts/kafka-topics-apply.sh`) uses
  the hashicorp/kubernetes provider to create Strimzi `KafkaTopic` CRs which the
  Topic Operator reconciles: velura.bank.transactions, .enriched (6 partitions),
  velura.fraud.alerts, velura.fraud.cases, velura.feast.online-push,
  velura.app.events (6), velura.ato.alerts.cep, velura.dlq; RF=3, min.insync=2.
  The Mongey/kafka provider approach was dropped because brokers advertise
  in-cluster hostnames not resolvable from the host. Verified produce/consume
  on velura.dlq.

b2b-leads crawlers paused: crawl4ai and crawlee-worker scaled to 0 (~1.6GiB freed
on kubernet1), `velura-career-discovery-cron` suspended; recorded in
`~/.local/state/velura-platform/paused-workloads.json`.

Capacity after Kafka: AI1 11593Mi (85%), kubernet1 9597Mi (73%), AWS 1243Mi (65%).


## Flux fleet per project and reference architecture (2026-12-20)

A single Flux instance made every project share one reconcile queue and one
dependency chain, so a stalled foundation dependency showed up as
`False dependency` across all projects. The control plane is now a fleet
(`k8s/flux-fleet`, applied by the `velura-fleet` Kustomization):

- `flux-system` (foundation): source-controller + helm-controller keep
  `--watch-all-namespaces=true` (shared artifact server + Helm release
  reconciler); kustomize-controller runs `--watch-all-namespaces=false` and
  only reconciles flux-system Kustomizations (namespaces, network-policies,
  observability-sec, secrets, policies, legacy roots, velura-fleet).
- `flux-data-platform`, `flux-banking`, `flux-aiops`: each has its own
  namespace, its own GitRepository `velura-platform`, its own
  source-controller + kustomize-controller with
  `--watch-all-namespaces=false` and small limits (50m/64Mi -> 500m/384Mi).
  Project Kustomizations reference the GitRepository in their own namespace
  and have no `dependsOn` on foundation Kustomizations (`retryInterval: 1m`
  handles transient ordering). `velura-streaming-data` still dependsOn
  `velura-streaming-operator` inside `flux-data-platform`.
- Migration was prune-safe: old Kustomizations were suspended, new ones
  applied the same resources (ownership labels moved to the project
  namespace), then the old ones were deleted; resource counts before/after
  were identical and all pods stayed Running.
- Result: 12/12 flux-system Kustomizations True, 6/6 project Kustomizations
  True, 3/3 HelmReleases True, Kafka Ready, all data-platform/datahub/
  streaming/banking/risk/aiops pods Running.

Reference architecture and design blueprint:
`specs/005-velura-runtime/data-platform-architecture.md` with diagram
`data-platform-blueprint.svg` (layers L1 edge/SSO, L2 Flux fleet, L3 Kafka
KRaft, L4 batch/ML/catalog, L5 serving/hot path, L6 observability/AIOps,
L7 platform foundation), standards, DataOps/MLOps/AIOps operating model,
new-project onboarding steps and gap register.

## Banking ML on the data platform: Schema Registry live + KFP 7-step pipeline (2026-12-20)

### Schema Registry (streaming-data) — fixed and live
- `k8s/streaming-data/schema-registry.yaml` now runs 1 replica on the
  Kyverno-allowed, cosign-signed mirror `ghcr.io/royal2005-coder/schema-registry:7.7.0`
  (Confluent Schema Registry 7.7.0, JSON `schemaType`, compatibility BACKWARD,
  heap 128m/320m, requests 150m/384Mi, limits 500m/640Mi, probes `GET /subjects`).
- Two root causes fixed: (1) NetworkPolicy `streaming-data-allow-matrix` had no
  DNS egress — added kube-dns 53 UDP/TCP; (2) Kubernetes service links injected
  `SCHEMA_REGISTRY_PORT=tcp://...` (Service name `schema-registry` matches the
  env prefix) and Confluent's `configure` exits 1 on deprecated `*_PORT` — set
  `enableServiceLinks: false` on the pod spec.
- Verified: pod 1/1 Running, `GET /subjects` -> 8 subjects, `/config` ->
  `{"compatibilityLevel":"BACKWARD"}`.
- Contracts live in git: `k8s/streaming-data/schemas/<subject>.json` (8 JSON
  Schemas, live registry version 2 / ids 9-16; the initial imperative
  registration v1 was removed after the GitOps Job re-registered the exported
  files): `velura.bank.transactions-value`,
  `velura.bank.transactions.enriched-value`, `velura.fraud.alerts-value`,
  `velura.fraud.cases-value`, `velura.feast.online-push-value`,
  `velura.app.events-value`, `velura.ato.alerts.cep-value`, `velura.dlq-value`.
  Kustomize generates ConfigMap `schema-registry-schemas` and Job
  `schema-registry-register` (`k8s/streaming-data/register-schema.sh`, same
  signed image, idempotent POST to `/subjects/<subject>/versions`); the Job
  completed (`Complete 1/1`, logs `registered <subject> -> {"id":N}`) and the
  container needs `runAsNonRoot: true` at container level for Kyverno
  `velura-pod-security-nonroot`. After a schema change:
  `kubectl -n streaming-data delete job schema-registry-register` so Flux
  re-creates and re-runs it.

### KFP 7-step banking pipeline `velura_bank_fraud_train` — unblocked and succeeded
- Code in `simulation/kfp/` (`pipeline_bank_fraud.py`, `banking_ml/` library,
  `Dockerfile`, `upload_gold.py`, `export_gold.sh`, `submit.sh`, `README.md`).
- Image `ghcr.io/royal2005-coder/banking-ml-train:1.0.0` (python 3.12-slim +
  pandas/pyarrow/boto3/scikit-learn/xgboost/mlflow-skinny/kfp/redis/psycopg2),
  pushed to GHCR and cosign-signed; every step runs on it with
  `install_kfp_package=False` (no pip at run time).
- Prerequisites applied by `scripts/kubeflow_ml_bootstrap.sh` (idempotent):
  secrets `s3-credentials` (access_key/secret_key from
  `mlpipeline-minio-artifact`) and `feast-credentials` (ml_db_password/
  redis_password from `velura-sim/replay-db`), `ghcr-pull` +
  `imagePullSecrets` on SA `pipeline-runner`, NetworkPolicy
  `velura-sim/kubeflow-ml-ingress` (kubeflow -> pg:5432, redis:6379).
- Data path: gold layer exported from `velura-sim/batch-medallion` to
  `s3://lakehouse/gold` in MinIO (bucket `lakehouse`, uploaded once per batch run
  with `upload_gold.py`); steps exchange only S3 paths + the MLflow run id.
- Steps (all Succeeded on 2 runs): `load-labels` (mature labels
  `event_timestamp < label_as_of - 60d`, starts MLflow run) -> `get-training-data`
  (point-in-time 20-feature contract `velura_bank_fraud_v1`; checks Redis online
  store and Postgres feature DB) -> `validate-data` (9 quality gates) ->
  `time-split` (train/valid/test with 60-day maturity gaps) -> `train`
  (XGBoost, thresholds t_low/t_high on validation) -> `evaluate` (test metrics
  vs the `production` model, promotion gate) -> `register` (MLflow Model
  Registry `velura_bank_fraud_model`, alias challenger/production).
- Reference run (2026-12-20, `label_as_of=2026-10-15`, KFP runs
  `velura-bank-fraud-train-9cwmv` / `-vwcz7`): labels 94,556 (309 frauds),
  training set 93,182 rows / 308 frauds, splits 40,877 / 12,464 / 15,072; test
  PR-AUC 0.0111, ROC-AUC 0.5894, recall@1%FPR 0.0455, precision@t_high 0.0385,
  decline rate 0.17%, step-up rate 0.96%; t_low 0.0201, t_high 0.0416.
  Registry: v1 = `production`, v2 = `challenger` (same metrics — the gate
  requires +0.005 PR-AUC over production, so the second run was not promoted).
  Simulated labels are noisy (base rate 0.33%, PR-AUC ~3.4x lift); a 46-feature
  experiment on the same gold tables gave the same ~0.01 PR-AUC, so the
  20-feature contract is kept.
- Re-run: `simulation/kfp/submit.sh` (compile + upload version + run; add
  `--build` to rebuild/push/sign the image).


## Backups, Vault auto-unseal, scheduled KFP and Strimzi stream (2026-12-20)

- Backups: signed image `ghcr.io/royal2005-coder/velura-backup:1.1.0` (`scripts/backup/`)
  runs as CronJobs `velura-sim/velura-backup` (03:05), `data-platform/velura-backup-mlflow`
  (03:20), `velura-vault/vault-snapshot-backup` (02:10) -> `s3://bankops-delta/backups/velura/<stamp>/`
  with 7-day pruning; `velura-vault/vault-unseal` runs every minute (idempotent, key in
  `vault-custody` Secret). Full runbook: `specs/005-velura-runtime/backup-restore.md`.
- KFP weekly schedule: CronJob `kubeflow/velura-bank-fraud-train` Mon 03:30 Asia/Ho_Chi_Minh,
  submit image signed `velura-kfp-submit:1.0.1` (kfp 2.14.6 + kfp-kubernetes), pipeline script
  from ConfigMap `kfp-pipeline-script` generated from `k8s/data-platform/kfp/pipeline_bank_fraud.py`
  (test-enforced identical to `simulation/kfp/pipeline_bank_fraud.py`). Test run
  `070fb26d-1224-4848-ab66-89043f29848a` Succeeded (15/15 steps), MLflow version 3 -> alias
  `challenger` (production stays v1).
- `phase@stream` now runs against Strimzi Kafka (`velura-kafka-kafka-bootstrap.streaming-data.svc:9092`);
  the in-pod broker and `stream-kafka` PVC are gone. `simulation/stream/batch.py` waits for
  topic leaders after recreating `app_events_replay`/`ato_alerts_cep` (RF=3, min.insync=2,
  retention -1) and uses `sink.transactional-id-prefix=velura-ato-<run>`. Phase 2026-12-20:
  30,000 events, 147 alerts, checkpoint restored, cross-restart takeover alerted.
- `cloudflared-dataplatform` scaled to 2 replicas; outbox-shipper removed from
  `k8s/streaming-data/flink-cep.yaml` and the overlay.
- Memory: DataHub GMS/frontend, OpenSearch, DataHub Kafka, Strimzi Kafka and Schema Registry
  JVM heaps capped (see gap register); after the duplicate-pod cleanup nodes are AI1 ~87-88% /
  kubernet1 ~81-82%.
- Legacy `velura-infra` interval 2m -> 10m via Velura-Angular PR #1403 (`wait: true` kept);
  `velura-root` is suspended so the live object was patched to match.

## Duplicate/redundant pod audit (2026-12-20)

Audit of early-banking workloads left over after centralizing on the data platform.
Goal: remove duplicates / idle leftovers and reclaim node memory without breaking any
simulation phase, serving path or data-platform service.

### Removed / retired

| Item | Where | What was wrong | Action |
| --- | --- | --- | --- |
| `batch-medallion` Deployment (191Mi, 24/7) | `velura-sim` | Simulation medallion Airflow harness that is only needed during the daily `velura-phase@batch` run (and KFP gold export); sat idle ~23h/day | Scaled to 0; `simulation/batch/run.sh` and `simulation/kfp/export_gold.sh` now scale it to 1 and `trap` back to 0 on exit. Verified: batch run `f3a64f27-8795-43fc-baf1-8fd5380e0da6` (16 tables) green, deployment 0/0 afterwards |
| Old KFP Workflows `velura-bank-fraud-train-9cwmv/-j79nw/-pffdm/-vwcz7`, `velura-platform-probe-rs6bw` + 62 completed pods | `kubeflow` | Historical runs and their pods kept forever; latest Succeeded run `velura-bank-fraud-train-cfrts` kept | Deleted |
| Completed Jobs (12 `b2b-leads`, 5 `velura-sim`, 2 `datahub`, 1 `streaming-data`, 2 `observability`, 1 `velura-vault`) and their pods | several | No TTL / history limits on unmanaged Jobs | Deleted; CronJob history limits patched on unmanaged CronJobs: `b2b-leads/*` 1/1, `velura-sim/replay` 1/1 + ttl 3600, `velura-sim/bankops-mirror` 1/1 + ttl 86400, `velura-sim/velura-backup` 2/2. **Caution:** `velura-sim/replay-<n>` Jobs are evidence — `observe/collect.py`, `feast/run.sh`, `training/run.sh` select the latest succeeded one. The deleted one was re-created with `kubectl -n velura-sim create job replay-$(date +%s) --from=cronjob/replay` (`replay-1797771154`, Complete 1/1, 381 authorizations, collector `failed=false`); never delete `replay-*` Jobs |
| PVC `velura-sim/stream-kafka` (768Mi) | `velura-sim` | Leftover of the old in-pod Kafka; no pod referenced it since the stream phase moved to Strimzi | Deleted |
| DataHub heap trim (2nd pass) | `datahub`, `datahub` prerequisites | GMS/frontend/Kafka still over-provisioned after the first cap | GMS `-Xms192m -Xmx384m` 320Mi/896Mi, frontend `-Xms128m -Xmx256m` 192Mi/512Mi, DataHub Kafka `-Xms192m -Xmx256m` 192Mi/512Mi (HelmReleases v4, both True; GMS `/health` 200) |

### Inspected and intentionally kept

- `velura-sim/batch-medallion` image and PVCs stay — it is the medallion runner; only its
  idle replicas are gone. `data-platform/airflow` (LocalExecutor, DAG `velura_bankops_health`)
  is the real platform Airflow and stays running.
- `velura-sim/pg`, `velura-sim/redis`: referenced by replay/Feast/KFP steps; separate from
  `database/postgres` (core Keycloak/Velura) and `risk-hotpath/feast-redis`.
- `risk-hotpath/*` (`auth-gateway`, `scoring-api`, `drift-api`, `feast-redis`,
  `velura-scorer-champion/canary/shadow`) and `bankops-serving/card-fraud-predictor`: active
  serving path (HTTPRoute canary/shadow, alert rules, `simulation/serving/control/verify.sh`).
- `velura` namespace shop app (`velura-api`, `velura-admin`, `storefront`, `admin-erp`): real
  traffic via `velura.royalai.dev` / `admin.royalai.dev`.
- `b2b-leads` CronJobs: active lead-gen crons (career-heartbeat, reply-alert); only
  `discovery-cron` was already suspended.
- `observability/litellm`: referenced by `velura-api` (`LITELLM_API_KEY`), scrape config,
  dashboards and alert rules.
- `aiops-agents` bridges, `auth/keycloak` (live SSO for all subdomains).
- `banking-core/apache-fineract`, `banking-core/keycloak` (legacy), `crawl4ai`,
  `crawlee-worker`, `comfyui`: already 0 replicas.

### Result

- Nodes after cleanup: AI1 ~87-88% (12022Mi), kubernet1 ~81-82% (10802Mi), AWS ~70-75%.
- All 19 Flux Kustomizations applied at `main@d84ae1d` (children True; `velura-fleet` /
  `velura-production` are the aggregating parents and cycle through `Reconciliation in progress`).
- DataHub HelmReleases `datahub` v4 and `prerequisites` v4 True; GMS `/health` 200.
- All 9 data-platform/banking subdomains up: `airflow`, `mlflow`, `kubeflow`, `datahub`,
  `clay`, `career`, `leads-grafana` -> 302 to `auth.royalai.dev`; `bankops` 200;
  `auth` -> 302 `iam-admin`.
- GitOps commit `d84ae1d` — CI `validate` and `validate-iac-gitops` both success.

## DataHub catalog sync (2026-12-20)

DataHub UI was live but had 0 datasets: nothing was feeding the catalog. The
catalog is now populated from the lakehouse lineage snapshot, the Strimzi
topics and the MLflow registry.

### Wiring

- **DataHub token auth disabled** (`global.datahub.metadata_service_authentication.enabled: false`).
  SSO is enforced at the edge (Cloudflare tunnel -> `oauth2-proxy-datahub` ->
  Keycloak role `developer`), so the UI needs no second DataHub login for API
  calls and in-cluster jobs can emit metadata over the REST API without minting
  tokens. GMS stays ClusterIP-only (no `datahub-gms.royalai.dev` route).
  DataHub's own UI login (`datahub`/`datahub`) still works behind SSO.
- **Chart bug workaround**: with auth disabled the chart only emits
  `METADATA_SERVICE_AUTH_ENABLED=false` for the `datahub-system-update` CLI and
  the CLI crashes on startup (first `Could not resolve placeholder
  'DATAHUB_SYSTEM_CLIENT_SECRET'`, then Spring circular bean `entityRegistry`).
  `datahubSystemUpdate.extraEnvs` keeps the CLI auth-enabled using the existing
  `datahub-auth-secrets` secret; GMS ignores the system token because its own
  auth is off. HelmRelease `datahub` reached v9 True.
- **Sync image**: `scripts/datahub-sync/{sync.py,Dockerfile}` — pure stdlib,
  non-root uid 10001, signed `ghcr.io/royal2005-coder/velura-datahub-sync:1.0.1`.
- **CronJob** `datahub/velura-datahub-sync` (`k8s/data-platform/09-datahub-sync.yaml`):
  daily 02:50 Asia/Ho_Chi_Minh, Forbid, TTL 1h, `imagePullSecrets: ghcr-pull`
  (copied from `data-platform`; GHCR packages are private). Reads the snapshot
  from ConfigMap `datahub/velura-catalog-lineage` (optional).
- **Snapshot publisher**: `simulation/catalog/run.sh` (after `ingest.py` writes
  `$HOME/.local/state/velura-catalog/lineage.mcps.jsonl`) updates ConfigMap
  `velura-catalog-lineage` and triggers a Job from the CronJob
  (`datahub-sync-<ts>`). Best effort: the catalog phase does not fail if the
  cluster is unreachable.

### What is emitted

| Entity | Count | Source |
| --- | --- | --- |
| Data platforms (`velura`, `kafka`, `mlflow`, type `OTHERS`) | 3 | `PLATFORMS` in `sync.py` |
| Lakehouse datasets + `upstreamLineage` edges + `datasetProperties` | 17 datasets / 26 edges | lineage snapshot (`simulation/catalog/ingest.py`) |
| Strimzi Kafka topics (`velura.bank.transactions`, `.enriched`, `fraud.alerts`, `fraud.cases`, `feast.online-push`, `app.events`, `ato.alerts.cep`, `dlq`) | 8 | `TOPICS` in `sync.py` (matches `terraform/kafka/main.tf`) |
| MLflow model `velura_bank_fraud_model` | 1 | `MODEL_URN` in `sync.py` |

### Verification

- Catalog phase `f3a64f27-...` triggered `datahub/datahub-sync-1797773939`
  Complete 1/1; log `{"ok": true, "datasets": 17, "lineage_edges": 26,
  "kafka_topics": 8, "ml_models": 1, "failures": [], "failure_count": 0}`.
- OpenSearch: `datasetindex_v2/_count` = 25 (17 lakehouse + 8 topics),
  `mlmodelindex_v2/_count` = 1, `dataplatformindex_v2/_count` = 140 (incl.
  built-in platforms).
- `https://datahub.royalai.dev/` -> 302 to `auth.royalai.dev` (SSO);
  `datahub-gms` is not reachable from the edge.
- Notes / follow-ups: default DataHub local admin is still `datahub`/`datahub`
  (only reachable after SSO); rotate it before exposing the UI to more users.
  DataHub has no NetworkPolicy in its namespace yet (see architecture gap
  register, ba-ailab comparison).

## Hardening round 2 (2026-12-20): tenancy, guardrails, ESO, component split, DataOps

### DataHub release fixed + admin rotated
- HelmRelease `datahub` was rollback-looping: `datahubSystemUpdate.extraEnvs` duplicated
  `METADATA_SERVICE_AUTH_ENABLED` (chart emits it once from global auth=false; SSA rejects
  duplicate env keys). Fix: keep GMS auth disabled, remove the duplicate from values and flip
  `env[0]` of both rendered system-update Jobs to `"true"` via HelmRelease `postRenderers`
  kustomize patches. Release `datahub` v26/v27 deployed, HelmRelease `Ready=True`.
- Default UI login came from the frontend image's JAAS `user.props` (`datahub:datahub`), not
  from MySQL. Created native admin `datahub-admin@royalai.dev` (invite token Admin role +
  `batchAssignRole`), then set `AUTH_JAAS_ENABLED=false`. Verified: old `datahub/datahub` -> 400
  Invalid Credentials; new admin -> 200 and can create invite tokens (Admin role).
  Password stored in Vault kv `velura/datahub/admin`, synced to Secret
  `datahub/datahub-admin-credentials` by ESO.

### Secrets via ESO (no imperative secrets left for the data platform)
- Vault kubernetes-auth roles `eso-data-platform`, `eso-datahub`, `eso-observability` + policies
  scoped to `data-platform/airflow`, `data-platform/ghcr-pull`, `datahub/admin`,
  `datahub/ghcr-pull`, `observability/alertmanager` (`helm-values/velura-vault/configure.sh`).
- Per-namespace ClusterSecretStores `velura-data-platform`, `velura-datahub`,
  `velura-observability` (`helm-values/velura-vault/stores.sh`).
- ExternalSecrets in `k8s/data-platform/10-external-secrets.yaml`: `airflow-secrets`,
  `ghcr-pull` x2 (dockerconfigjson template), `datahub-admin-credentials`,
  `alertmanager-config`. All `SecretSynced=True`, target Secrets owned by their ExternalSecret.
- Note: original imperative `airflow-secrets` values were base64 text literals; Vault now holds
  the decoded literals (Airflow pod restarted to pick them up, 2/2 Running).

### Tenancy, guardrails, network
- `k8s/policies/tenant-guard.yaml`: 4 ValidatingAdmissionPolicy + bindings (`failurePolicy: Fail`,
  `Deny`, match namespaces labelled `velura.io/guard: enforced`): Ingress/HTTPRoute/Certificate
  hosts must match `^([a-z0-9-]+\.)*royalai\.dev$`; Services must be `ClusterIP`. Tested live:
  `evil.example.com` Ingress denied, NodePort Service denied, ClusterIP allowed.
- `k8s/network-policies/datahub-netpol.yaml`: `datahub-allow-matrix` (intra-ns, data-platform
  9002, observability 8080/9002/4319/9200, observability-sec OTLP, DNS, egress 443/6443).
- `k8s/flux-fleet/tenants/data-platform.yaml`: SA `flux-data-platform` + least-privilege
  ClusterRoles (core kinds, kubeflow narrow, cross-ns narrow, observability ESO, namespaces
  patch-only, impersonation for kustomize-controller, flux-system HelmRepository/HelmChart
  cleanup). All data-platform Kustomizations run as this SA.

### Per-component Kustomizations + Airflow DAG repo
- Replaced the two umbrella Kustomizations (`velura-data-platform`, `velura-streaming-data`)
  with `deletionPolicy: Orphan` first (no resource pruning), then:
  `velura-data-platform-{core,airflow,mlflow,kfp,backup,catalog,datahub-sync}`,
  `velura-kafka`, `velura-schema-registry` (+ existing `velura-streaming-operator`), each with
  its own overlay under `k8s/clusters/velura/overlays/`.
- Airflow DAGs moved to `airflow/dags/*.py`; deployment runs `git-sync-dags`
  (`registry.k8s.io/git-sync/git-sync:v4.3.0`, repo main, period 60s, root `/opt/airflow/dags`,
  link `current`), `AIRFLOW__CORE__DAGS_FOLDER=/opt/airflow/dags/current/airflow/dags`.
  Verified: pod 2/2 Running, `airflow dags list` shows `velura_bankops_health` from the git-sync path.
  Contract `dags[].source` updated to `airflow/dags/velura_bankops_health.py`; CI `--check` green.

### DataOps contracts + dbt + alert rules
- `scripts/data-contracts/contracts.py` (generate / `--check` / `--verify-cluster`) with
  `contracts/banking.yaml` (8 topics, 16 datasets, 1 model, 1 DAG) and generated artifacts
  (`contracts/generated/*`, `dbt/models/sources.yml`); CI step `Validate data contracts (--check)`.
- `dbt/` project (dbt-trino profile from env) with staging + marts models; runtime gated on Trino/HMS.
- Alert rules: `observability/alert-rules/velura-data-platform.yaml` +
  `scripts/alert-rules/check.py` (CI step `Validate alert rules`) + `tests/test_alert_rules.py`
  (evaluates the 3 expressions against synthetic samples).
- Diagrams: `docs/architecture/data-platform.{mmd,d2,py,puml}` + interactive
  `velura-data-platform.html`.

### Known follow-ups
- Alert rule ConfigMap still rendered from the foundation observability overlay; migrate when
  observability Kustomization moves into this repo.
- Trino + Hive Metastore, Kafka Connect Iceberg sink, and `restricted` Pod Security enforce
  remain gated on node memory (~80-88% used).

## DataHub catalog sync (2026-12-21)

`velura-datahub-sync` image `1.0.7` is the single catalog publisher for the
banking platform. It registers 11 data platforms (velura, kafka, mlflow, trino, hive, s3,
dbt, airflow, git, spark, flink) and publishes the 17 lakehouse
datasets + 26 lineage edges, 14 Kafka topics, the MLflow model, the Airflow
DAG/task with CDC inputs, the dbt staging model with lineage, the GitOps
repository and the S3 container.

DataHub runs with `METADATA_SERVICE_AUTH_ENABLED=false` (SSO is enforced at
the oauth2-proxy edge), so the UI actor is `urn:li:corpuser:__datahub_system`;
without ownership on that actor the "Your Assets" page appears empty even
though global search has data. The `admin` corpuser is also an owner.
A 1.0.5 sync reports `project_assets: 12`, `platforms: 11`, `cdc_lineage_edges: 6`,
`flows: 2`, `jobs: 2`, `tags: 1`, `containers: 1`, `dbt_models: 1`, `git_repos: 1`
and `failure_count: 0`.

Flink CEP runs via the embedded Flink SQL client in `simulation/stream/run.sh`
(the operator HelmRelease is in GitOps but not applied); it is registered as a
dataFlow/dataJob with `velura.app.events → velura.ato.alerts.cep` lineage.
Spark is present as the PySpark batch medallion job, not as a long-running
cluster. Each CDC topic is linked to its Iceberg bronze table via the
`cdc_topic_urn()` helper (strips `core_banking_` before building the topic URN).

### Flink CEP replay verification (2026-12-21)

`simulation/stream/run.sh` completed against production Kafka: 30,000 app
events replayed, 147 CEP alerts emitted, checkpoint restored across restart,
`ato_cep` consumer lag 0, `session_mismatches: 0`. The embedded Flink SQL
client is the real execution mode; no Flink Operator is deployed.
