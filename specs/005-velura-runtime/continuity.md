# BankOps simulation continuity runbook

Goal: keep the synthetic loop (replay → journal → features → retrain → serve → publish) running unattended without silent stalls. No auto-promotion, no cloud writes.

## Scheduled cadence (host `kubernet1`, systemd user timers)
| Loop | Trigger | Cadence |
| --- | --- | --- |
| Replay job | K8s CronJob `velura-sim/replay` | hourly :07 |
| KServe parity | `velura-kserve-parity.timer` | hourly :11 |
| Feast materialization | `velura-phase@feast.timer` | hourly :18 |
| Evidence / replay safety | `velura-evidence.timer` | hourly :30 |
| Bridge reconcile | `velura-bridge.timer` | 00/06/12/18 :13 |
| Batch medallion + catalog | `velura-phase@batch.timer` | daily 02:22 |
| Stream / support | `velura-phase@stream.timer`, `@support.timer` | daily 04:22 / 05:22 |
| Shadow retrain (candidate only) | `velura-training.timer` | 00/06/12/18 :25 |
| Metrics publish | `velura-collect.timer` | every 5 min |
| Continuity watchdog | `velura-watchdog.timer` | every 5 min |

## Watchdog (`simulation/observe/watchdog.py`)
Writes `~/.local/state/velura-observe/watchdog.json` (`ok`, `issues`) and logs one JSON line per run. Checks:
- metrics age vs cadence (replay/feast 70 min, bridge/shadow 8 h, batch/stream 30 h)
- failed `velura-*` user units; restarts only safe units (`velura-observe`, `velura-collect.timer`, `velura-aws-mock`, `bankops-tunnel`)
- replay CronJob suspended (evidence service does this on a failed replay job — never auto-resumed)
- node MemoryPressure / DiskPressure and Vault sealed state

## Failure semantics
- `velura-evidence` suspends the replay CronJob if the newest `replay-*` job is Failed; inspect the job, fix, then `kubectl -n velura-sim patch cronjob replay --type=merge -p '{"spec":{"suspend":false}}'`.
- `training/run.sh` only runs between :11 and :40 (exit 75 otherwise), shares `/tmp/velura-phase.lock` with batch/stream/support, deadline 300 s, writes `training/report.json` + `training/.artifacts/<sha>.ubj`, `promoted=false` always.
- Phase jobs are bounded (35 min timeout) and idempotent; the dashboard `metrics.json` only shows committed aggregates.

## Operator runbooks
- Vault unseal: CronJob `velura-vault/vault-unseal` runs every minute and unseals only when `sealed=true` (key in `velura-vault/vault-custody` Secret, pushed from the DPAPI custody file). Break-glass: on the workstation run `Velura-Vault.ps1 -Action Unseal`; custody file is DPAPI-encrypted at `%LOCALAPPDATA%\VeluraVault\vault-k3s.dpapi`.
- Vault snapshot: CronJob `velura-vault/vault-snapshot-backup` daily 02:10 -> `s3://bankops-delta/backups/velura/<stamp>/vault-raft.snap.gz` (manual `Velura-Vault.ps1 -Action Snapshot` still works for an off-cluster copy).
- Backups: `velura-backup` (03:05), `velura-backup-mlflow` (03:20), `vault-snapshot-backup` (02:10); restore runbook `specs/005-velura-runtime/backup-restore.md`.
- KFP weekly training: CronJob `kubeflow/velura-bank-fraud-train` Mon 03:30 Asia/Ho_Chi_Minh (after batch + bankops mirror); manual run `kubectl -n kubeflow create job --from=cronjob/velura-bank-fraud-train <name>`.
- ExternalSecret refresh: annotate with `externalsecrets.external-secrets.io/force-sync=<epoch>`; all six should be `SecretSynced=True`.
- Dashboard check: `https://bankops.royalai.dev/metrics.json` must match `127.0.0.1:18749/metrics.json`.

## Known residual risks / next work
1. Backups cover databases (sim-pg, airflow-pg, core keycloak/velura), KFP MySQL, MLflow PVC, Vault raft snapshot and the MinIO lakehouse mirror; the local-path PVCs for replay/feast/bankops-seaweed/predictor are rebuilt from GitOps + those restores (no Velero/K8up snapshot). Runbook: `backup-restore.md`.
2. Vault is still a single replica, but auto-unseal (every minute) removes the manual unseal after restarts; a replica loss still interrupts secret sync until the pod restarts.
3. Node memory headroom improved after JVM heap caps and the 2026-12-20 duplicate-pod cleanup (AI1 ~87-88%, kubernet1 ~81-82%; was 88-91% / 87-91%); still thin, add a node or pause workloads before new heavy projects. `velura-sim/batch-medallion` is 0 replicas when idle and only comes up during `phase@batch` / KFP export.
4. Alerts live only in watchdog JSON/journal; no Alertmanager rule or dashboard staleness badge yet.
5. KFP training is scheduled weekly (CronJob `velura-bank-fraud-train`, Mon 03:30 Asia/Ho_Chi_Minh); `simulation/kfp/submit.sh` remains for ad-hoc runs.
6. `velura-infra` (legacy, 124 resources, `wait: true`) reconciles every 10m (PR #1403, was 2m); its ~2-minute health-check pass still makes `velura-production` briefly show `False dependency`. `velura-root` is suspended, so `velura-infra`'s interval was also patched live.

## Data platform
See `specs/005-velura-runtime/data-platform.md` for Airflow, MLflow, Kubeflow Pipelines and DataHub endpoints, SSO, tunnel and restore instructions.
