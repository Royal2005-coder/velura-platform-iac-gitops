# Ansible automation for the Velura data platform

Ansible playbooks are the operational control plane for the card-fraud-platform
CDC pipeline. They are executed by the **Ansible Semaphore** service deployed in
`data-platform` (`k8s/data-platform/15-ansible-semaphore.yaml`, UI at
`https://ansible.royalai.dev` behind Keycloak SSO via oauth2-proxy).

## Layout

| Path | Purpose |
| --- | --- |
| `ansible.cfg` | Inventory + defaults |
| `inventory/hosts.yml` | Localhost execution (runs inside the Semaphore pod) with in-cluster URLs |
| `playbooks/register-debezium.yml` | Idempotent PUT of `velura-core-banking-cdc` connector config |
| `playbooks/verify-debezium.yml` | Asserts the connector and all tasks are `RUNNING` |
| `playbooks/verify-card-fraud-platform.yml` | Queries Trino for row counts in all 6 `lakehouse.card_fraud.core_banking_*` tables |
| `files/connector.json` | Connector config shared with `k8s/card-fraud/05-debezium-connector-job.yaml` |
| `files/trino_count.py` | Stdlib Trino client used by the verification playbook (follows `nextUri` paging) |

## Semaphore project

- Project: `card-fraud-platform`
- Repository: `https://github.com/Royal2005-coder/velura-platform-iac-gitops.git` (branch `main`)
- Inventory: `velura-internal` (localhost, `ansible_connection=local`, in-cluster Debezium/Trino URLs)
- Templates:
  1. `Register Debezium connector` → `automation/ansible/playbooks/register-debezium.yml`
  2. `Verify Debezium CDC` → `automation/ansible/playbooks/verify-debezium.yml`
  3. `Verify card-fraud lakehouse tables` → `automation/ansible/playbooks/verify-card-fraud-platform.yml`

## CDC semantics

- Connector `velura-core-banking-cdc` snapshots the 6 `core_banking` tables
  (`snapshot.mode=initial`, `snapshot.locking.mode=none`, pgoutput) and streams
  ongoing changes to `velura.cdc.core-banking.public.<table>`.
- `ExtractNewRecordState` unwraps the envelope, keeps `__op` (`r/c/u/d`) and
  `__ts_ms`, and uses `delete.handling.mode=rewrite` so deletes are emitted as
  `__op=d` events with `__deleted=true` (no tombstones). The JSON schemas are
  open (`additionalProperties: true`), so `__deleted` validates without a
  schema change and keeps Schema Registry BACKWARD compatibility. Bronze tables
  in `lakehouse.card_fraud` are therefore an append-only CDC event log;
  downstream dbt models deduplicate by primary key on the latest `__ts_ms`.
- The `card_fraud` Iceberg namespace is created by `lakehouse-bootstrap` via
  Trino (`CREATE SCHEMA IF NOT EXISTS lakehouse.card_fraud`), because the Hive
  Metastore has no `s3://` filesystem for Iceberg Connect's auto-create path.

## Manual run (from a workstation with cluster DNS access)

```bash
ansible-playbook -i automation/ansible/inventory/hosts.yml automation/ansible/playbooks/verify-debezium.yml
```
