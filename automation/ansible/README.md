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

## Semaphore project

- Project: `card-fraud-platform`
- Repository: `https://github.com/Royal2005-coder/velura-platform-iac-gitops.git` (branch `main`)
- Inventory: `velura-internal` (localhost, `ansible_connection=local`)
- Templates:
  1. `Register Debezium connector` → `automation/ansible/playbooks/register-debezium.yml`
  2. `Verify Debezium CDC` → `automation/ansible/playbooks/verify-debezium.yml`
  3. `Verify card-fraud lakehouse tables` → `automation/ansible/playbooks/verify-card-fraud-platform.yml`

## Manual run (from a workstation with cluster DNS access)

```bash
ansible-playbook -i automation/ansible/inventory/hosts.yml automation/ansible/playbooks/verify-debezium.yml
```
