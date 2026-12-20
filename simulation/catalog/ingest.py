"""Materialize successful OpenLineage dependency edges into a local DataHub store."""

import json
from pathlib import Path

from datahub.emitter.mce_builder import make_dataset_urn
from datahub.emitter.mcp import MetadataChangeProposalWrapper
from datahub.lite.sqlite_lite import SqliteLite
from datahub.metadata.schema_classes import UpstreamClass, UpstreamLineageClass
from openlineage.client.run import Dataset, Job, Run, RunEvent, RunState

raw = json.loads(Path("/in/lineage.json").read_text())


def dataset(d):
    return Dataset(namespace=d["namespace"], name=d["name"])


event = RunEvent(
    eventType=RunState(raw["eventType"]),
    eventTime=raw["eventTime"],
    run=Run(raw["run"]["runId"]),
    job=Job(namespace=raw["job"]["namespace"], name=raw["job"]["name"]),
    producer=raw["producer"],
    inputs=list(map(dataset, raw["inputs"])),
    outputs=list(map(dataset, raw["outputs"])),
)
if event.eventType != RunState.COMPLETE or not event.inputs or not event.outputs:
    raise ValueError("Expected a complete, nonempty batch")


def urn(d):
    return make_dataset_urn("velura", d.namespace.rstrip("/") + "/" + d.name.lstrip("/"), env="DEV")


inputs = sorted(set(map(urn, event.inputs)))
outputs = sorted(set(map(urn, event.outputs)))
if set(inputs) & set(outputs):
    raise ValueError("self-reference")


def dependencies():
    if event.job.name != "velura_medallion":
        if len(outputs) != 1:
            raise ValueError("Multi-output job needs a table dependency map")
        return {outputs[0]: inputs}
    # Direct reads in the pinned upstream DP1–3 Spark builders, excluding QA-only reads.
    tables = {"/".join(d.name.split("/")[-2:]): urn(d) for d in event.outputs}
    parents = {
        "silver/stg_transactions": ["bronze/raw_transactions", "bronze/raw_ref_province_mapping"],
        "silver/stg_customers": ["bronze/raw_customers", "bronze/raw_ref_province_mapping"],
        "gold/dim_customer": ["silver/stg_customers"],
        "gold/dim_card": ["bronze/raw_cards", "bronze/raw_accounts"],
        "gold/dim_merchant": ["bronze/raw_merchants"],
        "gold/dim_date": ["silver/stg_transactions"],
        "gold/fact_transaction": ["silver/stg_transactions", "gold/dim_card", "gold/dim_customer"],
        "gold/label_transaction": [
            "bronze/raw_accounts",
            "bronze/raw_cards",
            "bronze/raw_disputes",
            "silver/stg_transactions",
        ],
        "gold/feat_card_txn_stats_daily": ["gold/fact_transaction", "bronze/raw_disputes"],
    }
    edges = {tables[name]: sorted(tables[p] for p in refs) for name, refs in parents.items()}
    for source in event.inputs:
        edges[tables["bronze/raw_" + Path(source.name).stem]] = [urn(source)]
    if set(edges) != set(outputs):
        raise ValueError("Unexpected medallion table set")
    return edges


links = dependencies()
config = {"file": "/state/datahub.sqlite"}
store = SqliteLite.create(config)
for key, refs in links.items():
    aspect = UpstreamLineageClass(
        upstreams=[UpstreamClass(dataset=k, type="TRANSFORMED") for k in refs]
    )
    old = store.get_aspect(key, "upstreamLineage")
    if not old or old.value != aspect:
        store.write(MetadataChangeProposalWrapper(entityUrn=key, aspect=aspect))
store.close()
store = SqliteLite.create(dict(config, read_only=True))
for key, refs in links.items():
    current = store.get_aspect(key, "upstreamLineage")
    if not current or sorted(i.dataset for i in current.value.upstreams) != refs:
        raise ValueError(key)
# Keep one atomic snapshot of current MCPs for DataHub GMS migration.
snapshot = Path("/state/lineage.mcps.tmp")
with snapshot.open("w") as handle:
    for proposal in store.get_all_aspects():
        payload = proposal.to_obj(simplified_structure=True)
        line = json.dumps(payload)
        restored = MetadataChangeProposalWrapper.from_obj(json.loads(line))
        if restored.entityUrn != proposal.entityUrn or restored.aspect != proposal.aspect:
            raise ValueError("MCP conversion mismatch")
        print(line, file=handle)
snapshot.replace("/state/lineage.mcps.jsonl")
store.close()
print(
    json.dumps(
        {
            "run": event.run.runId,
            "inputs": len(inputs),
            "outputs": len(outputs),
            "edges": sum(map(len, links.values())),
        }
    )
)
