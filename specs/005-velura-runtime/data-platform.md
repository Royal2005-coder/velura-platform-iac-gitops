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
| https://clay.royalai.dev | velura-clay.b2b-leads:8000 | B2B enrichment UI |
| https://career.royalai.dev | velura-career-hub.b2b-leads:8010 | Career hub UI |
| https://leads-grafana.royalai.dev | velura-b2b-grafana.b2b-leads:3000 | B2B Grafana |
| https://bankops.royalai.dev | host systemd tunnel (bankops-tunnel.service) | unchanged, public read-only dashboard |

## SSO architecture

- Keycloak realm `velura`, issuer https://auth.royalai.dev/realms/velura.
- Client `oauth2-proxy` (confidential, standard flow). Explicit redirect URIs
  `https://<host>/oauth2/callback` are registered for all 7 hosts above.
  Wildcard `https://*.royalai.dev/oauth2/callback` does NOT work in Keycloak
  (wildcards are only valid at the end of the URI), so add each new host explicitly.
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
  JVM heaps capped (see gap register); nodes now AI1 86% / kubernet1 81%.
- Legacy `velura-infra` interval 2m -> 10m via Velura-Angular PR #1403 (`wait: true` kept);
  `velura-root` is suspended so the live object was patched to match.
