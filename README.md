# VELURA Platform IaC, K3s Zero-Trust GitOps & Databricks Lakehouse (`M1`)

This module implements Milestone M1 of the **VELURA Hybrid Cloud Banking MLOps** platform:

- **K3s Zero-Trust GitOps (`k8s/`):** Flux CD GitOps managing the 6 canonical namespaces (`flux-system`, `banking-core`, `risk-hotpath`, `streaming-data`, `aiops-agents`, `observability-sec`), Default-Deny + Allow-List `NetworkPolicy` matrix, External Secrets Operator + HashiCorp Vault, Kyverno admission & Cosign policies, CloudNativePG + Barman PITR, Shadow/Canary `HTTPRoute`, RTX 4060 `rtx4060-llm-host` Endpoint bridge, and Grafana/Prometheus/Alertmanager/Coroot/OTel observability.
- **Terraform AWS Infrastructure (`terraform/`):** Customer-Managed VPC, S3 Gateway Endpoint, KMS CMK, Cross-Account IAM for Databricks, NAT Gateway cost guardrails, and `var.enable_emulator_compat` support for `aws-emulator`.
- **Databricks Lakehouse (`databricks/`):** Databricks Asset Bundle (`velura_dev`, `velura_stg`, `velura_prod`), Cluster Policies (`autotermination_minutes <= 15`, `max_workers <= 4`, `SPOT_WITH_FALLBACK`), Lakeflow Jobs, Lakehouse Monitoring, and AI/BI Executive Dashboard (`*.lvdash.json`) covering Statistical/Business Health and the 8-group model degradation matrix.
- **AWS Emulator Harness (`src/velura_aws_mock/`, `scripts/start_aws_emulator.sh`):** `aws-emulator`-protocol-compatible local test server and subprocess-scoped TLS wrapper (`VELURA_EMULATOR_CA_BUNDLE`) that never mutates the host proxy `AWS_CA_BUNDLE`.
