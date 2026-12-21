"""Push the Velura lakehouse lineage and catalog facts into DataHub GMS.

Pure standard library: the GMS REST API takes MetadataChangeProposals as JSON,
so no DataHub SDK (and no token: DataHub auth is off behind the SSO edge).

Inputs
  LINEAGE_FILE  JSONL snapshot written by simulation/catalog/ingest.py
                (one simplified MetadataChangeProposal per line, mounted from
                ConfigMap velura-catalog-lineage in namespace datahub)
  GMS_URL       DataHub GMS base URL (default in-cluster service)

Emits, idempotently (UPSERT):
  * the 17 lakehouse datasets and their upstreamLineage edges from the snapshot
  * datasetProperties (layer, format, path) for each of them
  * the 14 Strimzi Kafka topics (8 platform + 6 project #1 CDC) as kafka datasets
  * the MLflow registered model velura_bank_fraud_model as an mlModel
  * dataPlatformInfo for velura, kafka, mlflow, trino, hive, s3, dbt, airflow,
    git, spark and flink (every component that actually backs project #1;
    PySpark runs the batch medallion, Flink CEP runs via the embedded SQL
    client in simulation/stream — the operator HelmRelease is not applied)
  * the card-fraud-platform domain, tag and ownership on all 12 project #1
    assets (6 bronze datasets + 6 CDC topics). DataHub runs without
    metadata-service auth behind the SSO edge, so the UI actor is
    `urn:li:corpuser:__datahub_system`; `admin` is also an owner for JAAS.
  * lineage from each CDC Kafka topic to its Iceberg bronze table (the edge
    the UI was missing), the Airflow DAG/task with 12 dataset inputs, the
    Flink CEP dataFlow/dataJob, the dbt model, the GitOps repo and the S3
    container holding the Iceberg tables.
"""

import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.request

GMS = os.environ.get("GMS_URL", "http://datahub-datahub-gms.datahub:8080").rstrip("/")
LINEAGE = pathlib.Path(os.environ.get("LINEAGE_FILE", "/data/lineage.mcps.jsonl"))
ACTOR = "urn:li:corpuser:velura-sync"
NOW_MS = int(time.time() * 1000)

TOPICS = {
    "velura.bank.transactions": "Card transaction events from the banking core (6 partitions, 7d retention)",
    "velura.bank.transactions.enriched": "Enriched transactions with customer, card and merchant dimensions (6 partitions, 7d)",
    "velura.fraud.alerts": "Fraud alerts raised by the scoring path (3 partitions, 30d)",
    "velura.fraud.cases": "Fraud case records for analyst review (3 partitions, 30d)",
    "velura.feast.online-push": "Online feature pushes into the Feast Redis store (3 partitions, 1d)",
    "velura.app.events": "Application and channel events for the replay/CEP path (6 partitions, 3d)",
    "velura.ato.alerts.cep": "Account-takeover alerts produced by the Flink CEP job (3 partitions, 7d)",
    "velura.dlq": "Dead-letter queue for rejected or failed stream records (3 partitions, 14d)",
    "velura.cdc.core-banking.public.customers": "Debezium CDC: core_banking.public.customers (card-fraud-platform, 3 partitions, 7d)",
    "velura.cdc.core-banking.public.accounts": "Debezium CDC: core_banking.public.accounts (card-fraud-platform, 3 partitions, 7d)",
    "velura.cdc.core-banking.public.cards": "Debezium CDC: core_banking.public.cards (card-fraud-platform, 3 partitions, 7d)",
    "velura.cdc.core-banking.public.merchants": "Debezium CDC: core_banking.public.merchants (card-fraud-platform, 3 partitions, 7d)",
    "velura.cdc.core-banking.public.ref_province_mapping": "Debezium CDC: core_banking.public.ref_province_mapping (card-fraud-platform, 3 partitions, 7d)",
    "velura.cdc.core-banking.public.disputes": "Debezium CDC: core_banking.public.disputes (card-fraud-platform, 3 partitions, 7d)",
}

# Project #1 (card-fraud-platform) Iceberg bronze tables created by the
# Debezium CDC Iceberg sink connectors (k8s/streaming-data/kafka-connect-cdc-iceberg.yaml).
CARD_FRAUD_DATASETS = [
    "core_banking_customers",
    "core_banking_accounts",
    "core_banking_cards",
    "core_banking_merchants",
    "core_banking_ref_province_mapping",
    "core_banking_disputes",
]

# DataPlatformInfo.type is the PlatformType enum; custom platforms use OTHERS.
PLATFORMS = {
    "velura": ("Velura Lakehouse", "OTHERS"),
    "kafka": ("Strimzi Kafka (streaming-data)", "OTHERS"),
    "mlflow": ("MLflow Model Registry", "OTHERS"),
    "trino": ("Trino SQL engine (data-platform)", "OTHERS"),
    "hive": ("Hive Metastore (Iceberg catalog)", "OTHERS"),
    "s3": ("S3 lakehouse storage", "OTHERS"),
    "dbt": ("dbt models (staging)", "OTHERS"),
    "airflow": ("Airflow 2.10.5 orchestration", "OTHERS"),
    "git": ("GitOps source (GitHub)", "OTHERS"),
    "spark": ("PySpark batch medallion (simulation/batch)", "OTHERS"),
    "flink": ("Flink CEP (embedded SQL client in simulation/stream)", "OTHERS"),
}

MODEL_URN = "urn:li:mlModel:(urn:li:dataPlatform:mlflow,velura_bank_fraud_model,PROD)"
FLOW_URN = "urn:li:dataFlow:(airflow,card_fraud_cdc_health,PROD)"
JOB_URN = f"urn:li:dataJob:({FLOW_URN},check_card_fraud_cdc)"
DBT_MODEL_URN = "urn:li:dataset:(urn:li:dataPlatform:dbt,card_fraud.stg_transactions,PROD)"
SILVER_STG_URN = (
    "urn:li:dataset:(urn:li:dataPlatform:velura,"
    "pvc://velura-sim/batch-delta/tables/current/silver/stg_transactions,DEV)"
)
GIT_REPO_URN = (
    "urn:li:dataset:(urn:li:dataPlatform:git,"
    "Royal2005-coder/velura-platform-iac-gitops,PROD)"
)
S3_CONTAINER_URN = "urn:li:container:s3://velura-lakehouse"
FLINK_FLOW_URN = "urn:li:dataFlow:(flink,velura_ato_cep,PROD)"
FLINK_JOB_URN = f"urn:li:dataJob:({FLINK_FLOW_URN},ato_cep)"

# Project #1 governance metadata. DataHub's "Your Assets" page filters on the
# current UI actor; with metadata-service auth disabled that actor is
# __datahub_system (verified via GMS GraphQL `{me{corpUser{urn}}}`).
DOMAIN_URN = "urn:li:domain:card-fraud-platform"
TAG_URN = "urn:li:tag:card-fraud-platform"
OWNERS = [
    {"owner": "urn:li:corpuser:__datahub_system", "type": "TECHNICAL_OWNER"},
    {"owner": "urn:li:corpuser:admin", "type": "BUSINESS_OWNER"},
]


def proposal(entity_type, urn, aspect_name, aspect, change="UPSERT"):
    return {
        "proposal": {
            "entityType": entity_type,
            "entityUrn": urn,
            "changeType": change,
            "aspectName": aspect_name,
            "aspect": {"value": json.dumps(aspect, separators=(",", ":")), "contentType": "application/json"},
        }
    }


def post(body):
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        GMS + "/aspects?action=ingestProposal",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                resp.read()
                return True, None
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            last = f"HTTP {exc.code}: {detail}"
            if exc.code in (400, 401, 403, 404):
                break
        except OSError as exc:  # connection refused during startup
            last = str(exc)
        time.sleep(2 * (attempt + 1))
    return False, last


def govern_project_asset(urn, failures, container=False):
    """Attach card-fraud-platform ownership, domain and tag to a dataset URN."""
    aspects = [
        ("ownership", {"owners": OWNERS,
                       "lastModified": {"time": NOW_MS, "actor": ACTOR}}),
        ("domains", {"domains": [DOMAIN_URN]}),
        ("globalTags", {"tags": [{"tag": TAG_URN}]}),
    ]
    if container:
        aspects.append(("container", {"container": S3_CONTAINER_URN}))
    for aspect_name, aspect in aspects:
        ok, err = post(proposal("dataset", urn, aspect_name, aspect))
        if not ok:
            failures.append((urn, f"{aspect_name}: {err}"))


def cdc_topic_urn(table):
    """Map a bronze table name to its real Debezium topic URN."""
    suffix = table.removeprefix("core_banking_")
    return f"urn:li:dataset:(urn:li:dataPlatform:kafka,velura.cdc.core-banking.public.{suffix},PROD)"


def emit(entity_type, urn, aspect_name, aspect, failures):
    """Post one proposal and collect failures with aspect context."""
    ok, err = post(proposal(entity_type, urn, aspect_name, aspect))
    if not ok:
        failures.append((urn, f"{aspect_name}: {err}"))


def table_meta(urn):
    """Return (layer, table, name, description) for a dataset URN."""
    inner = urn[len("urn:li:dataset:("):-1] if urn.startswith("urn:li:dataset:(") else urn
    _, _, path = inner.partition(",")
    parts = [p for p in path.split("/") if p]
    if "tables" in parts and "current" in parts:
        idx = parts.index("current")
        tail = parts[idx + 1:]
        if len(tail) >= 2:
            layer, table = tail[0], tail[-1]
            return layer, table, table, (
                f"Velura lakehouse {layer} table {table} (Delta, medallion batch run)"
            )
    name = parts[-1] if parts else path
    return "source", name, name, f"Velura lakehouse source dataset {path}"


def main():
    failures = []
    if not LINEAGE.exists():
        print(json.dumps({"ok": False, "error": f"missing lineage snapshot {LINEAGE}"}))
        return 1

    # 1. Platforms
    for name, (display, kind) in PLATFORMS.items():
        urn = f"urn:li:dataPlatform:{name}"
        ok, err = post(proposal("dataPlatform", urn, "dataPlatformInfo", {
            "name": name,
            "displayName": display,
            "type": kind,
            "datasetNameDelimiter": "/",
            "logoUrl": "",
        }))
        if not ok:
            failures.append((urn, err))

    # 1b. Project #1 domain entity (shown in DataHub Domains + asset filters)
    ok, err = post(proposal("domain", DOMAIN_URN, "domainProperties", {
        "name": "card-fraud-platform",
        "description": "Project #1 banking Debezium CDC and Iceberg bronze assets "
                       "(Velura k3s data platform)",
    }))
    if not ok:
        failures.append((DOMAIN_URN, err))

    # 1c. Project tag and the S3 container that holds the Iceberg tables.
    emit("tag", TAG_URN, "tagProperties", {
        "name": "card-fraud-platform",
        "description": "Banking project #1 on the Velura k3s data platform",
    }, failures)
    emit("container", S3_CONTAINER_URN, "containerProperties", {
        "name": "velura-lakehouse",
        "description": "S3 bucket backing the Velura Iceberg lakehouse (card_fraud schema)",
    }, failures)

    datasets = []
    edges = 0
    project_assets = 0
    # 2. Lakehouse datasets + lineage from the snapshot
    for line in LINEAGE.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        raw = json.loads(line)
        urn = raw["entityUrn"]
        aspect = raw["aspect"]["json"]
        ok, err = post(proposal(raw.get("entityType", "dataset"), urn, raw["aspectName"], aspect))
        if not ok:
            failures.append((urn, err))
            continue
        if urn not in datasets:
            datasets.append(urn)
        edges += len(aspect.get("upstreams", []))

    for urn in datasets:
        layer, table, name, desc = table_meta(urn)
        inner = urn[len("urn:li:dataset:("):-1]
        path = inner.partition(",")[2]
        ok, err = post(proposal("dataset", urn, "datasetProperties", {
            "name": name,
            "description": desc,
            "customProperties": {"layer": layer, "format": "delta", "path": path, "project": "banking"},
        }))
        if not ok:
            failures.append((urn, err))

    # 2b. card-fraud-platform CDC lakehouse datasets (project #1)
    for table in CARD_FRAUD_DATASETS:
        urn = f"urn:li:dataset:(urn:li:dataPlatform:velura,lakehouse/card_fraud/{table},PROD)"
        ok, err = post(proposal("dataset", urn, "datasetProperties", {
            "name": f"card_fraud.{table}",
            "description": f"Card-fraud-platform core banking CDC bronze table (Iceberg, Debezium snapshot + streaming)",
            "customProperties": {"layer": "bronze", "format": "iceberg", "path": f"iceberg://lakehouse.card_fraud.{table}",
                                 "project": "card-fraud-platform", "source": "velura.cdc.core-banking",
                                 "queryEngine": "trino", "catalog": "hive", "storage": "s3"},
        }))
        if not ok:
            failures.append((urn, err))
        # This is the lineage the UI was missing: Debezium topic -> Iceberg table.
        emit("dataset", urn, "upstreamLineage", {
            "upstreams": [{
                "dataset": cdc_topic_urn(table),
                "type": "TRANSFORMED",
            }],
        }, failures)
        govern_project_asset(urn, failures, container=True)
        project_assets += 1

    # 3. Kafka topics
    for topic, desc in TOPICS.items():
        urn = f"urn:li:dataset:(urn:li:dataPlatform:kafka,{topic},PROD)"
        ok, err = post(proposal("dataset", urn, "datasetProperties", {
            "name": topic,
            "description": desc,
            "customProperties": {"cluster": "velura-kafka", "namespace": "streaming-data", "project": "banking"},
        }))
        if not ok:
            failures.append((urn, err))
        if topic.startswith("velura.cdc.core-banking."):
            govern_project_asset(urn, failures)
            project_assets += 1

    # 4. MLflow registered model
    ok, err = post(proposal("mlModel", MODEL_URN, "mlModelProperties", {
        "description": "Velura bank card fraud model (gold lakehouse, 20 features, XGBoost). "
                       "v1 production, v3 challenger; trained by KFP pipeline velura_bank_fraud_train.",
        "customProperties": {
            "registry": "mlflow",
            "experiment": "velura_banking_fraud",
            "aliases": "production=v1,challenger=v3",
            "pipeline": "velura_bank_fraud_train",
            "project": "banking",
        },
    }))
    if not ok:
        failures.append((MODEL_URN, err))
    emit("mlModel", MODEL_URN, "ownership", {
        "owners": OWNERS, "lastModified": {"time": NOW_MS, "actor": ACTOR},
    }, failures)
    emit("mlModel", MODEL_URN, "globalTags", {
        "tags": [{"tag": TAG_URN}],
    }, failures)

    # 5. Airflow orchestration: DAG as dataFlow, task as dataJob with CDC inputs.
    emit("dataFlow", FLOW_URN, "dataFlowInfo", {
        "name": "card_fraud_cdc_health",
        "description": "Project #1 CDC health DAG (30-minute schedule)",
        "externalUrl": "https://airflow.royalai.dev/dags/card_fraud_cdc_health/grid",
    }, failures)
    emit("dataJob", JOB_URN, "dataJobInfo", {
        "name": "check_card_fraud_cdc",
        "type": {"string": "COMMAND"},
        "flowId": FLOW_URN,
        "description": "Checks Debezium connector/task state and bronze row counts in Trino",
    }, failures)
    cdc_inputs = [
        f"urn:li:dataset:(urn:li:dataPlatform:velura,lakehouse/card_fraud/{t},PROD)"
        for t in CARD_FRAUD_DATASETS
    ] + [cdc_topic_urn(t) for t in CARD_FRAUD_DATASETS]
    emit("dataJob", JOB_URN, "dataJobInputOutput", {
        "inputDatasets": cdc_inputs,
        "outputDatasets": [],
    }, failures)
    emit("dataFlow", FLOW_URN, "globalTags", {"tags": [{"tag": TAG_URN}]}, failures)

    # 5b. Flink CEP: the embedded Flink SQL job run by simulation/stream/run.sh.
    # The operator HelmRelease exists but is not applied; this is the real
    # execution mode, so register it honestly rather than claiming a cluster.
    emit("dataPlatform", "urn:li:dataPlatform:flink", "dataPlatformInfo", {
        "name": "flink", "displayName": "Flink CEP (embedded SQL client)",
        "type": "OTHERS", "datasetNameDelimiter": "/", "logoUrl": "",
    }, failures)
    emit("dataFlow", FLINK_FLOW_URN, "dataFlowInfo", {
        "name": "velura_ato_cep",
        "description": "Account-takeover CEP pipeline (Flink SQL, simulation/stream)",
        "externalUrl": "https://github.com/Royal2005-coder/velura-platform-iac-gitops/tree/main/simulation/stream",
    }, failures)
    emit("dataJob", FLINK_JOB_URN, "dataJobInfo", {
        "name": "ato_cep", "type": {"string": "STREAMING"}, "flowId": FLINK_FLOW_URN,
        "description": "Flink CEP over app events, emitting account-takeover alerts",
    }, failures)
    emit("dataJob", FLINK_JOB_URN, "dataJobInputOutput", {
        "inputDatasets": [
            "urn:li:dataset:(urn:li:dataPlatform:kafka,velura.app.events,PROD)",
        ],
        "outputDatasets": [
            "urn:li:dataset:(urn:li:dataPlatform:kafka,velura.ato.alerts.cep,PROD)",
        ],
    }, failures)
    emit("dataFlow", FLINK_FLOW_URN, "globalTags", {"tags": [{"tag": TAG_URN}]}, failures)

    # 6. dbt staging model (the dbt CronJob reads the batch silver table).
    emit("dataset", DBT_MODEL_URN, "datasetProperties", {
        "name": "card_fraud.stg_transactions",
        "description": "dbt staging view over the Velura silver stg_transactions table",
        "customProperties": {
            "project": "card-fraud-platform", "layer": "staging",
            "materialization": "view", "runtime": "k8s CronJob velura-dbt-banking",
            "queryEngine": "trino", "path": "dbt/models/staging/stg_transactions.sql",
        },
    }, failures)
    emit("dataset", DBT_MODEL_URN, "upstreamLineage", {
        "upstreams": [{"dataset": SILVER_STG_URN, "type": "TRANSFORMED"}],
    }, failures)
    emit("dataset", DBT_MODEL_URN, "globalTags", {"tags": [{"tag": TAG_URN}]}, failures)

    # 7. GitOps repository: the contract-first source of every manifest above.
    emit("dataset", GIT_REPO_URN, "datasetProperties", {
        "name": "Royal2005-coder/velura-platform-iac-gitops",
        "description": "GitOps source reconciled by Flux (main branch)",
        "customProperties": {
            "project": "card-fraud-platform", "branch": "main",
            "url": "https://github.com/Royal2005-coder/velura-platform-iac-gitops",
            "delivery": "flux kustomizations",
        },
    }, failures)
    emit("dataset", GIT_REPO_URN, "globalTags", {"tags": [{"tag": TAG_URN}]}, failures)

    summary = {
        "ok": not failures,
        "gms": GMS,
        "datasets": len(datasets),
        "lineage_edges": edges,
        "kafka_topics": len(TOPICS),
        "ml_models": 1,
        "project_assets": project_assets,
        "domain": DOMAIN_URN,
        "platforms": len(PLATFORMS),
        "cdc_lineage_edges": len(CARD_FRAUD_DATASETS),
        "flows": 2,
        "jobs": 2,
        "dbt_models": 1,
        "git_repos": 1,
        "tags": 1,
        "containers": 1,
        "failures": failures[:10],
        "failure_count": len(failures),
    }
    print(json.dumps(summary))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
