"""Generate an icon-style architecture diagram of the Velura data platform
using mingrammer/diagrams (https://diagrams.mingrammer.com).

Usage:
    pip install diagrams   # requires Graphviz `dot` on PATH
    python docs/architecture/diagrams/mingrammer/generate.py
Writes velura-data-platform.png next to this script.
"""
from pathlib import Path

from diagrams import Cluster, Diagram, Edge
from diagrams.custom import Custom
from diagrams.onprem.analytics import Trino
from diagrams.onprem.client import Users
from diagrams.onprem.database import Postgresql
from diagrams.onprem.flow import Airflow
from diagrams.onprem.mlops import Mlflow
from diagrams.onprem.network import Nginx
from diagrams.onprem.queue import Kafka
from diagrams.onprem.security import Vault
from diagrams.onprem.compute import Server
from diagrams.programming.language import Python

OUT = Path(__file__).resolve().parent / "velura-data-platform"

# Generic icons are used where diagrams has no product icon (SeaweedFS, Iceberg,
# DataHub, KFP, Strimzi) - Custom() would need local PNGs; keep it dependency-free.
with Diagram(
    "Velura Data Platform - production architecture (2026-12-20)",
    filename=str(OUT),
    show=False,
    direction="TB",
    graph_attr={"splines": "ortho", "nodesep": "0.45", "ranksep": "0.7"},
):
    users = Users("Analysts / SRE")
    with Cluster("L1 Edge & Access"):
        cf = Nginx("Cloudflare Tunnel x2")
        oauth = Nginx("oauth2-proxy x7")
        traefik = Nginx("Traefik HTTPRoute")

    with Cluster("L2 GitOps & Governance"):
        repo = Python("GitHub IaC repo")
        flux = Server("Flux fleet")
        vault = Vault("Vault + ESO")
        guard = Server("Kyverno + 4 VAP")
        ctx = Python("ctx context-as-code")

    with Cluster("L3 DataOps Contracts"):
        contract = Python("contracts/banking.yaml")
        generator = Python("contracts.py --check")
        topics = Python("8 KafkaTopic CRs")
        schemas = Python("8 JSON schemas")
        dbtsrc = Python("dbt sources")

    with Cluster("L4 Streaming"):
        kafka = Kafka("Strimzi Kafka KRaft x3")
        sr = Server("Schema Registry 7.7.0")
        flink = Server("Flink CEP")
        connect = Server("Kafka Connect")
        sink = Server("7 IcebergSinkConnectors")
        console = Server("Redpanda Console Kafka UI")

    with Cluster("L5 Lakehouse"):
        s3 = Server("SeaweedFS S3 lakehouse")
        hms = Postgresql("Hive Metastore + PG16")
        trino = Trino("Trino 468 Iceberg")
        dbt = Python("dbt-trino CronJob")
        marts = Server("analytics marts")

    with Cluster("L6 Orchestration ML Catalog"):
        airflow = Airflow("Airflow 2.10.5")
        mlflow = Mlflow("MLflow 2.19")
        kfp = Server("KFP 2.5 fraud-train")
        datahub = Server("DataHub v1.10")
        backup = Server("Backup CronJobs")

    with Cluster("L7 Serving"):
        banking = Server("banking-core")
        risk = Server("risk-hotpath scorers")
        aiops = Server("aiops-agents + litellm")

    with Cluster("L8 Observability"):
        vm = Server("VictoriaMetrics")
        vmalert = Server("vmalert foundation")
        vmdp = Server("vmalert-data-platform")
        am = Server("Alertmanager")

    users >> Edge(label="SSO") >> cf >> oauth >> traefik
    repo >> flux >> vault
    flux >> guard
    repo >> ctx >> flux
    contract >> generator
    generator >> topics
    generator >> schemas
    generator >> dbtsrc
    topics >> kafka
    schemas >> sr
    dbtsrc >> dbt
    kafka >> sr
    kafka >> flink
    flink >> Edge(color="firebrick", style="dashed") >> kafka
    kafka >> connect >> sink >> s3
    kafka >> console
    sink >> console
    hms >> s3
    trino >> hms
    trino >> s3
    dbt >> trino
    dbt >> marts
    airflow >> trino
    kfp >> mlflow
    airflow >> mlflow
    datahub >> Edge(label="lineage") >> trino
    backup >> s3
    banking >> kafka
    risk >> kafka
    aiops >> vm
    vm >> vmalert >> am
    vm >> vmdp >> am
