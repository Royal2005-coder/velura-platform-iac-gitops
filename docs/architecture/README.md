# Velura Data Platform — architecture & diagram-as-code suite

`banking-fraud-platform.html` is the professional reference-style deliverable (layered bands, detailed service cards, colored flow legend, producer/DataOps/consumer model). `velura-data-platform.html` is the interactive node/canvas version: a self-contained
interactive canvas (clickable nodes, layer filters, animated data flow, gap
overlay) with no external dependencies — open it directly in any browser.

The `diagrams/` directory holds the full diagram-as-code suite (every tool
requested: Mermaid, D2, LikeC4, Excalidraw, Draw.io / Next AI Draw.io,
PlantUML/C4, mingrammer `diagrams`, React Flow / xyflow) plus the comparison
with the reference architecture learned from tonomyx / ba-ailab:

| Tool | File | Purpose |
| --- | --- | --- |
| Professional reference style | `banking-fraud-platform.html` (+ `diagrams/mermaid/banking-fraud-platform.mmd`) | Layered "card fraud platform" canvas matching the supplied reference image |
| Interactive (self-contained) | `velura-data-platform.html` | Primary presentation canvas (offline, clickable) |
| React Flow / xyflow | `diagrams/reactflow/index.html` | Live interactive canvas (React Flow v12 via CDN) |
| Mermaid | `diagrams/mermaid/*.mmd` | GitHub/VS Code docs, `mermaid-to-excalidraw` input |
| D2 | `diagrams/d2/*.d2` | High-quality static SVG/PNG (`d2 --layout elk`) |
| LikeC4 | `diagrams/likec4/velura.c4` | C4 model-as-code + generated views |
| Excalidraw | `diagrams/excalidraw/velura-data-platform.excalidraw` | Whiteboard-editable source |
| Draw.io / Next AI Draw.io | `diagrams/drawio/velura-data-platform.drawio` | mxGraph XML (draw.io / diagrams.net) |
| PlantUML / C4 | `diagrams/plantuml/*.puml` | Component/C4-style diagram |
| mingrammer diagrams | `diagrams/mingrammer/generate.py` | Icon-style Python diagram generator |

Legacy single-file sources `data-platform.{mmd,d2,puml,py}` are kept in sync as
short entry points; the authoritative, expanded sources live under `diagrams/`.

## Reading the architecture

| Layer | Components | Essence |
| --- | --- | --- |
| L1 Edge | Cloudflare Tunnel ×2, oauth2-proxy ×7, Keycloak, Traefik/HTTPRoute | One public entry, SSO, no NodePort/LoadBalancer |
| L2 GitOps | GitHub IaC repo, vendored `ctx` context-as-code, Flux fleet (system/data-platform/banking/aiops), Vault+ESO, Kyverno, Admission Guard (VAP) | Git is the source of truth; each project has its own controllers and least-privilege tenant SA |
| L3 Contracts (DataOps) | `contracts/banking.yaml` → `contracts/generated/kafka-topics.yaml` (8 topics, 8 JSON schemas), generator + `--check` in CI, dbt sources generated | Contract is the single source: topic, schema, Iceberg sink and dbt source are generated and drift-checked |
| L4 Streaming | Strimzi Kafka KRaft (3 brokers, RF3/minISR2), 8 KafkaTopic CRs, Schema Registry 7.7.0, Flink CEP, Kafka Connect `velura-iceberg-sink` + 7 IcebergSinkConnectors | Event backbone that lands directly into the lakehouse |
| L5 Lakehouse | SeaweedFS S3 `s3://lakehouse`, Hive Metastore 3.1.3 + Postgres 16, Trino 468 (Iceberg `hive_metastore` catalog, native S3), dbt-trino 1.12 CronJob, bootstrap CronJob | Open table format + SQL federation + tested transformations on Trino |
| L6 Orchestration/ML/Catalog | Airflow 2.10.5 (git-sync DAGs), MLflow 2.19 + backup, KFP 2.5 + weekly fraud-training CronJob, DataHub v1.10 + sync CronJob, backup CronJobs | Batch orchestration, model lifecycle, catalog/lineage, recovery |
| L7 Serving | banking-core, risk-hotpath scorers champion/canary/shadow, bankops-serving, aiops-agents+litellm, Velura shop | Hot-path fraud scoring and AIOps |
| L8 Observability | VictoriaMetrics, vmalert (foundation) + `vmalert-data-platform` (3 data-platform rules), Alertmanager, Loki/Alloy, Grafana/BankOps | Metrics, alerts owned by the producing project, logs, dashboards |
| L9 Foundation | k3s nodes (kubernet1, ai1, aws witness), Vault, local-path PVC + S3, cert-manager, PSA restricted | Capacity, secrets custody, storage, TLS, pod hardening |

## DataOps contract → Trino/dbt flow (the core of the platform)

1. A contract in `contracts/banking.yaml` declares topic, schema, sink table and
   dbt model metadata.
2. `scripts/contracts.py --generate` writes `contracts/generated/kafka-topics.yaml`
   and dbt sources; `--check` in CI fails if generated files drift from contracts.
3. The `streaming-kafka` overlay attaches the generated KafkaTopic CRs; Strimzi
   creates the 8 topics; Schema Registry registers the 8 JSON schemas.
4. Kafka Connect (`velura-iceberg-sink`) runs 7 IcebergSinkConnectors (control
   commits every 30s, worker `offset.flush.interval.ms=10s`) that commit events
   into Iceberg tables in `lakehouse.banking` on SeaweedFS S3 via Hive Metastore.
5. Trino exposes the `lakehouse` Iceberg catalog; the dbt-trino CronJob
   `velura-dbt-banking` (git-sync + dbt `build`) builds staging and marts in
   `lakehouse.analytics` / `lakehouse.analytics_banking_marts`.
6. Verified live (2026-12-20): 3 test events produced to `velura.app.events`
   were committed to `lakehouse.banking.app_events` and read back through Trino;
   dbt build `PASS=5 ERROR=0`; marts `card_txn_daily`,
   `fact_transaction_enriched` queryable; bootstrap seeded 9 banking tables.

## Status of previously open items (closed 2026-12-20)

1. **Trino + Hive Metastore + runtime dbt** — deployed in `11-lakehouse.yaml` /
   `12-dbt.yaml` / `13-lakehouse-bootstrap.yaml`; HMS S3A via ESO-templated
   `hive-site.xml` (Vault-rendered secret), Trino native S3 filesystem, dbt
   CronJob Complete `PASS=5 ERROR=0`.
2. **Kafka Connect Iceberg sink** — KafkaConnect Ready + 7/7 connectors Ready;
   end-to-end produce → Iceberg commit → Trino SELECT verified.
3. **Contracts attached to overlay** — `contracts/generated/kafka-topics.yaml`
   is included by `k8s/clusters/velura/overlays/streaming-kafka`; 8/8 topics
   match the contract via `--verify-cluster`.
4. **Pod Security `enforce: restricted`** — enabled on `data-platform`,
   `datahub`, `kserve`, `kubeflow`, `velura-sim`; 0 non-compliant workload
   templates across all five (verified live); `psa-workloads` overlay remediates
   the two external workloads (KFP cache-deployer, velura-sim redis). Note:
   these three ML namespaces deliberately do not carry `velura.io/guard:
   enforced` because the tenant guard denies non-ClusterIP Services and kubeflow
   needs the `mlflow` ExternalName alias.
5. **Alert-rule ConfigMap owned by the data-platform repo** — new overlay
   `observability-alert-rules` + Flux Kustomization `velura-observability-alert-rules`
   renders `velura-data-platform-alert-rules` in `observability`; a dedicated
   `vmalert-data-platform` Deployment (same datasource/notifier, own netpols)
   evaluates the 3 rules and logs `group "velura-data-platform" started`.
   The legacy copy of the same group inside the foundation `velura-alert-rules`
   ConfigMap (owned by the old Velura-Angular repo) remains until that repo's
   observability overlay is retired; identical labels make Alertmanager dedupe
   the two evaluations.

## Remaining known gaps / risks

- **KFP runtime workflow pods under restricted PSA**: KFP system pods and the
  weekly submit CronJob are compliant, but a live pipeline run (Argo workflow
  pods generated from the compiled pipeline) has not yet been exercised after
  enforcing `restricted` on `kubeflow`; the next weekly run (or a manual test
  run) should confirm the pipeline step containers get a compliant
  securityContext.
- **Legacy duplicate alert group** in the foundation ConfigMap until
  Velura-Angular's observability overlay is trimmed (see item 5 above).
- **Kubeflow manifests are not in this repo**: only the PSA remediation overlay
  for `cache-deployer-deployment` is owned here; a kubeflow reinstall with
  upstream manifests would drop that patch and drift until Flux re-applies it.
- **Single replicas** for Trino coordinator, Hive Metastore, Airflow and MLflow
  (memory-constrained 2-node worker capacity: kubernet1 ~11.5/15 GiB used, ai1
  ~10.6/16 GiB requests); kubernet1 had a transient load/OOM-pressure incident
  on 2026-12-20 17:26–17:38 UTC (node NotReady ~10 min) which recovered on its
  own and left airflow-postgres needing a pod restart.
- **Zero-replica legacy workloads** left untouched (no resource usage):
  `ai-staging/ai-worker`, `odoo-verify/*`, `velura-staging/*`,
  `video-studio/comfyui`, `banking-core/apache-fineract|keycloak`,
  `observability/dcgm-exporter`, `velura-sim/batch-medallion`.

## Kafka UI and context-as-code (added 2026-12-21)

- **Redpanda Console** (`k8s/streaming-data/kafka-console.yaml`, pinned digest
  `sha256:da36b5c6…`) is deployed in `streaming-data` with its own default-deny
  allow-list. It is configured via ConfigMap `kafka-console-config` (`CONFIG_FILEPATH`)
  because Console's env-var mapping cannot express `schemaRegistry` and
  `connect.clusters`. Verified: connected to 3 brokers / 17 topics, schema
  registry subjects returned, 1 Connect cluster reachable. SSO via
  `oauth2-proxy-kafka-console` (`k8s/data-platform/14-kafka-console-auth.yaml`,
  `kafka.royalai.dev`); one remote Cloudflare tunnel ingress rule remains to be
  added in the Cloudflare dashboard.
- **ctx context-as-code** is vendored from `ba-ailab/tools/ctx` into
  `tools/ctx/`; `.ctx-gate-paths` + `.github/workflows/ctx-context-ci.yml`
  enforce `Decision:`/`Reversible:`/`Oracle:` trailers on gated changes, and
  `ctx for <path>` compiles active decisions for agents. See `docs/context-as-code.md`.
- Legacy cleanup (dramahub, bi-dss, ai-staging, odoo-verify, velura-staging)
  is documented in `docs/cleanup/legacy-cleanup-2026-12-21.md`; `risk-hotpath`
  was verified active and kept as the banking consumer/serving layer.

## Reference architecture learned from tonomyx / ba-ailab (read-only)

`diagrams/README.md` compares the reference (GitLab IaC + Flux/Argo, data
contracts, Kafka + Connect, Iceberg lakehouse, Trino + dbt, Airflow,
MLflow/KFP/KServe, catalog/lineage, policy guardrails, tenant isolation) with
what Velura implemented, what was intentionally adapted (GitHub + Flux, Vault,
Strimzi KRaft, SeaweedFS S3, DataHub, KFP, k3s) and what remains.
