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
- Vault unseal (after reboot): on the workstation run `Velura-Vault.ps1 -Action Unseal`; custody file is DPAPI-encrypted at `%LOCALAPPDATA%\VeluraVault\vault-k3s.dpapi`.
- Vault snapshot: `Velura-Vault.ps1 -Action Snapshot` (writes DPAPI snapshot next to custody).
- ExternalSecret refresh: annotate with `externalsecrets.external-secrets.io/force-sync=<epoch>`; all six should be `SecretSynced=True`.
- Dashboard check: `https://bankops.royalai.dev/metrics.json` must match `127.0.0.1:18749/metrics.json`.

## Known residual risks / next work
1. No scheduled PVC/PG backup yet (replay, pg, batch-delta, feast-data, bankops-seaweed, predictor-v021).
2. Vault is a single replica with manual Shamir unseal; after host reboot it stays sealed until the operator unseals.
3. Node memory headroom is thin (AI1 ~92% used, kubernet1 ~82%); the KFP pipeline runs with <=4Gi step limits, but new heavy workloads cannot be scheduled without adding a node or pausing more workloads.
4. Alerts live only in watchdog JSON/journal; no Alertmanager rule or dashboard staleness badge yet.
5. The KFP banking pipeline `velura_bank_fraud_train` is run manually (`simulation/kfp/submit.sh`); it is not yet on a schedule (see data-platform-architecture.md gap register).

## Data platform
See `specs/005-velura-runtime/data-platform.md` for Airflow, MLflow, Kubeflow Pipelines and DataHub endpoints, SSO, tunnel and restore instructions.
