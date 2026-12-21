"""K3s Zero-Trust GitOps validation tests (real kubeconform + policy/network/dashboard checks)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
K8S_DIR = REPO_ROOT / "k8s"

# Core zero-trust namespaces (default-deny + allow matrix + Kyverno cosign verification).
NON_FLUX_NAMESPACES = {
    "banking-core",
    "risk-hotpath",
    "streaming-data",
    "aiops-agents",
    "observability-sec",
}
WORKLOAD_NAMESPACES = {
    "banking-core",
    "risk-hotpath",
    "streaming-data",
    "aiops-agents",
}
# Flux fleet: one isolated source/kustomize controller pair per project (k8s/flux-fleet).
FLUX_FLEET_NAMESPACES = {"flux-data-platform", "flux-banking", "flux-aiops"}
# Data platform workloads (MLflow, Airflow, tunnels) live outside the core zero-trust set.
PLATFORM_NAMESPACES = {"data-platform"}
# Project #1 on the data platform: the card-fraud-platform banking project.
PROJECT_NAMESPACES = {"card-fraud"}
EXPECTED_NAMESPACES = (
    {"flux-system"} | NON_FLUX_NAMESPACES | FLUX_FLEET_NAMESPACES | PLATFORM_NAMESPACES | PROJECT_NAMESPACES
)
# ML/AI workload namespaces declared in k8s/namespaces/psa-workload-namespaces.yaml
# and hardened to Pod Security restricted.
PSA_WORKLOAD_NAMESPACES = {"kserve", "kubeflow", "velura-sim"}
# Pre-existing cluster namespaces that this repo may add additive policies to (never declares them).
# `datahub` is created by the Helm chart (helm-values/datahub/namespace.yaml) and hosts the
# DataHub catalog sync CronJob (k8s/data-platform/09-datahub-sync.yaml); `observability` is
# the foundation observability namespace where the alertmanager-config ExternalSecret lives.
PREEXISTING_NAMESPACES = {
    "flux-system",
    "networking",
    "kube-system",
    "kubeflow",
    "velura-sim",
    "velura-vault",
    "database",
    "datahub",
    "observability",
    "storage",
}
FORBIDDEN_HEAVY_BATCH = ("spark", "airflow", "kubeflow", "hive-metastore", "hivemetastore", "datahub")


def _tool_env() -> dict[str, str]:
    env = dict(os.environ)
    local_bin = str(Path.home() / ".local" / "bin")
    env["PATH"] = f"{local_bin}:{env.get('PATH', '')}"
    return env


def _load_all_k8s_docs() -> list[tuple[Path, dict]]:
    docs: list[tuple[Path, dict]] = []
    for path in sorted(K8S_DIR.rglob("*.yaml")):
        if path.name == "kustomization.yaml":
            continue
        with path.open("r", encoding="utf-8") as f:
            for doc in yaml.safe_load_all(f):
                if isinstance(doc, dict) and doc.get("kind"):
                    docs.append((path, doc))
    return docs


def test_kubeconform_strict_passes_all_manifests() -> None:
    env = _tool_env()
    kubeconform = shutil.which("kubeconform", path=env["PATH"])
    assert kubeconform is not None, "kubeconform must be installed via scripts/install_tools.sh"

    manifest_files = sorted(
        str(p) for p in K8S_DIR.rglob("*.yaml") if p.name != "kustomization.yaml"
    )
    assert manifest_files, "No k8s YAML manifests found"

    proc = subprocess.run(
        [kubeconform, "-strict", "-ignore-missing-schemas", "-summary", *manifest_files],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"kubeconform failed:\n{proc.stdout}\n{proc.stderr}"
    assert "Invalid: 0, Errors: 0" in proc.stdout


def test_canonical_namespaces_and_no_heavy_batch_in_core() -> None:
    docs = _load_all_k8s_docs()
    ns_kinds = {
        doc["metadata"]["name"]
        for _, doc in docs
        if doc.get("kind") == "Namespace"
    }
    # flux-system pre-exists on the shared cluster and must never be (re)declared by this repo;
    # declared namespaces are the core set + data-platform + the three Flux fleet instances.
    assert ns_kinds == (EXPECTED_NAMESPACES | PSA_WORKLOAD_NAMESPACES) - {"flux-system"}

    for path, doc in docs:
        ns = doc.get("metadata", {}).get("namespace")
        if ns is not None:
            assert ns in EXPECTED_NAMESPACES | PREEXISTING_NAMESPACES, f"Unexpected namespace {ns!r} in {path}"

        # The core zero-trust workload namespaces stay lean: no Spark, Airflow, Kubeflow,
        # Hive Metastore or DataHub engines there (those belong to the data-platform project).
        if ns not in WORKLOAD_NAMESPACES:
            continue
        kind_lower = doc.get("kind", "").lower()
        name_lower = doc.get("metadata", {}).get("name", "").lower()
        for forbidden in FORBIDDEN_HEAVY_BATCH:
            assert forbidden not in kind_lower, f"Forbidden engine {forbidden} in kind of {path}"
            assert forbidden not in name_lower, f"Forbidden engine {forbidden} in name of {path}"
        if doc.get("kind") in {"Deployment", "DaemonSet", "StatefulSet"}:
            containers = doc["spec"]["template"]["spec"].get("containers", [])
            for c in containers:
                img = c.get("image", "").lower()
                for forbidden in FORBIDDEN_HEAVY_BATCH:
                    assert forbidden not in img, f"Forbidden image {img} in {path}"


def test_network_policies_default_deny_coredns_and_allow_matrix() -> None:
    docs = _load_all_k8s_docs()
    netpols = [doc for _, doc in docs if doc.get("kind") == "NetworkPolicy"]

    # Default-deny ingress+egress & CoreDNS UDP/TCP 53 in all 5 non-flux namespaces
    for ns in NON_FLUX_NAMESPACES:
        ns_pols = [p for p in netpols if p["metadata"]["namespace"] == ns]
        deny_pols = [
            p
            for p in ns_pols
            if p["spec"].get("podSelector") == {}
            and set(p["spec"].get("policyTypes", [])) == {"Ingress", "Egress"}
            and "ingress" not in p["spec"]
            and "egress" not in p["spec"]
        ]
        assert deny_pols, f"Missing Default-Deny NetworkPolicy in {ns}"

        dns_pols = [
            p
            for p in ns_pols
            if "allow-coredns" in p["metadata"]["name"]
            and any(
                {pt.get("protocol"): pt.get("port") for pt in rule.get("ports", [])}
                == {"UDP": 53, "TCP": 53}
                for rule in p["spec"].get("egress", [])
            )
        ]
        assert dns_pols, f"Missing CoreDNS UDP/TCP 53 NetworkPolicy in {ns}"

    # Verify key inter-namespace allow-list ports from SPEC.md §3.1
    aiops_allow = next(
        p
        for p in netpols
        if p["metadata"]["namespace"] == "aiops-agents"
        and p["metadata"]["name"] == "aiops-agents-allow-matrix"
    )
    aiops_egress_ports = {
        pt["port"]
        for rule in aiops_allow["spec"]["egress"]
        for pt in rule.get("ports", [])
    }
    assert {9090, 8080, 8002, 8010, 8085, 443, 9297}.issubset(aiops_egress_ports)

    # Alertmanager -> promotion-bridge:8095 & scoped :8080 egress in observability-sec
    aiops_ingress_8095 = any(
        any(
            f.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name")
            == "observability-sec"
            for f in rule.get("from", [])
        )
        and any(pt.get("port") == 8095 for pt in rule.get("ports", []))
        for rule in aiops_allow["spec"]["ingress"]
    )
    assert aiops_ingress_8095, "aiops-agents must allow ingress from observability-sec on 8095"

    obs_allow = next(
        p
        for p in netpols
        if p["metadata"]["namespace"] == "observability-sec"
        and p["metadata"]["name"] == "observability-sec-allow-matrix"
    )
    obs_egress_8095 = any(
        any(
            t.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name")
            == "aiops-agents"
            for t in rule.get("to", [])
        )
        and any(pt.get("port") == 8095 for pt in rule.get("ports", []))
        for rule in obs_allow["spec"]["egress"]
    )
    assert obs_egress_8095, "observability-sec must allow egress to aiops-agents on 8095"

    for rule in obs_allow["spec"]["egress"]:
        ports = {pt.get("port") for pt in rule.get("ports", [])}
        if 8080 in ports:
            assert rule.get("to"), "observability-sec egress :8080 must be explicitly scoped with 'to'"

    # Traefik kube-system -> risk-hotpath:8080
    risk_allow = next(
        p
        for p in netpols
        if p["metadata"]["namespace"] == "risk-hotpath"
        and p["metadata"]["name"] == "risk-hotpath-allow-matrix"
    )
    traefik_ingress_8080 = any(
        any(
            f.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name")
            == "kube-system"
            and f.get("podSelector", {}).get("matchLabels", {}).get("app.kubernetes.io/name")
            == "traefik"
            for f in rule.get("from", [])
        )
        and any(pt.get("port") == 8080 for pt in rule.get("ports", []))
        for rule in risk_allow["spec"]["ingress"]
    )
    assert traefik_ingress_8080, "risk-hotpath must allow ingress from kube-system traefik on 8080"


def test_kyverno_policies_and_eso_vault_secrets() -> None:
    docs = _load_all_k8s_docs()
    cluster_policies = [doc for _, doc in docs if doc.get("kind") == "ClusterPolicy"]
    assert len(cluster_policies) >= 2

    all_rules = [r for cp in cluster_policies for r in cp["spec"]["rules"]]
    cosign_rules = [r for r in all_rules if "verifyImages" in r]
    assert cosign_rules, "Kyverno must enforce Cosign verifyImages"
    for r in cosign_rules:
        res = r["match"]["any"][0]["resources"]
        namespaces = set(res["namespaces"])
        assert namespaces == WORKLOAD_NAMESPACES
        assert res["selector"]["matchLabels"] == {"app.kubernetes.io/part-of": "velura"}

    verify_policy = next(
        cp for cp in cluster_policies if cp["metadata"]["name"] == "velura-verify-cosign-images"
    )
    for r in verify_policy["spec"]["rules"]:
        assert (
            r["match"]["any"][0]["resources"]["selector"]["matchLabels"]
            == {"app.kubernetes.io/part-of": "velura"}
        )

    deployments = [
        (p, doc)
        for p, doc in docs
        if doc.get("kind") == "Deployment" and doc["metadata"].get("namespace") in WORKLOAD_NAMESPACES
    ]
    assert deployments
    # Agent-platform workloads (coordinator / data-agent / support-chat / qdrant) are
    # intentionally outside the velura-verify-cosign-images selector: they run
    # CI-built (unsigned) images or upstream qdrant, so they carry the dedicated
    # `velura-aiops-agents` part-of label instead of `velura` (which triggers the
    # Enforce cosign signature gate). Every other workload Deployment must be `velura`.
    allowed_part_of = {"velura", "velura-aiops-agents"}
    for p, dep in deployments:
        assert dep["metadata"]["labels"].get("app.kubernetes.io/part-of") in allowed_part_of, (
            f"Deployment {dep['metadata']['name']} in {p} missing app.kubernetes.io/part-of: velura"
        )
        assert (
            dep["spec"]["template"]["metadata"]["labels"].get("app.kubernetes.io/part-of")
            in allowed_part_of
        ), f"Pod template {dep['metadata']['name']} in {p} missing app.kubernetes.io/part-of: velura"

    policy_text = "\n".join(yaml.safe_dump(cp) for cp in cluster_policies)
    assert "runAsNonRoot: true" in policy_text
    assert "allowPrivilegeEscalation: false" in policy_text

    stores = [doc for _, doc in docs if doc.get("kind") == "ClusterSecretStore"]
    assert stores and stores[0]["spec"]["provider"]["vault"]["server"].startswith("https://vault.")
    ext_secrets = [doc for _, doc in docs if doc.get("kind") == "ExternalSecret"]
    # Core zero-trust namespaces plus the data-platform project namespaces
    # (data-platform, datahub) and the foundation observability namespace
    # (alertmanager-config ExternalSecret added in k8s/data-platform/10-external-secrets.yaml).
    assert {es["metadata"]["namespace"] for es in ext_secrets} == WORKLOAD_NAMESPACES | {
        "data-platform",
        "datahub",
        "observability",
        "card-fraud",
    }

    banking_es = next(es for es in ext_secrets if es["metadata"]["namespace"] == "banking-core")
    banking_keys = {item["secretKey"] for item in banking_es["spec"]["data"]}
    assert {"username", "password", "aws_emulator_ca_crt"}.issubset(banking_keys)

    aiops_es = next(es for es in ext_secrets if es["metadata"]["namespace"] == "aiops-agents")
    aiops_keys = {item["secretKey"] for item in aiops_es["spec"]["data"]}
    assert {"llm_base_url", "llm_api_key", "llm_model"}.issubset(aiops_keys)

    # Data-platform secrets come from Vault through per-namespace stores; none of the
    # manifests may inline literal secret values (only remoteRef data or templates).
    for es in ext_secrets:
        if es["metadata"]["namespace"] not in {"data-platform", "datahub", "observability", "card-fraud"}:
            continue
        store = es["spec"]["secretStoreRef"]["name"]
        assert store == f"velura-{es['metadata']['namespace']}"
        for item in es["spec"]["data"]:
            assert "remoteRef" in item and "value" not in item
    by_ns_name = {(es["metadata"]["namespace"], es["metadata"]["name"]): es for es in ext_secrets}
    assert {"admin-password", "postgres-password", "webserver-secret-key"} == {
        i["secretKey"] for i in by_ns_name[("data-platform", "airflow-secrets")]["spec"]["data"]
    }
    assert {"username", "password", "email", "urn"} == {
        i["secretKey"] for i in by_ns_name[("datahub", "datahub-admin-credentials")]["spec"]["data"]
    }
    assert {"alertmanager.yaml", "smtp-auth-password"} == {
        i["secretKey"] for i in by_ns_name[("observability", "alertmanager-config")]["spec"]["data"]
    }
    assert by_ns_name[("data-platform", "ghcr-pull")]["spec"]["target"]["template"]["type"] == (
        "kubernetes.io/dockerconfigjson"
    )


def test_cnpg_barman_canary_rtx4060_and_observability() -> None:
    docs = _load_all_k8s_docs()

    # CloudNativePG + Barman PITR (no 127.0.0.1 loopback; uses aws-emulator-host + endpointCA)
    cnpg_clusters = [doc for _, doc in docs if doc.get("kind") == "Cluster"]
    assert len(cnpg_clusters) == 1
    barman = cnpg_clusters[0]["spec"]["backup"]["barmanObjectStore"]
    assert barman["destinationPath"].startswith("s3://")
    assert "9297" in barman["endpointURL"]
    assert "127.0.0.1" not in barman["endpointURL"]
    assert "aws-emulator-host.banking-core.svc.cluster.local:9297" in barman["endpointURL"]
    assert barman["endpointCA"] == {"name": "banking-core-secrets", "key": "aws_emulator_ca_crt"}

    # Shadow / Canary HTTPRoute & Alertmanager rollback rule + ServiceMonitors + promotion-bridge
    svc_names = {
        (doc["metadata"].get("namespace"), doc["metadata"]["name"])
        for _, doc in docs
        if doc.get("kind") == "Service"
    }
    for track in ("velura-scorer-champion", "velura-scorer-shadow", "velura-scorer-canary"):
        assert ("risk-hotpath", track) in svc_names
    assert ("aiops-agents", "promotion-bridge") in svc_names
    assert ("banking-core", "aws-emulator-host") in svc_names
    assert ("streaming-data", "aws-emulator-host") in svc_names

    # Verify promotion-bridge Deployment & mobile-bff Kafka bootstrap DNS; outbox-s3-shipper is retired
    dep_by_name = {
        (doc["metadata"]["namespace"], doc["metadata"]["name"]): doc
        for _, doc in docs
        if doc.get("kind") == "Deployment"
    }
    promo_dep = dep_by_name[("aiops-agents", "promotion-bridge")]
    promo_c = promo_dep["spec"]["template"]["spec"]["containers"][0]
    assert promo_c["image"] == "ghcr.io/royal2005-coder/promotion-bridge:v1.0.0"
    assert promo_c["securityContext"]["runAsNonRoot"] is True
    assert promo_c["securityContext"]["allowPrivilegeEscalation"] is False
    assert promo_c["ports"][0]["containerPort"] == 8095

    bff_env = {
        e["name"]: e["value"]
        for e in dep_by_name[("banking-core", "mobile-bff")]["spec"]["template"]["spec"]["containers"][0]["env"]
    }
    assert bff_env["KAFKA_BOOTSTRAP_SERVERS"] == "velura-kafka-kafka-bootstrap.streaming-data.svc.cluster.local:9092"

    assert ("streaming-data", "outbox-s3-shipper") not in dep_by_name

    routes = [doc for _, doc in docs if doc.get("kind") == "HTTPRoute"]
    assert len(routes) == 1
    assert routes[0]["metadata"]["annotations"]["velura.io/canary-progression"] == "100/0 -> 90/10 -> 50/50 -> 0/100"
    filters = routes[0]["spec"]["rules"][0]["filters"]
    assert any(f["type"] == "RequestMirror" for f in filters)

    prom_rules = [doc for _, doc in docs if doc.get("kind") == "PrometheusRule"]
    assert prom_rules and prom_rules[0]["metadata"]["namespace"] == "risk-hotpath"
    prom_rule_text = yaml.safe_dump(prom_rules[0])
    for metric_name in (
        "velura_auth_request_duration_seconds_bucket",
        "velura_auth_fallback_total",
        "velura_auth_requests_total",
    ):
        assert metric_name in prom_rule_text

    svc_monitors = [doc for _, doc in docs if doc.get("kind") == "ServiceMonitor"]
    assert len(svc_monitors) >= 2
    assert all(sm["metadata"]["namespace"] == "risk-hotpath" for sm in svc_monitors)

    # rtx4060-llm-host & aws-emulator-host manual Endpoints (never 127.0.0.1/host.docker.internal)
    for ep_name, expected_port in (
        ("rtx4060-llm-host", 8085),
        ("aws-emulator-host", 9297),
    ):
        matching_eps = [
            doc
            for _, doc in docs
            if doc.get("kind") == "Endpoints" and doc["metadata"]["name"] == ep_name
        ]
        assert matching_eps, f"Missing Endpoints {ep_name}"
        for ep in matching_eps:
            ip = ep["subsets"][0]["addresses"][0]["ip"]
            port = ep["subsets"][0]["ports"][0]["port"]
            assert port == expected_port
            assert ip not in {"127.0.0.1", "localhost", "host.docker.internal"}

    # Coroot eBPF DaemonSet & OTel Collector
    daemonsets = [doc for _, doc in docs if doc.get("kind") == "DaemonSet"]
    assert any("coroot" in ds["metadata"]["name"] for ds in daemonsets)
    assert ("observability-sec", "otel-collector") in svc_names


def test_grafana_sre_operational_dashboard_json() -> None:
    dash_path = K8S_DIR / "observability-sec" / "dashboards" / "grafana-sre-operational-health.json"
    data = json.loads(dash_path.read_text(encoding="utf-8"))
    assert data["uid"] == "velura-sre-operational-health"
    assert data["schemaVersion"] == 39
    assert len(data["panels"]) >= 8
    titles = " ".join(p["title"] for p in data["panels"])
    assert "Circuit Breaker" in titles
    assert "Kyverno" in titles
    assert "Coroot eBPF" in titles
    assert "RTX 4060" in titles


def test_kfp_scheduled_pipeline_matches_source() -> None:
    """The scheduled KFP CronJob ConfigMap copy must stay byte-identical to simulation/kfp."""
    scheduled = K8S_DIR / "data-platform" / "kfp" / "pipeline_bank_fraud.py"
    source = REPO_ROOT / "simulation" / "kfp" / "pipeline_bank_fraud.py"
    assert scheduled.read_bytes() == source.read_bytes()


def test_backup_and_unseal_manifests() -> None:
    docs = [doc for _, doc in _load_all_k8s_docs()]
    crons = {d["metadata"]["name"]: d for d in docs if d.get("kind") == "CronJob"}
    for name in ("velura-backup", "velura-backup-mlflow", "vault-snapshot-backup", "vault-unseal"):
        assert name in crons, name
        spec = crons[name]["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        assert spec["securityContext"]["runAsNonRoot"] is True
        assert spec["containers"][0]["image"] == "ghcr.io/royal2005-coder/velura-backup:1.1.0"
        assert spec["containers"][0]["securityContext"]["allowPrivilegeEscalation"] is False
    assert "velura-bank-fraud-train" in crons


def test_lakehouse_stack_and_pod_security_restricted() -> None:
    docs = _load_all_k8s_docs()

    # data-platform enforces Pod Security restricted (workloads are compliant).
    ns_doc = next(
        doc
        for _, doc in docs
        if doc.get("kind") == "Namespace" and doc["metadata"]["name"] == "data-platform"
    )
    assert ns_doc["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == "restricted"

    # Lakehouse secrets are pulled from Vault through ESO (no inline values).
    by_ns_name = {
        (doc["metadata"].get("namespace"), doc["metadata"]["name"]): doc
        for _, doc in docs
        if doc.get("kind") == "ExternalSecret"
    }
    lakehouse = by_ns_name[("data-platform", "lakehouse-secrets")]
    assert lakehouse["spec"]["secretStoreRef"]["name"] == "velura-data-platform"
    assert {"postgres-password", "s3-access-key", "s3-secret-key"} == {
        item["secretKey"] for item in lakehouse["spec"]["data"]
    }
    s3_es = by_ns_name[("streaming-data", "lakehouse-s3")]
    assert s3_es["spec"]["secretStoreRef"]["name"] == "velura-streaming-data"
    assert {"s3-access-key", "s3-secret-key"} == {
        item["secretKey"] for item in s3_es["spec"]["data"]
    }

    # Trino + Hive Metastore deployments are restricted-compliant.
    for name in ("trino", "hive-metastore", "hive-metastore-postgres"):
        dep = next(
            doc
            for _, doc in docs
            if doc.get("kind") == "Deployment"
            and doc["metadata"]["namespace"] == "data-platform"
            and doc["metadata"]["name"] == name
        )
        pod_spec = dep["spec"]["template"]["spec"]
        psec = pod_spec["securityContext"]
        assert psec["runAsNonRoot"] is True, name
        assert psec["seccompProfile"]["type"] == "RuntimeDefault", name
        for c in pod_spec["containers"]:
            csec = c["securityContext"]
            assert csec["allowPrivilegeEscalation"] is False, (name, c["name"])
            assert "ALL" in csec["capabilities"]["drop"], (name, c["name"])

    # Contract-generated KafkaTopic CRs are attached to the streaming-kafka overlay.
    overlay = (REPO_ROOT / "k8s/clusters/velura/overlays/streaming-kafka/kustomization.yaml").read_text(
        encoding="utf-8"
    )
    assert "contracts/generated/kafka-topics.yaml" in overlay

    # Kafka Connect Iceberg sink: worker + one connector per contract topic.
    kafka_docs = [doc for p, doc in docs if p.name == "kafka-connect-iceberg.yaml"]
    connect = next(doc for doc in kafka_docs if doc["kind"] == "KafkaConnect")
    assert connect["spec"]["image"].startswith("ghcr.io/royal2005-coder/velura-kafka-connect-iceberg:")
    connectors = [doc for doc in kafka_docs if doc["kind"] == "KafkaConnector"]
    assert len(connectors) == 7
    for conn in connectors:
        cfg = conn["spec"]["config"]
        assert conn["spec"]["class"] == "org.apache.iceberg.connect.IcebergSinkConnector"
        assert cfg["iceberg.catalog.type"] == "hive"
        assert cfg["iceberg.catalog.uri"].startswith("thrift://hive-metastore.data-platform.svc")
        assert cfg["iceberg.catalog.io-impl"] == "org.apache.iceberg.aws.s3.S3FileIO"
        assert cfg["iceberg.catalog.s3.access-key-id"].startswith("${env:")
        assert cfg["iceberg.catalog.s3.secret-access-key"].startswith("${env:")

    # dbt runtime CronJob builds models from the repo checkout (git-sync init).
    dbt = next(
        doc
        for _, doc in docs
        if doc.get("kind") == "CronJob" and doc["metadata"]["name"] == "velura-dbt-banking"
    )
    pod_spec = dbt["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    assert pod_spec["initContainers"][0]["name"] == "git-sync"
    assert pod_spec["containers"][0]["image"].startswith("ghcr.io/royal2005-coder/velura-dbt-trino:")


def test_observability_alert_rules_kustomization() -> None:
    # The data-platform alert-rule ConfigMap is rendered by its own overlay and
    # deployed by a dedicated Flux Kustomization owned by the data-platform project.
    overlay = (
        REPO_ROOT / "k8s/clusters/velura/overlays/observability-alert-rules/kustomization.yaml"
    ).read_text(encoding="utf-8")
    assert "../../../../../observability/alert-rules" in overlay
    gen = (REPO_ROOT / "observability/alert-rules/kustomization.yaml").read_text(encoding="utf-8")
    assert "name: velura-data-platform-alert-rules" in gen
    assert "namespace: observability" in gen
    assert "rules.yaml=velura-data-platform.yaml" in gen
    vm = (REPO_ROOT / "observability/vmalert-data-platform/vmalert-data-platform.yaml").read_text(encoding="utf-8")
    assert "name: vmalert-data-platform" in vm
    assert "configMap:" in vm and "name: velura-data-platform-alert-rules" in vm
    assert "- -rule=/etc/vmalert/rules.yaml" in vm
    assert "vmalert-data-platform.yaml" in overlay

    syncs = (REPO_ROOT / "k8s/flux-fleet/syncs/data-platform.yaml").read_text(encoding="utf-8")
    assert "name: velura-observability-alert-rules" in syncs
    assert "./k8s/clusters/velura/overlays/observability-alert-rules" in syncs
    tenants = (REPO_ROOT / "k8s/flux-fleet/tenants/data-platform.yaml").read_text(encoding="utf-8")
    assert "name: velura-flux-data-platform-observability" in tenants
    assert "namespace: observability" in tenants


def test_psa_enforce_ml_namespaces_and_workloads() -> None:
    # kserve/kubeflow/velura-sim namespaces enforce Pod Security restricted.
    ns = (REPO_ROOT / "k8s/namespaces/psa-workload-namespaces.yaml").read_text(encoding="utf-8")
    for name in ("kserve", "kubeflow", "velura-sim"):
        assert f"name: {name}" in ns
    assert ns.count("pod-security.kubernetes.io/enforce: restricted") >= 3
    ns_kust = (REPO_ROOT / "k8s/namespaces/kustomization.yaml").read_text(encoding="utf-8")
    assert "psa-workload-namespaces.yaml" in ns_kust
    # External workloads remediated through partial SSA patches owned by the
    # data-platform tenant.
    overlay_dir = REPO_ROOT / "k8s/clusters/velura/overlays/psa-workloads"
    overlay = (overlay_dir / "kustomization.yaml").read_text(encoding="utf-8")
    for res in ("cache-deployer-deployment.yaml", "redis.yaml"):
        assert res in overlay
        assert (overlay_dir / res).exists()
    cache = (overlay_dir / "cache-deployer-deployment.yaml").read_text(encoding="utf-8")
    assert "namespace: kubeflow" in cache
    assert "allowPrivilegeEscalation: false" in cache
    assert "capabilities:" in cache and "- ALL" in cache
    redis = (overlay_dir / "redis.yaml").read_text(encoding="utf-8")
    assert "namespace: velura-sim" in redis
    assert "type: RuntimeDefault" in redis
    tenants = (REPO_ROOT / "k8s/flux-fleet/tenants/data-platform.yaml").read_text(encoding="utf-8")
    assert "name: velura-flux-data-platform-velura-sim" in tenants
    assert "namespace: velura-sim" in tenants
    syncs = (REPO_ROOT / "k8s/flux-fleet/syncs/data-platform.yaml").read_text(encoding="utf-8")
    assert "name: velura-psa-workloads" in syncs
    assert "./k8s/clusters/velura/overlays/psa-workloads" in syncs
    sim = (REPO_ROOT / "simulation/db/databases.yaml").read_text(encoding="utf-8")
    assert "capabilities: {drop: [\"ALL\"]}" in sim


def test_redpanda_console_kafka_ui() -> None:
    # Redpanda Console gives one UI for topics/messages/consumer groups,
    # schema registry and the Iceberg Kafka Connect REST API.
    console = (REPO_ROOT / "k8s/streaming-data/kafka-console.yaml").read_text(encoding="utf-8")
    assert "name: kafka-console" in console
    assert "namespace: streaming-data" in console
    assert "docker.redpanda.com/redpandadata/console@sha256:" in console
    assert "CONFIG_FILEPATH" in console
    assert "name: kafka-console-config" in console
    assert "schemaRegistry:" in console
    assert "velura-iceberg-sink" in console
    assert "allowPrivilegeEscalation: false" in console
    assert 'drop: ["ALL"]' in console
    overlay = (REPO_ROOT / "k8s/clusters/velura/overlays/streaming-kafka/kustomization.yaml").read_text(encoding="utf-8")
    assert "kafka-console.yaml" in overlay
    auth = (REPO_ROOT / "k8s/data-platform/14-kafka-console-auth.yaml").read_text(encoding="utf-8")
    assert "name: oauth2-proxy-kafka-console" in auth
    assert "--allowed-role=developer" in auth
    assert "https://kafka.royalai.dev/oauth2/callback" in auth
    proxies = (REPO_ROOT / "k8s/data-platform/04-oauth2-proxy.yaml").read_text(encoding="utf-8")
    assert "oauth2-proxy-kafka-console" in proxies
    core = (REPO_ROOT / "k8s/clusters/velura/overlays/data-platform-core/kustomization.yaml").read_text(encoding="utf-8")
    assert "14-kafka-console-auth.yaml" in core


def test_kubeflow_workflow_psa_mutation() -> None:
    # KFP workflow pods get restricted securityContext from a Kyverno mutate policy
    # (KFP 2.14.6 cannot set task securityContext directly).
    pol = (REPO_ROOT / "k8s/policies/kubeflow-workflow-psa.yaml").read_text(encoding="utf-8")
    assert "name: velura-kubeflow-workflow-psa" in pol
    assert "workflows.argoproj.io/workflow" in pol
    assert "runAsNonRoot: true" in pol
    assert "runAsUser: 10001" in pol
    assert 'drop: ["ALL"]' in pol
    kust = (REPO_ROOT / "k8s/policies/kustomization.yaml").read_text(encoding="utf-8")
    assert "kubeflow-workflow-psa.yaml" in kust
    wh = (REPO_ROOT / "k8s/observability-sec/kyverno-webhook-config.yaml").read_text(encoding="utf-8")
    assert "name: kyverno" in wh and '"kubeflow"' in wh
    obs_kust = (REPO_ROOT / "k8s/observability-sec/kustomization.yaml").read_text(encoding="utf-8")
    assert "kyverno-webhook-config.yaml" in obs_kust
    pipe = (REPO_ROOT / "simulation/kfp/pipeline_bank_fraud.py").read_text(encoding="utf-8")
    assert 'set_env_variable("HOME", "/tmp")' in pipe


def test_card_fraud_platform_cdc_and_ansible() -> None:
    # Project #1 on the data platform: card-fraud-platform banking project with
    # a core banking PostgreSQL source, Debezium CDC producer and Ansible
    # Semaphore automation service.
    ns = (REPO_ROOT / "k8s/namespaces/psa-workload-namespaces.yaml").read_text(encoding="utf-8")
    assert "name: card-fraud" in ns
    assert "velura.io/guard: enforced" in ns

    db = (REPO_ROOT / "k8s/card-fraud/01-core-banking-db.yaml").read_text(encoding="utf-8")
    assert "name: core-banking-db" in db
    assert "wal_level=logical" in db
    assert "velura-card-fraud" in db and "ExternalSecret" in db

    seed = (REPO_ROOT / "k8s/card-fraud/02-seed-job.yaml").read_text(encoding="utf-8")
    assert "name: core-banking-seed" in seed
    assert "ghcr.io/royal2005-coder/card-fraud-seed:1.0.0" in seed
    assert "runAsNonRoot: true" in seed

    dz = (REPO_ROOT / "k8s/card-fraud/03-debezium-connect.yaml").read_text(encoding="utf-8")
    assert "quay.io/debezium/connect:2.7.3.Final" in dz
    assert "velura-debezium-configs" in dz and "CONFIG_PROVIDERS" in dz
    assert 'drop: [ALL]' in dz

    reg = (REPO_ROOT / "k8s/card-fraud/05-debezium-connector-job.yaml").read_text(encoding="utf-8")
    assert "io.debezium.connector.postgresql.PostgresConnector" in reg
    assert "velura.cdc.core-banking" in reg
    assert "ExtractNewRecordState" in reg
    assert "wait-seed" in reg

    internal = (REPO_ROOT / "k8s/card-fraud/04-debezium-internal-topics.yaml").read_text(encoding="utf-8")
    for topic in ("velura-debezium-configs", "velura-debezium-offsets", "velura-debezium-status", "velura-debezium-schema-history"):
        assert topic in internal

    contract = (REPO_ROOT / "contracts/card-fraud.yaml").read_text(encoding="utf-8")
    assert "product: card-fraud" in contract
    assert "velura.cdc.core-banking.public.customers" in contract
    assert "id: card_fraud_cdc_health" in contract
    for t in ("customers", "accounts", "cards", "merchants", "ref_province_mapping", "disputes"):
        assert (REPO_ROOT / f"k8s/streaming-data/schemas/velura.cdc.core-banking.public.{t}-value.json").is_file()

    connectors = (REPO_ROOT / "k8s/streaming-data/kafka-connect-cdc-iceberg.yaml").read_text(encoding="utf-8")
    assert connectors.count("kind: KafkaConnector") == 6
    assert "card_fraud.core_banking_customers" in connectors

    sem = (REPO_ROOT / "k8s/data-platform/15-ansible-semaphore.yaml").read_text(encoding="utf-8")
    assert "semaphoreui/semaphore:v2.10.43" in sem
    assert "ansible-semaphore-secrets" in sem
    assert "oauth2-proxy-ansible" in sem
    assert "ansible.royalai.dev" in sem
    core = (REPO_ROOT / "k8s/clusters/velura/overlays/data-platform-core/kustomization.yaml").read_text(encoding="utf-8")
    assert "15-ansible-semaphore.yaml" in core
    proxies = (REPO_ROOT / "k8s/data-platform/04-oauth2-proxy.yaml").read_text(encoding="utf-8")
    assert "oauth2-proxy-ansible" in proxies

    netpol = (REPO_ROOT / "k8s/network-policies/card-fraud-netpol.yaml").read_text(encoding="utf-8")
    assert "name: default-deny-all" in netpol and "name: card-fraud-allow-matrix" in netpol
    stream_np = (REPO_ROOT / "k8s/network-policies/streaming-data-netpol.yaml").read_text(encoding="utf-8")
    assert "kubernetes.io/metadata.name: card-fraud" in stream_np

    syncs = (REPO_ROOT / "k8s/flux-fleet/syncs/data-platform.yaml").read_text(encoding="utf-8")
    assert "name: velura-card-fraud" in syncs
    assert "./k8s/clusters/velura/overlays/card-fraud" in syncs
    tenants = (REPO_ROOT / "k8s/flux-fleet/tenants/data-platform.yaml").read_text(encoding="utf-8")
    assert "namespace: card-fraud" in tenants

    for pb in ("register-debezium.yml", "verify-debezium.yml", "verify-card-fraud-platform.yml"):
        assert (REPO_ROOT / "automation/ansible/playbooks" / pb).is_file()
    assert (REPO_ROOT / "automation/ansible/files/trino_count.py").is_file()
    # Deletes are captured as tombstone-free CDC events (__op=d, __deleted=true).
    assert '"transforms.unwrap.delete.handling.mode": "rewrite"' in reg
    for t in ("customers", "accounts", "cards", "merchants", "ref_province_mapping", "disputes"):
        schema = json.loads(
            (REPO_ROOT / f"k8s/streaming-data/schemas/velura.cdc.core-banking.public.{t}-value.json").read_text(encoding="utf-8")
        )
        # Open content model: Debezium's __deleted flag is valid without a
        # schema change (adding a property would break BACKWARD compatibility).
        assert schema.get("additionalProperties") is True
        assert "__op" in schema["properties"]
    # Trino must admit the Ansible Semaphore verification pod, and the
    # card_fraud namespace is created by the lakehouse bootstrap (HMS lacks s3://).
    lakehouse = (REPO_ROOT / "k8s/data-platform/11-lakehouse.yaml").read_text(encoding="utf-8")
    assert "ansible-semaphore" in lakehouse
    bootstrap = (REPO_ROOT / "k8s/data-platform/13-lakehouse-bootstrap.yaml").read_text(encoding="utf-8")
    assert "CREATE SCHEMA IF NOT EXISTS lakehouse.card_fraud" in bootstrap
    dag = (REPO_ROOT / "airflow/dags/card_fraud_cdc_health.py").read_text(encoding="utf-8")
    assert 'dag_id="card_fraud_cdc_health"' in dag


def test_datahub_sync_governs_project_assets() -> None:
    """Project #1 datasets/topics must be owned and domain-tagged in DataHub.

    DataHub metadata-service auth is disabled behind the SSO edge, so the UI
    actor is urn:li:corpuser:__datahub_system. Without ownership on that actor
    the "Your Assets" page appears empty even though global search has data.
    """
    sync = (REPO_ROOT / "scripts/datahub-sync/sync.py").read_text(encoding="utf-8")
    assert "urn:li:domain:card-fraud-platform" in sync
    assert '"domainProperties"' in sync
    assert '"domains"' in sync
    for owner, role in (
        ("urn:li:corpuser:__datahub_system", "TECHNICAL_OWNER"),
        ("urn:li:corpuser:admin", "BUSINESS_OWNER"),
    ):
        assert owner in sync and role in sync
    assert '"ownership"' in sync
    assert '"globalTags"' in sync and '"tagProperties"' in sync
    assert '"container"' in sync and '"containerProperties"' in sync
    assert "govern_project_asset(urn, failures, container=True)" in sync

    # Full modern data-platform metadata: every component that actually runs.
    for platform in ("trino", "hive", "s3", "dbt", "airflow", "git", "spark", "flink"):
        assert f'"{platform}": (' in sync
    for urn_name in (
        "FLOW_URN", "JOB_URN", "DBT_MODEL_URN", "GIT_REPO_URN",
        "S3_CONTAINER_URN", "SILVER_STG_URN", "TAG_URN",
    ):
        assert urn_name in sync
    for aspect in ("dataFlowInfo", "dataJobInfo", "dataJobInputOutput", "upstreamLineage"):
        assert f'"{aspect}"' in sync
    assert "check_card_fraud_cdc" in sync
    # Flink is declared in GitOps but its operator is not deployed; do not fake it.
    assert "FLINK_FLOW_URN" in sync and "FLINK_JOB_URN" in sync
    assert "cdc_lineage_edges" in sync
    assert "def cdc_topic_urn(table)" in sync and 'removeprefix("core_banking_")' in sync

    cronjob = (REPO_ROOT / "k8s/data-platform/09-datahub-sync.yaml").read_text(encoding="utf-8")
    assert "ghcr.io/royal2005-coder/velura-datahub-sync:1.0.7" in cronjob
