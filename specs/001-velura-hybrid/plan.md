# VELURA hybrid rollout — 001
## Review matrix and controls
Blocker FR1: change dev bucket to velura-dev-lakehouse, never access it without ownership proof. Verify CLI profile velura, existing workspace host and user, catalog velura_dev, resolved SQL parameter and private bundle root. No production changes.
Blocker FR2: select only jobs.velura_uc_ddl_bootstrap for plan/deploy with CLI, no run, no schedules or clusters. Reject deletes, unrelated changes or an unsupported selector. Keep existing warehouse stopped. No AWS provisioning or control-plane tolerations.
Blocker SC1: tests/test_databricks_jobs.py checks synthetic Medallion counts locally only. Before any cloud ETL run require explicit nonempty fixture, persisted output readback and run ID; DDL is not ETL proof.
Major FR3: run deterministic synthetic binary fraud training via scripts/gpu_smoke.py on AI1 trainenv and kubernet1 only if CUDA works. Fail on absent CUDA or nondecreasing loss; report devices separately. No driver changes without sudo.
Major FR4: restore velura-vault-store through its owning GitOps source, require both ExternalSecrets Ready before gateway rollout. Preserve healthy replicas. Stop on readiness regression; revert only affected namespace release to last healthy Flux revision. Record scoped rollback in quickstart.
## Verification
Run strict dev validation, selected plan, deploy and summary, read warehouse state, scoped pytest bundle/jobs, static checks and GPU smoke. No live transaction until secret recovery. Preserve blocked tasks.
## Binding readiness decisions
Use CLI v1.30.0 profile velura, dbc-95c80245-0a59.cloud.databricks.com and gianth23406@st.uel.edu.vn, /Workspace/Users/<that user>/.bundle/velura-lakehouse-mlops/velura_dev. Change only dev target bucket. Require --select jobs.velura_uc_ddl_bootstrap and one create, zero changes/deletes. Record job ID and STOPPED before/after.
T004/T005: use tests/test_databricks_jobs.py transactions and labels as of 2026-12-09T00:00:00Z. Read --output-json from run-specific temporary directory: silver 2, dedup 1, quarantine 1, labeled 1, immature 1, positive 1. No cloud execution approved.
T006/T007: AI1 ~/trainenv/bin/python, kubernet1 python3, torch seed 42, 512x8 Gaussian synthetic transactions, linear binary classifier, 50 SGD steps on CUDA. Emit JSON device and finite decreasing losses or nonzero status per host.
T009/T010: read-only only. Future approval required for any Vault, Flux or gateway change and any transaction. Record last healthy revisions of velura-secrets and velura-risk-hotpath. Require both named secrets in quickstart, ready replicas equal desired and app health within 300s; on failure revert only affected change in Git after approval.
## Convergence evidence
T002 strict validation passed, plan 1 create, 17 excluded. T003 blocked: ten files uploaded, jobs/create HTTP 403 PERMISSION_DENIED, organization cancelled or not active yet. No job ID. Require workspace admin reactivation before retrying selected plan. T004: 8 bundle/jobs tests passed. Ruff passed. T006 AI1 RTX 4060 CUDA loss 0.795863 → 0.266132. T007 kubernet1 missing torch and kernel module; apt simulation would remove old module, requires maintenance approval. T008 AWS inventory denied and compute not approved. T010 Vault store InvalidProviderConfig, no rollout. T005 cloud run not authorized. No end-to-end pass.

## Recovery verification — supersedes prior T003 status
T003 complete. Job 329274349711655, authorized single DDL run 585302628494264 SUCCESS. Six expected tables visible in velura_dev; warehouse STOPPED. No ETL authorization. T007 use ~/.venvs/velura-cuda/bin/python scripts/gpu_smoke.py; torch 2.8.0+cu126 installed, host driver still required. Vault health 200 but Kubernetes login rejects role external-secrets. AWS DescribeInstances denied.

## T007 recovery verified
Driver 595.112.07, RTX 4060, CUDA loss 0.795863 → 0.266132. K3s exposes one GPU per physical node. A temporary scheduled pod requesting one GPU on kubernet1 returned RTX 4060 and was removed. FS watcher limit 512 persisted in /etc/sysctl.d/90-velura-inotify.conf. No reboot performed. Vault still rejects external-secrets role.
