# Dự án 01 — Banking Card Fraud MLOps trên Velura Data Platform

> Dự án production đầu tiên chạy trên nền tảng dữ liệu Velura (k3s HA, GitOps, DataOps contract-first).
> Trạng thái kiểm chứng: **2026-12-21 01:35 +07:00** · GitOps commit `c748d48` · toàn bộ Flux Kustomization `True`.

## 1. Tóm tắt điều hành

Banking Card Fraud là một **data product hoàn chỉnh** theo mô hình tham chiếu tonomyx / ba-ailab:
**Producer → DataOps (contract + catalog) → Streaming/Lakehouse → ML/Consumer**, mọi thành phần đều được quản trị bằng GitOps, có kiểm chứng live và có cảnh báo vận hành.

- **1 contract duy nhất** (`contracts/banking.yaml`) sinh ra 8 Kafka topic, 8 JSON schema, 7 Iceberg sink, dbt sources và DAG contract; CI `--check` chặn drift.
- **Streaming end-to-end**: Strimzi Kafka KRaft 3 broker (RF3/minISR2) → Kafka Connect Iceberg sink 7 connector → Iceberg trên SeaweedFS S3 → Hive Metastore → Trino 468 → dbt-trino.
- **ML lifecycle**: KFP 7 bước (load labels → training data → validate → time split → train XGBoost → evaluate → register), MLflow registry `velura_bank_fraud_model`, serving champion/canary/shadow trong `risk-hotpath`, drift/evaluation qua `drift-api`.
- **DataOps & quan sát**: DataHub catalog + lineage, 3 alert rules riêng của data-platform, Redpanda Console Kafka UI (17 topic / 8 schema subject), Grafana/Loki/VictoriaMetrics.
- **Bảo mật**: Vault + ESO, Kyverno cosign, admission guard, Pod Security `restricted` trên 5 namespace, tenant RBAC least-privilege, context-as-code `ctx` cho quyết định kiến trúc.

## 2. Kiến trúc theo mô hình Producer → DataOps → Consumer

```text
PRODUCER                DATAOPS                         LAKEHOUSE / ML                         CONSUMER
banking-core     →   contracts/banking.yaml     →   Kafka → Connect → Iceberg S3     →   risk-hotpath scorers
app/channel events   generate topics/schemas         Hive Metastore → Trino 468          champion/canary/shadow
risk-hotpath alerts  CI --check + DataHub lineage    dbt-trino marts + tests             scoring-api / decision
                     DataHub catalog (25 datasets)   KFP → MLflow → model registry       bankops dashboard / drift-api
```

Sơ đồ chi tiết: `docs/architecture/banking-fraud-platform.html` (bản phong cách reference) và
`docs/architecture/velura-data-platform.html` (bản interactive).

## 3. Data contracts — nguồn sự thật duy nhất

| Topic | Partitions | Replicas | Retention | Owner | Vai trò |
| --- | ---: | ---: | --- | --- | --- |
| `velura.bank.transactions` | 6 | 3 | 7 ngày | banking-core | Giao dịch thẻ từ core banking |
| `velura.bank.transactions.enriched` | 6 | 3 | 7 ngày | banking-core | Giao dịch làm giàu customer/card/merchant |
| `velura.fraud.alerts` | 3 | 3 | 30 ngày | risk-hotpath | Cảnh báo gian lận thời gian thực |
| `velura.fraud.cases` | 3 | 3 | 30 ngày | risk-hotpath | Hồ sơ case cho analyst |
| `velura.feast.online-push` | 3 | 3 | 1 ngày | risk-hotpath | Đẩy feature online vào Feast Redis |
| `velura.app.events` | 6 | 3 | 3 ngày | banking-core | Event ứng dụng cho replay/CEP |
| `velura.ato.alerts.cep` | 3 | 3 | 7 ngày | risk-hotpath | Cảnh báo account-takeover từ Flink CEP |
| `velura.dlq` | 3 | 3 | 14 ngày | platform-team | Dead-letter queue |

- Tất cả topic: `min.insync.replicas=2`, nén `producer`, segment 256MiB.
- Schema JSON đăng ký trên Schema Registry 7.7.0 (8 subject `*-value`).
- Sinh tự động: `contracts/generated/kafka-topics.yaml` được gắn vào overlay `streaming-kafka`; CI chạy `contracts.py --check` + `--verify-cluster`.

## 4. Lakehouse & dbt trên Trino

**Banking schema (9 bảng seed + 1 bảng streaming):**
`app_events`, `dim_card`, `dim_customer`, `dim_date`, `dim_merchant`, `fact_transaction`,
`feat_card_txn_stats_daily`, `label_transaction`, `stg_customers`, `stg_transactions`.

**dbt-trino (`velura-dbt-banking`, CronJob 02:15 hằng ngày):**

| Model | Schema | Mô tả |
| --- | --- | --- |
| `stg_transactions` | `analytics` | Staging view trên bảng silver |
| `card_txn_daily` | `analytics_banking_marts` | Aggregate giao dịch thẻ theo ngày (test `not_null`) |
| `fact_transaction_enriched` | `analytics_banking_marts` | Fact join `dim_customer` + `dim_card` cho fraud analytics |

- Chạy `dbt build` qua git-sync + image `ghcr.io/royal2005-coder/velura-dbt-trino:1.12.0`.
- Kiểm chứng mới nhất: **PASS=5 WARN=0 ERROR=0** (3 models + 2 data tests), chạy 12.5 giây.
- Trino: Iceberg catalog `lakehouse` (Hive Metastore 3.1.3 + Postgres 16), native S3 tới `s3://lakehouse`; đã hạ heap 1Gi + metaspace 320m + query memory 600MB để ổn định dưới limit 2Gi (0 restart sau khi sửa).

## 5. Streaming & CEP

- Kafka Connect `velura-iceberg-sink`: 7 connector `IcebergSinkConnector` (`iceberg-app-events`, `iceberg-ato-alerts-cep`, `iceberg-bank-transactions`, `iceberg-bank-transactions-enriched`, `iceberg-feast-online-push`, `iceberg-fraud-alerts`, `iceberg-fraud-cases`) — **7/7 READY**.
- Kiểm chứng end-to-end: 3 event test trên `velura.app.events` được commit vào `lakehouse.banking.app_events` và đọc lại bằng Trino (`count = 3`).
- Flink CEP (`phase@stream`): phát hiện ATO (takeover, blocked_takeover, split_transfers) và ghi `ato.alerts.cep`.
- Redpanda Console: **17 topic**, **8 schema subject**, 1 Connect cluster; debug message/offset/lag trực quan qua UI (SSO `kafka.royalai.dev`, chờ thêm ingress rule Cloudflare).

## 6. ML lifecycle (KFP → MLflow → Serving)

**KFP pipeline `velura_bank_fraud_train` — 7 bước, ảnh ký `banking-ml-train:1.0.0`:**
`load_labels → get_training_data → validate_data → time_split → train (XGBoost) → evaluate → register`.

- Chạy theo lịch CronJob `velura-bank-fraud-train` (Mon 03:30 Asia/Ho_Chi_Minh) trong `kubeflow`, submit image `velura-kfp-submit:1.0.1`.
- MLflow 2.19: experiment `velura_banking_fraud`, model `velura_bank_fraud_model`, alias `challenger` / `production`; backup CronJob `velura-backup-mlflow`.
- Serving (`risk-hotpath`, 7/7 pod Ready): `velura-scorer-champion`, `velura-scorer-canary`, `velura-scorer-shadow`, `scoring-api`, `auth-gateway`, `drift-api`, `feast-redis`; endpoint `/v1/models/velura_m01_card_fraud_xgb` trả lời 200.
- `bankops-serving/card-fraud-predictor` + BankOps dashboard cho vận hành; `drift-api` theo dõi drift/PSI.

## 7. DataOps, catalog & observability

- **DataHub v1.10**: 25 dataset (17 lakehouse + 8 topic), 26 lineage edge, 1 ML model; CronJob `velura-datahub-sync` 02:50; GMS `/health = 200`, pods dưới PSA restricted.
- **Airflow 2.10.5**: DAG `velura_bankops_health` (hourly) sync từ repo qua sidecar `git-sync-dags`; health `200`, 2/2 container.
- **Alerts** (vmalert-data-platform, 3 rule): `DataPlatformJobFailed`, `DataPlatformCronJobStale`, `DataPlatformWorkloadUnavailable` — nguồn ConfigMap `velura-data-platform-alert-rules` thuộc repo này.
- **Metrics/logs**: VictoriaMetrics + Grafana + Loki/Alloy.

## 8. Bảo mật & governance

- Secrets qua Vault + ESO (`lakehouse-secrets`, `hive-metastore-site`, `airflow-secrets`, `ghcr-pull`, `oauth2-proxy-platform-credentials`, `cloudflared-dataplatform-token`).
- Pod Security `restricted` enforced: `data-platform`, `datahub`, `kserve`, `kubeflow`, `velura-sim`; 0 workload template non-compliant.
- Kyverno verify cosign trên namespace zero-trust; Admission Guard 4 VAP (host allowlist, ClusterIP-only Service).
- Tenant SA `flux-data-platform` least-privilege; `ctx` context-as-code gate trong CI (trailer `Decision/Rejected/Reversible/Oracle`).

## 9. Vận hành — lịch chạy & lệnh nhanh

| Việc | Lịch / lệnh |
| --- | --- |
| dbt build trên Trino | CronJob `data-platform/velura-dbt-banking` 02:15; test tay: `kubectl -n data-platform create job dbt-test-$(date +%s) --from=cronjob/velura-dbt-banking` |
| Lakehouse bootstrap | `data-platform/bootstrap-*` (idempotent) |
| DataHub sync | CronJob `datahub/velura-datahub-sync` 02:50 |
| KFP fraud training | CronJob `kubeflow/velura-bank-fraud-train` Mon 03:30 |
| Backup | `velura-backup-mlflow`, `velura-vault/vault-snapshot-backup`, `velura-sim/velura-backup` |
| Trino SQL | `kubectl -n data-platform exec deploy/trino -- curl ... /v1/statement` (không chạy `trino` CLI trong container — gây OOM) |
| Kafka UI | `kubectl -n streaming-data port-forward svc/kafka-console 8080:8080` (khi chưa có DNS Cloudflare) |

## 10. Bằng chứng kiểm chứng live (2026-12-21)

| Hạng mục | Kết quả |
| --- | --- |
| Flux Kustomizations | `flux-data-platform` **14/14 True**, `flux-system` **12/12 True** |
| Pods | Toàn cluster không có pod non-ready; Trino 0 restart, Airflow 2/2 |
| Trino | schemas `banking`, `analytics`, `analytics_banking_marts`; `app_events=3`, `fact_transaction_enriched=4`, `card_txn_daily=2` |
| dbt | `PASS=5 WARN=0 ERROR=0` (job test `dbt-verify-*` Complete) |
| Kafka Connect | KafkaConnect Ready, **7/7 connector Ready** |
| Kafka UI | 17 topic, 8 schema subject, 1 Connect cluster |
| MLflow | health 200, model `velura_bank_fraud_model`, experiment `velura_banking_fraud` |
| Serving | 6/6 deployment `risk-hotpath` Ready (1/1) |
| CI | Gate 1 + data-platform-ci + ctx gate đều success trên commit mới nhất |

## 11. Việc còn lại (không chặn dự án, cần biết để vận hành chuẩn)

1. Thêm ingress rule `kafka.royalai.dev → oauth2-proxy-kafka-console:4180` trên Cloudflare tunnel dashboard.
2. Chạy thử 1 KFP pipeline thật sau khi `kubeflow` enforce `restricted` để xác nhận workflow pods có securityContext compliant (CronJob submit đã compliant).
3. Gỡ nhóm alert `velura-data-platform` trùng trong ConfigMap nền `velura-alert-rules` (repo Velura-Angular cũ) khi overlay đó được retire.
4. Các service stateful chạy 1 replica (Trino, Hive Metastore, Airflow, MLflow) do giới hạn RAM 2 worker; nếu cần HA thật nên bổ sung node hoặc tách worker.
5. Cập nhật `contracts/banking.yaml` là nguồn duy nhất: mọi thay đổi topic/schema/sink phải qua `--generate` + `--check` và commit có trailer `ctx`.
