# Backup & restore runbook (data platform)

All backups run in-cluster as Kubernetes CronJobs from the signed image
`ghcr.io/royal2005-coder/velura-backup:1.1.0` (built from `scripts/backup/`),
write to the SeaweedFS S3 gateway `http://bankops-seaweed.velura-sim.svc.cluster.local:9000`
on node **ai1** (off the kubernet1 node that hosts Postgres/Vault), bucket
`s3://bankops-delta`, prefix `backups/velura/<UTC stamp>/`, and keep 7 days
(`BACKUP_RETENTION_DAYS=7`, pruned by `scripts/backup/s3.py prune`).

| CronJob | Namespace | Schedule (Asia/Ho_Chi_Minh) | Contents |
|---|---|---|---|
| `velura-backup` | `velura-sim` | daily 03:05 | `pg_dump -Fc` of `sim-pg` (velura-sim), `airflow-pg`, core Keycloak (`keycloak`) and Velura (`velura`) databases; `kfp-mysql.sql.gz` (KFP `mlpipeline`/`cachedb`/`metadb`); mirror of MinIO bucket `lakehouse` (gold + ML runs, 115 objects / ~53 MB); `manifest.json` + `SHA256SUMS` |
| `velura-backup-mlflow` | `data-platform` | daily 03:20 | `mlflow-data.tar.gz` (tar of the `mlflow-data` PVC: SQLite tracking DB + model artifacts) + `mlflow-SHA256SUMS` |
| `vault-snapshot-backup` | `velura-vault` | daily 02:10 | `vault operator raft snapshot save` + `inspect`, gzipped `vault-raft.snap.gz` + `vault-SHA256SUMS` |
| `vault-unseal` | `velura-vault` | every minute | not a backup: idempotent auto-unseal (submits the Shamir key only when `sealed=true`; exits non-zero if Vault status cannot be read) |

Secrets used (created by `scripts/backup/bootstrap.sh`, never in git):

- `velura-sim/velura-backup`: `PG_SIM_*`, `PG_AIRFLOW_*`, `PG_CORE_*`, `S3_SRC_*` (MinIO), `S3_DST_*` (SeaweedFS).
- `data-platform/velura-backup-s3`: `S3_ACCESS_KEY`, `S3_SECRET_KEY` (+ endpoint/bucket).
- `velura-vault/vault-custody`: `VAULT_TOKEN`, `VAULT_UNSEAL_KEY`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`
  (pushed from the operator DPAPI custody file with `scripts/backup/push_vault_custody.ps1`).

Network: `velura-backup-egress` / `velura-backup-ingress-pg` / `velura-backup-ingress-seaweed`
(velura-sim), `velura-backup-ingress-postgres` (database), `velura-vault-backup-egress`
and `velura-vault-backup-ingress` (velura-vault) open only the ports required above.
Fresh pods can hit a ~1 s k3s network-policy ipset sync race; the scripts wait for TCP
reachability and retry instead of failing on the first refused connection.

## Manual run and verification

```bash
# run any backup now
kubectl -n velura-sim create job --from=cronjob/velura-backup backup-manual-$(date +%s)
kubectl -n data-platform create job --from=cronjob/velura-backup-mlflow mlflow-backup-manual-$(date +%s)
kubectl -n velura-vault create job --from=cronjob/vault-snapshot-backup vault-snapshot-manual-$(date +%s)
kubectl -n velura-vault create job --from=cronjob/vault-unseal vault-unseal-manual-$(date +%s)

# check results
kubectl -n velura-sim logs job/<name>
kubectl -n data-platform logs job/<name>
kubectl -n velura-vault logs job/<name>
```

Verified 2026-12-20: `backup-test-5`, `mlflow-backup-test-2`, `vault-snapshot-test-3`
and `vault-unseal-test-1` all Completed; objects present under
`s3://bankops-delta/backups/velura/20261220T115308Z/` (MLflow) and
`.../20261220T115711Z/` (full backup + Vault snapshot).

Listing / downloading from S3 with the helper baked into the image:

```bash
python3 /opt/backup/s3.py ls backups/velura/
python3 /opt/backup/s3.py get backups/velura/<stamp>/sim-pg.dump /tmp/sim-pg.dump
```

## Restore procedures

### Postgres (sim-pg, airflow-pg, core Keycloak/Velura)

```bash
kubectl -n velura-sim exec -i deploy/pg -- pg_restore --list < sim-pg.dump      # inspect TOC first
kubectl -n velura-sim exec -i deploy/pg -- psql -U simulation -d postgres -c \
  "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='simulation' AND pid<>pg_backend_pid()"
kubectl -n velura-sim exec -i deploy/pg -- psql -U simulation -d postgres -c "DROP DATABASE IF EXISTS simulation_restore"
kubectl -n velura-sim exec -i deploy/pg -- psql -U simulation -d postgres -c "CREATE DATABASE simulation_restore"
kubectl -n velura-sim exec -i deploy/pg -- pg_restore -U simulation -d simulation_restore --no-owner < sim-pg.dump
# validate, then swap names (or restore in place with --clean --if-exists during a maintenance window)
```

Core databases live on `database/postgres` (users `keycloak`, `velura`), Airflow on
`data-platform/airflow-postgres` (`airflow`). Use the same `pg_restore` flow with the
matching credentials.

### KFP MySQL

```bash
gunzip -c kfp-mysql.sql.gz | kubectl -n kubeflow exec -i deploy/mysql -- mysql -uroot -p"$MYSQL_ROOT_PASSWORD"
```

### MLflow PVC

```bash
kubectl -n data-platform scale deploy/mlflow --replicas=0
kubectl -n data-platform cp mlflow-data.tar.gz <pod>:/tmp/  # or run a helper pod mounting the PVC
kubectl -n data-platform run mlflow-restore --rm -i --image=ghcr.io/royal2005-coder/velura-backup:1.1.0 \
  --overrides='{"spec":{"containers":[{"name":"r","image":"ghcr.io/royal2005-coder/velura-backup:1.1.0","command":["bash","-c","tar -C /data -xzf /tmp/mlflow-data.tar.gz"],"volumeMounts":[{"name":"d","mountPath":"/data"},{"name":"t","mountPath":"/tmp"}]}],"volumes":[{"name":"d","persistentVolumeClaim":{"claimName":"mlflow-data"}},{"name":"t","emptyDir":{}}]}}'
kubectl -n data-platform scale deploy/mlflow --replicas=1
```

### Vault Raft snapshot

The snapshot contains all KV data and unseal keys are held outside the cluster. On a
fresh Vault instance (or the same one after data loss):

```bash
kubectl -n velura-vault exec -i vault-0 -- sh -c 'gunzip > /tmp/raft.snap' < vault-raft.snap.gz
kubectl -n velura-vault exec vault-0 -- vault operator raft snapshot restore -force /tmp/raft.snap
kubectl -n velura-vault exec vault-0 -- vault status        # must be sealed=false, HA active
kubectl -n velura-vault create job --from=cronjob/vault-unseal vault-unseal-restore-$(date +%s)
```

Break-glass if the auto-unseal key is unavailable: on the workstation run
`Velura-Vault.ps1 -Action Unseal` with the DPAPI custody file
(`%LOCALAPPDATA%\VeluraVault\vault-k3s.dpapi`).

### MinIO lakehouse mirror

Objects are copied under `backups/velura/<stamp>/minio/lakehouse/...` (only objects not
already present with the same size are copied, so re-running is idempotent). Restore
selected prefixes back into `s3://lakehouse` with `s3.py put` or `mc cp` from a pod
that can reach both S3 endpoints.

## Notes / limits

- No Velero/K8up: PVC snapshots are replaced by logical dumps + tar + raft snapshot
  because the cluster uses local-path storage on two single-disk nodes. Rebuilding a
  node still requires re-applying the GitOps manifests, then restoring the data above.
- `outbox-s3-shipper` was retired (no producer existed in `banking-core`); the gold
  batch path and the daily MinIO mirror cover the lakehouse.
- The legacy `velura-infra` Kustomization is `wait: true` (platform contract) with a
  10-minute interval (PR #1403); the ~2-minute health-check stall that transiently
  flapped `velura-production`'s `dependsOn` now happens every 10 minutes instead of
  every 2. `velura-root` is suspended, so the interval was also patched directly on
  the live `velura-infra` object; unsuspend `velura-root` when Flux ownership of the
  legacy root is resumed.
