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
  * dataPlatformInfo for velura, kafka and mlflow
  * the card-fraud-platform domain and ownership on all 12 project #1 assets
    (6 bronze datasets + 6 CDC topics). DataHub runs without metadata-service
    auth behind the SSO edge, so the UI actor is `urn:li:corpuser:__datahub_system`;
    the `admin` corpuser is also an owner for when SSO/JAAS is enabled.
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
}

MODEL_URN = "urn:li:mlModel:(urn:li:dataPlatform:mlflow,velura_bank_fraud_model,PROD)"

# Project #1 governance metadata. DataHub's "Your Assets" page filters on the
# current UI actor; with metadata-service auth disabled that actor is
# __datahub_system (verified via GMS GraphQL `{me{corpUser{urn}}}`).
DOMAIN_URN = "urn:li:domain:card-fraud-platform"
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


def govern_project_asset(urn, failures):
    """Attach card-fraud-platform ownership and domain to a dataset URN."""
    for aspect_name, aspect in (
        ("ownership", {"owners": OWNERS,
                       "lastModified": {"time": NOW_MS, "actor": ACTOR}}),
        ("domains", {"domains": [DOMAIN_URN]}),
    ):
        ok, err = post(proposal("dataset", urn, aspect_name, aspect))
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
                                 "project": "card-fraud-platform", "source": "velura.cdc.core-banking"},
        }))
        if not ok:
            failures.append((urn, err))
        govern_project_asset(urn, failures)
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

    summary = {
        "ok": not failures,
        "gms": GMS,
        "datasets": len(datasets),
        "lineage_edges": edges,
        "kafka_topics": len(TOPICS),
        "ml_models": 1,
        "project_assets": project_assets,
        "domain": DOMAIN_URN,
        "failures": failures[:10],
        "failure_count": len(failures),
    }
    print(json.dumps(summary))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
