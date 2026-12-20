# Velura Data Platform — Production Reference Architecture (K3s Hybrid)

Status: living document · Last updated: 2026-12-20
Scope: shared data platform on the Velura K3s hybrid cluster; first consuming
project is **banking (Velura BankOps)**, the same blueprint is reused for every
following project.

![Velura data platform blueprint](./data-platform-blueprint.svg)

## 1. Why this architecture

The platform is a single K3s cluster spanning three nodes
(`kubernet1` + `ai1` on-prem, `ip-172-31-9-210` on AWS) with deliberately
separated concerns:

- **Streaming-first** (Kafka KRaft) for banking events, because fraud/ATO
  detection is a real-time hot path.
- **Batch + ML** (Airflow, Kubeflow Pipelines, MLflow) for reconciliation,
  retraining and model governance.
- **Catalog + lineage** (DataHub) so every topic, table and model is
  discoverable and auditable.
- **SSO everywhere** (Keycloak + oauth2-proxy + Cloudflare tunnel) — no
  service is exposed without an authenticated edge.
- **GitOps only** (Flux fleet per project) — the cluster converges from the
  repository; manual `kubectl` is for break-glass only.
- **Guardrails** (Kyverno, NetworkPolicy default-deny, ResourceQuota,
  External Secrets + Vault) sized for two 14 GiB nodes plus a 2 GiB AWS node.

## 2. Layered reference architecture

```
+--------------------------------------------------------------------------------------+
| L1  ACCESS & EDGE        Cloudflare DNS + tunnel velura-dataplatform                 |
|                          oauth2-proxy x7 -> Keycloak realm velura (OIDC, aud mapper) |
+--------------------------------------------------------------------------------------+
| L2  GITOPS CONTROL       GitHub main -> GitHub Actions CI -> Flux fleet              |
|                          flux-system (foundation) | flux-data-platform |             |
|                          flux-banking | flux-aiops (isolated instances)              |
+--------------------------------------------------------------------------------------+
| L3  STREAMING BACKBONE   Terraform -> KafkaTopic CRs -> Strimzi Topic Operator       |
|                          Kafka 3.8 KRaft, 3 brokers, RF=3, min.insync=2              |
|                          8 velura.* topics + DLQ, Schema Registry (planned)          |
+--------------------------------------------------------------------------------------+
| L4  BATCH, ML & CATALOG  Airflow 2.10 + Postgres | KFP 2.5 | MLflow 2.19             |
|                          DataHub 1.10 (GMS/frontend/OpenSearch/MySQL) | MinIO S3     |
+--------------------------------------------------------------------------------------+
| L5  SERVING & HOT PATH  banking-core | risk-hotpath (auth-gateway, drift-api,       |
|                          feast-redis, ...) | CEP/ATO alerting                        |
+--------------------------------------------------------------------------------------+
| L6  OBSERVABILITY/AIOPS  Prometheus/Grafana (BankOps) | Alertmanager | watchdog +     |
|                          training timers | aiops-agents                              |
+--------------------------------------------------------------------------------------+
| L7  PLATFORM FOUNDATION  K3s hybrid nodes | Vault + ESO | Kyverno | NetworkPolicies | |
|                          ResourceQuotas | local-path PVCs | Cloudflare tunnel         |
+--------------------------------------------------------------------------------------+
```

### L1 Access & Edge
- Dedicated Cloudflare tunnel `velura-dataplatform`
  (`data-platform/cloudflared-dataplatform`) with proxied CNAMEs for
  `airflow`, `mlflow`, `kubeflow`, `datahub`, `clay`, `career`,
  `leads-grafana` under `*.royalai.dev`.
- One `oauth2-proxy` per host (`data-platform/oauth2-proxy-*`) using Keycloak
  realm `velura`, client `oauth2-proxy`, `--allowed-role=developer`.
  The Keycloak clients carry an `oidc-audience-mapper` so access tokens have
  `aud=oauth2-proxy` (without it oauth2-proxy rejects `aud=account`).
- Verified: all 7 hosts return `302 -> https://auth.royalai.dev/realms/velura/...`.

### L2 GitOps control plane — Flux fleet
See section 7 for the full fleet design. Summary: one Flux instance per
project namespace (`flux-data-platform`, `flux-banking`, `flux-aiops`) plus
the `flux-system` foundation instance. The fleet topology itself is managed
by the `velura-fleet` Kustomization (`k8s/flux-fleet`).

### L3 Streaming backbone (namespace `streaming-data`)
- **Operator**: Strimzi 0.43.0 HelmRelease (`k8s/streaming-data/operator`),
  reconciled by `velura-streaming-operator` (`wait: true` so CRDs exist before
  Kafka CRs are applied).
- **Cluster**: `velura-kafka`, Kafka 3.8.0 KRaft, KafkaNodePool
  `velura-kraft-pool` with 3 combined controller+broker nodes (spread across
  `kubernet1` and `ai1`), 10 Gi local-path PVC per broker, JVM
  `-Xms384m -Xmx512m`, requests 250m/512Mi, limits 1/1Gi.
- **Durability**: `default.replication.factor=3`,
  `min.insync.replicas=2`, `transaction.state.log.replication.factor=3`,
  `auto.create.topics.enable=false`, `unclean.leader.election.enable=false`,
  `compression.type=producer`, 7-day retention.
- **Entity Operator**: Topic Operator + User Operator (2/2 Running).
- **Topics** provisioned by Terraform (`terraform/kafka`, hashicorp/kubernetes
  provider creating `KafkaTopic` CRs, run via `scripts/kafka-topics-apply.sh`):

  | Topic | Partitions | Purpose |
  |---|---|---|
  | `velura.bank.transactions` | 6 | raw core-banking transaction events |
  | `velura.bank.transactions.enriched` | 6 | enriched transactions for analytics/ML |
  | `velura.fraud.alerts` | 3 | fraud alert events |
  | `velura.fraud.cases` | 3 | case-management events |
  | `velura.feast.online-push` | 3 | online feature store push |
  | `velura.app.events` | 6 | application/user events |
  | `velura.ato.alerts.cep` | 3 | account-takeover CEP alerts |
  | `velura.dlq` | 3 | dead-letter queue |

- **Schema Registry** (`schema-registry` Deployment) exists in the overlay but
  stays at 0 replicas: image `ghcr.io/royal2005-coder/schema-registry:7.7.0`
  returns 404. Until it is built, topic contracts are versioned in git and
  consumers must tolerate additive JSON fields.

### L4 Batch, ML & catalog
- **Airflow 2.10.5** (namespace `data-platform`): `airflow` webserver/scheduler
  + `airflow-postgres`; DAG `velura_bankops_health`; tuned to
  `webserver.workers=1`, parallelism 2, request 384Mi / limit 1280Mi (was
  OOMKilled at 1536Mi). `airflow-secrets` is created imperatively (not in git).
- **Kubeflow Pipelines 2.5.0** (namespace `kubeflow`): standalone install,
  15/15 pods; UI behind oauth2-proxy; ExternalName service `mlflow` in
  `kubeflow` points at `mlflow.data-platform.svc.cluster.local` so pipeline
  components can reach MLflow by in-cluster DNS. Probe pipeline run
  `46e85786-871b-41ec-909b-20ab0c85edd9` SUCCEEDED.
- **MLflow 2.19.0** (namespace `data-platform`): tracking + model registry,
  `--workers=1`, request 192Mi / limit 640Mi, backed by local-path PVC.
- **MinIO** (namespace `kubeflow`): S3-compatible object store for KFP
  artifacts and lakehouse data (`bitnamilegacy/minio:2025.7.23-debian-12-r5`).
- **DataHub v1.10.0** (namespace `datahub`): GMS + frontend only (actions/AI/cron
  disabled for RAM), single-node OpenSearch 2.19.5, internal KRaft Kafka 3.6.1,
  MySQL 8.0.40; HelmReleases `prerequisites` (0.3.1) and `datahub` (1.1.16)
  managed by Flux from `helm-values/datahub`.

### L5 Serving & hot path (banking project)
- `banking` namespace: core banking APIs (`auth-gateway`, ...).
- `risk-hotpath` namespace: `auth-gateway`, `drift-api`, `feast-redis` and
  related risk services that consume `velura.*` topics and online features.
- `aiops-agents` namespace: AIOps agents / agentops services.

### L6 Observability & AIOps
- Prometheus + Grafana (`leads-grafana` host), BankOps dashboard at
  `https://bankops.royalai.dev`.
- Host systemd timers on `kubernet1`: `velura-watchdog` (5 min health loop),
  `velura-training` (shadow retrain 00/06/12/18:25, candidate only).
- Alerting via Alertmanager; simulation continuity runbook in `continuity.md`.

### L7 Platform foundation
- K3s hybrid nodes: `kubernet1` (~13.4 GiB), `ai1` (~13.9 GiB),
  `ip-172-31-9-210` (~1.9 GiB). Current utilization ~85% AI1, ~77% kubernet1,
  ~71% AWS.
- Vault + External Secrets Operator (secrets synced into namespaces;
  `velura-secrets` Kustomization from OCIRepository `velura-config`).
- Kyverno policy `velura-pod-security-nonroot` (Enforce) — all VELURA
  workloads must set `runAsNonRoot: true` and `allowPrivilegeEscalation: false`.
- NetworkPolicies: default-deny in `flux-system`; explicit allow-matrix in
  `streaming-data` (Kafka 9092/9093, KRaft 9090/9091, Entity Operator, plus
  explicit egress ipBlock to the Kubernetes API 443/6443).
- ResourceQuotas per namespace (e.g. `streaming-data` limits 6Gi / requests 3Gi).
- Storage: `local-path` PVCs (Kafka 10Gi × 3, MLflow, Airflow Postgres,
  DataHub volumes, etc.).

## 3. Banking data flow

1. **Ingest**: core banking publishes transaction events to
   `velura.bank.transactions` (idempotent producer, acks=all).
2. **Enrich**: stream job enriches transactions (customer, merchant, device
   context) and writes `velura.bank.transactions.enriched`.
3. **Detect**: fraud rules/CEP read enriched stream, emit `velura.fraud.alerts`,
   `velura.fraud.cases`, `velura.ato.alerts.cep`; failures land in `velura.dlq`.
4. **Serve**: `risk-hotpath` services (`drift-api`, `feast-redis`) consume
   features pushed on `velura.feast.online-push` and expose risk decisions.
5. **Batch**: Airflow DAGs validate BankOps health/replay totals; hourly replay,
   parity and evidence timers keep simulation and production consistent.
6. **Train & govern**: KFP pipeline reads lakehouse data (MinIO/S3), trains
   fraud model, logs metrics/artifacts to MLflow; shadow retrain timer produces
   a candidate only; promotion is explicit. DataHub catalogues topics, jobs,
   datasets and models for lineage.

## 4. Standards & conventions

- **Namespaces**: one namespace per bounded context (`data-platform`,
  `datahub`, `streaming-data`, `kubeflow`, `banking`, `risk-hotpath`,
  `aiops-agents`, `production`, ...). Namespaces are the quota and policy unit.
- **Repo layout**:
  - `k8s/<component>/` — base manifests;
  - `k8s/clusters/velura/overlays/<project>/` — live overlays (patches, replicas);
  - `helm-values/<chart>/` — HelmRelease + values kustomize bases;
  - `terraform/<capability>/` — infrastructure-as-code (e.g. `terraform/kafka`);
  - `k8s/flux-fleet/` — per-project Flux instances + sync definitions;
  - `scripts/` — idempotent operational scripts (`kafka-topics-apply.sh`).
- **CI gates** (`.github/workflows/data-platform-ci.yml`): `kustomize build`
  for data-platform, streaming-data, streaming-data-operator and flux-fleet
  overlays; `kubeconform -strict -ignore-missing-schemas`; `terraform fmt -check`
  and `terraform validate`.
- **Promotion**: PR -> CI -> merge to `main` -> Flux artifact -> project Flux
  instance reconciles. Staging uses `velura-staging` (branch
  `feature/KAN-32-integrated-commerce`); production uses `main`.
- **Secrets**: never in git. Vault is the source of truth; External Secrets
  and the OCIRepository `velura-config` deliver them; imperative cluster-only
  secrets (`airflow-secrets`) are documented in the runbook.
- **Kafka conventions**:
  - topic name `velura.<domain>.<event>` (singular event, plural stream);
  - 6 partitions for high-volume transaction/event topics, 3 for alerts/DLQ;
  - RF=3, min.insync=2, producer compression, no auto-create;
  - topic definitions change only through `terraform/kafka` (never manually);
  - DLQ `velura.dlq` with documented replay procedure.
- **Images**: pull from `ghcr.io`; pin by digest/tag in overlays; no `:latest`.
- **Resource hygiene**: every Deployment has requests/limits; new components
  must fit node headroom (~2 GiB per 14 GiB node reserve) and be added to the
  capacity table in `data-platform.md`.

## 5. Operating model (DataOps / MLOps / AIOps)

| Practice | Cadence / trigger | Tooling | Runbook |
|---|---|---|---|
| DataOps — topic provisioning | on change (PR) | Terraform `terraform/kafka`, Strimzi Topic Operator | `data-platform.md` |
| DataOps — pipeline health | every 5 min (watchdog), DAG schedule | Airflow `velura_bankops_health`, host watchdog timer | `continuity.md` |
| DataOps — replay & parity | hourly timers, daily batch | BankOps replay jobs, parity/evidence reports | `continuity.md` |
| MLOps — experiment tracking | every training run | MLflow + KFP | `data-platform.md` |
| MLOps — shadow retrain | 00/06/12/18:25 | `velura-training` systemd timer -> candidate only | `continuity.md` |
| MLOps — promotion | manual/approved | MLflow model registry + candidate gate | `data-platform.md` |
| AIOps — anomaly/alerting | continuous | `aiops-agents`, Alertmanager, Grafana | `data-platform.md` |
| SRE — GitOps drift | every 1–5 min | Flux fleet (`velura-fleet` + project instances) | this doc §7 |
| SRE — secrets rotation | on demand | Vault + ESO | `data-platform.md` |

Definition of done for a data product (pipeline/topic/model):
1. Topic/dataset declared in Terraform or manifest and merged;
2. producer/consumer code with DLQ handling and idempotency;
3. contract (schema + semantics) documented in repo;
4. Airflow/KFP job wired with alerting and evidence output;
5. DataHub metadata/lineage registered;
6. runbook entry + SLO (freshness, error rate) recorded.

## 6. Security & reliability controls

- **Identity**: Keycloak SSO at every ingress; role `developer`; service
  accounts for machine-to-machine (client credentials).
- **Pod security**: Kyverno non-root + no privilege escalation + drop caps;
  seccomp `RuntimeDefault`.
- **Network**: default-deny plus explicit allow lists; Kafka API/Controller
  ports limited to namespace peers; API server egress via explicit ipBlock.
- **Secrets**: Vault, ESO; no plaintext secrets in public git repo.
- **Capacity**: per-namespace ResourceQuota; pause non-critical workloads
  (`crawl4ai`, `crawlee-worker`, `velura-career-discovery-cron`,
  `ai-staging/ai-worker`, `video-studio/comfyui`) recorded in
  `~/.local/state/velura-platform/paused-workloads.json`.
- **Reliability**: single-replica controllers self-heal via Deployment restart;
  Kafka RF=3 tolerates one broker loss; databases, MLflow PVC and Vault are
  backed up daily to S3 (`specs/005-velura-runtime/backup-restore.md`).

## 7. Flux fleet — per-project isolation

### 7.1 Topology

| Instance | Namespace | Controllers | Watches | Owns |
|---|---|---|---|---|
| `flux-system` (foundation + shared) | `flux-system` | source-controller, helm-controller (`watch-all-namespaces=true`), kustomize-controller (`watch-all-namespaces=false`) | shared sources/Helm releases + flux-system Kustomizations | namespaces, network-policies, observability-sec, secrets, policies, legacy roots, `velura-fleet` |
| `flux-data-platform` | `flux-data-platform` | source-controller + kustomize-controller (`watch-all-namespaces=false`) | own namespace only | `velura-streaming-operator`, `velura-streaming-data`, `velura-data-platform` |
| `flux-banking` | `flux-banking` | source-controller + kustomize-controller | own namespace only | `velura-banking-core`, `velura-risk-hotpath` |
| `flux-aiops` | `flux-aiops` | source-controller + kustomize-controller | own namespace only | `velura-aiops-agents` |

Each project instance has its own `GitRepository` (`velura-platform` in its
namespace) and its own `source-controller`, so a failed fetch, bad commit or
crashing controller in one project cannot block another project. Project
Kustomizations intentionally have **no `dependsOn` on foundation
Kustomizations** (cross-namespace `dependsOn` is not supported); transient
ordering issues are handled by `retryInterval: 1m`. Within a project,
`dependsOn` is kept where CRDs must exist first
(`velura-streaming-data` -> `velura-streaming-operator`).

Why not a single Flux instance: with one controller set, every Kustomization
shares the same reconcile queue and the dependency chain
(`namespaces -> network-policies -> observability-sec -> secrets/policies ->
apps`) gates every downstream project: one stalled or failing dependency
shows up as `False dependency` across the whole cluster (this happened during
earlier pushes). The fleet removes that domino effect. Flux controllers are
stateless (state is in CRDs/etcd), so a controller pod crash only pauses
reconciliation for that project until the Deployment restarts it; workloads
already running are never affected by a Flux outage.

The fleet itself is declared in `k8s/flux-fleet` and applied by the
`velura-fleet` Kustomization in `flux-system`. Bootstrap/upgrade is idempotent:
`kubectl apply -k k8s/flux-fleet` plus applying
`k8s/clusters/velura/flux-system/gotk-sync.yaml`; the foundation
kustomize-controller must run with `--watch-all-namespaces=false` and each
project instance likewise (all stored in the generated instance manifests).

### 7.2 Adding a new project (e.g. `payments`)

1. Create the namespace + guardrails in the `namespaces` overlay (quota,
   network policy, Kyverno labels).
2. Add manifests under `k8s/payments/` and an overlay
   `k8s/clusters/velura/overlays/payments/`.
3. Generate the Flux instance:
   `flux install --export --namespace=flux-payments --components=source-controller,kustomize-controller`,
   strip CRDs + `allow-webhooks`, set `--watch-all-namespaces=false`, small
   resource limits -> `k8s/flux-fleet/instances/payments.yaml`.
4. Add `k8s/flux-fleet/syncs/payments.yaml` with its own `GitRepository` and
   Kustomizations (no cross-project `dependsOn`).
5. Add both files to `k8s/flux-fleet/kustomization.yaml`; CI validates them.
6. If the project needs topics, add them to `terraform/kafka` and apply with
   `scripts/kafka-topics-apply.sh`.
7. Add Keycloak client/redirect URIs, an oauth2-proxy instance and a
   Cloudflare tunnel hostname; verify 302 -> Keycloak.
8. Register metadata in DataHub, add dashboard/alert rules, update capacity
   table and runbook.

## 8. Gap register & roadmap

| Gap | Impact | Next action |
|---|---|---|
| ~~Schema Registry image 404 (0 replicas)~~ **closed 2026-12-20** | — | 1 replica Running on signed mirror `ghcr.io/royal2005-coder/schema-registry:7.7.0`; 8 JSON schemas codified in `k8s/streaming-data/schemas/` and registered by Job `schema-registry-register`; DNS egress + `enableServiceLinks: false` fixes |
| ~~KFP 7-step `train_fraud_model` gated~~ **closed 2026-12-20** | — | `velura_bank_fraud_train` runs natively on the lakehouse: `simulation/kfp/` (code + signed `banking-ml-train:1.0.0`), `scripts/kubeflow_ml_bootstrap.sh` (secrets `s3-credentials`/`feast-credentials`, `ghcr-pull`, `kubeflow-ml-ingress`); 2 runs Succeeded, MLflow `velura_bank_fraud_model` v1 production / v2 challenger |
| ~~No PVC/DB backup~~ **closed 2026-12-20** | — | CronJobs `velura-sim/velura-backup` (daily 03:05: pg_dump sim/airflow/core-keycloak/core-velura, KFP MySQL dump, MinIO lakehouse mirror, manifest+SHA256), `data-platform/velura-backup-mlflow` (03:20: MLflow PVC tar.gz), `velura-vault/vault-snapshot-backup` (02:10: raft snapshot + inspect) using signed `velura-backup:1.1.0`, S3 `s3://bankops-delta/backups/velura/<stamp>/`, retention 7d; test jobs Complete; runbook `backup-restore.md` |
| ~~Manual Vault unseal~~ **closed 2026-12-20** (1 replica remains) | — | CronJob `velura-vault/vault-unseal` every minute unseals only when `sealed=true` (key in `vault-custody` Secret, never in git; exits non-zero if Vault status unreadable); verified `vault sealed=False (no action)`. Single replica is still a restart-time dependency; break-glass in `continuity.md` |
| ~~Single Cloudflare tunnel connector~~ **closed 2026-12-20** | — | `data-platform/cloudflared-dataplatform` runs 2/2 replicas (Cloudflare load-balances connectors); `k8s/data-platform/05-cloudflared-tunnel.yaml` |
| ~~Flink `phase@stream` in-pod broker~~ **closed 2026-12-20** | — | `simulation/stream/pod.yaml` has only `flink` + `replay`; `run.sh`/`batch.py` default to `velura-kafka-kafka-bootstrap.streaming-data.svc:9092`, NetworkPolicy `stream-cep-egress`; topics `app_events_replay`/`ato_alerts_cep` recreated per run with RF=3/min.insync=2 and verified ISR 3/3. Phase 2026-12-20: 30,000 events, 147 CEP alerts (18 takeover / 83 blocked_takeover / 46 split_transfers), checkpoint `chk-3` restored, cross-restart takeover alerted, 0 session mismatches |
| ~~Outbox S3 shipper at 0 replicas~~ **closed 2026-12-20** | — | Retired: no producer ever existed in `banking-core`; Deployment removed from `k8s/streaming-data/flink-cep.yaml`, overlay patch removed, GitOps test asserts it is absent. Gold batch + daily MinIO mirror cover the lakehouse |
| ~~KFP pipeline not on a schedule~~ **closed 2026-12-20** | — | CronJob `kubeflow/velura-bank-fraud-train` weekly Mon 03:30 Asia/Ho_Chi_Minh (after batch 02:22 + bankops mirror 02:55), `concurrencyPolicy: Forbid`, deadline 900s; script from ConfigMap `kfp-pipeline-script` generated from `k8s/data-platform/kfp/pipeline_bank_fraud.py` (byte-identical to `simulation/kfp/`); submit container signed `velura-kfp-submit:1.0.1` (kfp 2.14.6 + kfp-kubernetes), ML steps `banking-ml-train:1.0.0`. Test job Succeeded, KFP run `070fb26d-…` 15/15 steps Succeeded, MLflow `velura_bank_fraud_model` v3 -> alias `challenger` (production stays v1) |
| ~~Thin memory headroom~~ **mitigated 2026-12-20** | — | JVM heap caps + idle-pod cleanup: DataHub GMS `-Xms192m -Xmx384m` (320Mi/896Mi), frontend `-Xms128m -Xmx256m` (192Mi/512Mi), OpenSearch `-Xms384m -Xmx512m` (512Mi/1Gi), DataHub Kafka `-Xms192m -Xmx256m` (192Mi/512Mi); Strimzi Kafka 384Mi/768Mi `-Xms256m/-Xmx384m`; Schema Registry `-Xmx256m` 320Mi/512Mi. `velura-sim/batch-medallion` scaled to 0 when idle (only up during `phase@batch`/KFP export). Removed: unused `velura-sim/stream-kafka` PVC (768Mi), 5 old KFP workflows + 62 completed KFP pods, 23 completed Jobs, CronJob history limits on unmanaged CronJobs. Nodes: AI1 ~87-88% (was 88-91%), kubernet1 ~81-82% (was 87-91%). Still thin: add a node before new heavy workloads. See `data-platform.md` §"Duplicate/redundant pod audit (2026-12-20)" |
| Legacy `velura-infra` flaps `velura-production` every 2m | transient `False dependency` display only | PR #1403 (Velura-Angular `develop` -> `main`): `interval: 2m -> 10m` with `wait: true` kept (contract test); `velura-root` is suspended so the interval was patched on the live `velura-infra` too. Flap frequency cut 5x; root cause is the ~2-minute health-check pass over 124 legacy resources |

## 9. Related runbooks

- `specs/005-velura-runtime/data-platform.md` — deployment/ops details,
  Kafka/Strimzi troubleshooting, Terraform topics, Flux CI/CD.
- `specs/005-velura-runtime/continuity.md` — simulation continuity, watchdog,
  training timers, Vault break-glass.
- `specs/005-velura-runtime/tasks.md` / `checklist.md` — delivery status.
- `simulation/kfp/README.md` — banking KFP pipeline (`velura_bank_fraud_train`),
  ML image build/sign, gold upload, run and verification.
- `scripts/kubeflow_ml_bootstrap.sh` — KFP secrets, `ghcr-pull` on
  `pipeline-runner`, `velura-sim/kubeflow-ml-ingress` NetworkPolicy.
