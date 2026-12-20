"""Velura data platform architecture as code (mingrammer/diagrams).

Renders docs/architecture/data-platform.png:

    pip install diagrams
    python docs/architecture/data-platform.py

Every node maps to a manifest in this repository (see the label/path pairs):
  - contracts/banking.yaml -> contracts/generated/* (Kafka topics, schemas, dbt sources)
  - k8s/streaming-data + overlays/streaming-kafka, streaming-schema-registry
  - k8s/data-platform/* + overlays/data-platform-* (core/airflow/mlflow/kfp/backup/catalog/datahub-sync)
  - helm-values/datahub (DataHub GMS + frontend-react + OpenSearch + MySQL + Kafka)
  - airflow/dags/*.py pulled by the git-sync sidecar
  - dbt/ (dbt-trino models on the lakehouse catalog) and scripts/data-contracts/contracts.py
"""
from diagrams import Cluster, Diagram, Edge
from diagrams.generic.network import Firewall, VPN
from diagrams.k8s.compute import Cronjob, Deploy, Pod, StatefulSet
from diagrams.k8s.network import Ingress, Svc
from diagrams.k8s.storage import PVC
from diagrams.onprem.analytics import Flink, Superset
from diagrams.onprem.compute import Server
from diagrams.onprem.database import Mysql, Postgresql
from diagrams.onprem.mlops import Mlflow
from diagrams.onprem.queue import Kafka
from diagrams.onprem.workflow import Airflow

graph_attr = {
    "fontsize": "13",
    "bgcolor": "white",
    "pad": "0.4",
    "nodesep": "0.45",
    "ranksep": "0.8",
    "splines": "spline",
}

with Diagram(
    "Velura Data Platform (k3s cluster `velura`, GitOps: velura-platform-iac-gitops)",
    filename="data-platform",
    outformat="png",
    show=False,
    direction="LR",
    graph_attr=graph_attr,
):
    with Cluster("Users / Edge"):
        users = Firewall("Cloudflare Tunnel\n*.royalai.dev")
        oauth = Ingress("oauth2-proxy\n(Keycloak OIDC)")

    with Cluster("banking-core (producer)"):
        core = Deploy("banking-core\noutbox events")

    with Cluster("streaming-data (Kustomization velura-kafka / velura-schema-registry)"):
        kafka = Kafka("Strimzi Kafka\nvelura-kafka KRaft 3x\n8 KafkaTopic CRs (RF3)")
        registry = Deploy("Schema Registry 7.7\n8 JSON schemas")
        cep = Flink("Flink CEP\n(ato-alerts-cep)")

    with Cluster("data-platform (Kustomization velura-data-platform-*)"):
        with Cluster("data-platform-core"):
            tunnel = Pod("cloudflared-dataplatform\n(2 replicas)")
            proxies = Ingress("oauth2-proxy-{airflow,mlflow,kubeflow,datahub,...}")
            eso = Deploy("External Secrets\nairflow-secrets, ghcr-pull")

        with Cluster("velura-data-platform-airflow"):
            airflow = Airflow("Airflow 2.10.5\nwebserver + scheduler\nLocalExecutor")
            gitsync = Pod("git-sync-dags v4.3\nairflow/dags/*.py @ main")
            apg = Postgresql("airflow-postgres\n(PVC 2Gi)")

        with Cluster("velura-data-platform-mlflow"):
            mlflow = Mlflow("MLflow 2.19.0\ntracking + model registry")
            mlpvc = PVC("mlflow artifacts\n(PVC)")

        with Cluster("velura-data-platform-kfp"):
            kfp = Cronjob("velura-bank-fraud-train\n(weekly KFP pipeline)")

        with Cluster("velura-data-platform-backup"):
            backup = Cronjob("velura-backup-mlflow\nvelura-backup")

    with Cluster("datahub (Kustomization velura-data-platform-catalog + datahub-sync)"):
        with Cluster("DataHub 1.10.0 (chart 1.1.16)"):
            frontend = Deploy("datahub-frontend-react\nnative admin (no JAAS)")
            gms = Deploy("datahub-gms\nREST + GraphQL")
            os_db = StatefulSet("OpenSearch 2.19\nsearch index")
            mysql = Mysql("MySQL 8.0\nmetadata_aspect_v2")
            ikafka = Kafka("internal Kafka 3.6")
        sync = Cronjob("velura-datahub-sync\n02:50 + after catalog phase")

    with Cluster("velura-sim (lakehouse, batch medallion)"):
        bronze = PVC("delta/bronze (7)")
        silver = PVC("delta/silver (2)")
        gold = PVC("delta/gold (7)")
        trino = Server("Trino + Hive Metastore\n(dbt runtime, RAM-gated)")
        dbt = Deploy("dbt-trino models\nstg_transactions, marts")
        superset = Superset("Superset BI\n(read-only Trino role)")

    with Cluster("observability"):
        vmalert = Deploy("vmalert\nvelura-data-platform group")
        alertmanager = Server("Alertmanager\nemail velura-support")
        grafana = Deploy("Grafana\nVictoriaMetrics/Loki")

    with Cluster("velura-vault + observability-sec"):
        vault = Server("Vault kv `velura`\ndata-platform/*, datahub/*\nobservability/*")
        esoc = Deploy("ESO controller\nvelura-<ns> stores")

    with Cluster("CI / DataOps (GitHub Actions)"):
        contracts = Server("contracts/banking.yaml\n-> topics, schemas, DAGs,\ndatasets, dbt sources")
        ci = Server("data-platform-ci\n--check contracts\ncheck.py alert rules")

    # Data flow
    users >> Edge(label="HTTPS") >> tunnel >> proxies
    proxies >> Edge(label="UI") >> airflow
    proxies >> Edge(label="UI") >> mlflow
    proxies >> Edge(label="UI") >> frontend
    proxies >> Edge(label="UI") >> grafana

    core >> Edge(label="outbox", color="darkgreen") >> kafka
    kafka >> Edge(label="schemas", style="dashed") >> registry
    kafka >> Edge(label="events", color="darkgreen") >> cep
    cep >> Edge(label="alerts/cases", color="darkgreen") >> kafka

    kafka >> Edge(label="medallion ingest", color="darkgreen") >> bronze
    bronze >> Edge(color="darkgreen") >> silver >> Edge(color="darkgreen") >> gold
    gold >> Edge(label="SQL (dbt)", color="darkgreen") >> trino
    dbt >> Edge(label="models", color="darkgreen") >> trino
    trino >> Edge(label="marts", color="darkgreen") >> superset

    gitsync >> Edge(label="DAGs volume", style="dashed") >> airflow
    airflow >> Edge(label="triggers", color="darkgreen") >> kfp
    kfp >> Edge(label="trains/logs", color="darkgreen") >> mlflow
    mlflow >> Edge(label="artifacts") >> mlpvc
    airflow >> Edge(label="runs") >> apg
    backup >> Edge(label="backs up", style="dotted") >> mlflow

    sync >> Edge(label="REST ingestProposal\n(25 datasets, 26 lineage edges,\n8 topics, 1 model)", color="darkgreen") >> gms
    gms >> Edge(style="dashed") >> mysql
    gms >> Edge(style="dashed") >> os_db
    gms >> Edge(style="dashed") >> ikafka
    frontend >> Edge(label="GraphQL") >> gms

    vmalert >> Edge(label="alerts") >> alertmanager
    vmalert >> Edge(label="queries", style="dotted") >> grafana

    vault >> Edge(label="syncs", style="dashed") >> esoc
    esoc >> Edge(label="airflow-secrets, ghcr-pull", style="dashed") >> airflow
    esoc >> Edge(label="datahub-admin-credentials", style="dashed") >> frontend
    esoc >> Edge(label="alertmanager-config", style="dashed") >> alertmanager

    contracts >> Edge(label="generates", style="dotted") >> kafka
    contracts >> Edge(label="generates", style="dotted") >> registry
    contracts >> Edge(label="generates", style="dotted") >> dbt
    ci >> Edge(label="validates", style="dotted") >> contracts
