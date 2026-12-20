# Context-as-code with `ctx` (vendored from ba-ailab/tools/ctx)

Velura uses [`ctx`](https://gitlab.tlc.ba-ailab.com/ba-ailab/tools/ctx) —
"Documents as Commit, Code as Context" — so the reasoning behind an
infrastructure or contract change lives in the same git commit as the change.
The tool is vendored read-only under `tools/ctx/` (Go standard library + `git`
only); we do not modify the upstream source in this repo.

## Model

- The **commit is the document**: `Decision:` (and optional `Rejected:`,
  `Moved-From:`) trailers on the commit that implements the change.
- `refs/notes/decisions` is a **derived index** rebuilt by `ctx reindex` from
  `Supersedes:` trailers.
- `git blame -C` is the index from code back to decision. `ctx for <path>`
  compiles the active decisions for the file an agent is about to edit.
- `.ctx-gate-paths` lists the gated paths: `k8s/`, `contracts/`,
  `helm-values/`, `observability/`, `tools/ctx/`, `.github/workflows/`.
- `.git-blame-ignore-revs` protects decisions from mechanical reformat sweeps.

## Trailers every gated commit must carry

```
Decision:   <what was decided, and why>
Rejected:   <alternative considered and rejected>   (repeatable)
Reversible: true | restore-only | never
Oracle:     drift | test | contract
```

`Reversible: never` requires an `Oracle:` — a one-way door with no detection
mechanism is a change nobody will notice going wrong.

## Local use

```sh
# From the repo root (binary built by make -C tools/ctx build):
tools/ctx/bin/ctx gate                       # check HEAD / staged files
tools/ctx/bin/ctx for k8s/streaming-data/kafka-console.yaml -format yaml
tools/ctx/bin/ctx for contracts/banking.yaml -format json
tools/ctx/bin/ctx reindex                     # rebuild refs/notes/decisions
```

`ctx init -hooks` configures notes refspecs and installs the commit-msg hook;
do this once per clone. CI builds the binary from source, so no checked-in
binary is required.

## CI

`.github/workflows/ctx-context-ci.yml` runs on every push:

1. checkout with `fetch-depth: 0` (shallow clones make `git blame` lie),
2. fetch `refs/notes/*`,
3. `make -C tools/ctx build`,
4. `tools/ctx/bin/ctx gate -m <HEAD commit message>`,
5. `tools/ctx/bin/ctx reindex` and `ctx for` on the key DataOps files.

## Why this matters for the data platform

The platform's contracts, Iceberg sinks, dbt models, PSA remediations and Kafka
UI are all GitOps-managed. `ctx` makes their "why" travel with the code: when
an agent edits `contracts/banking.yaml` or `k8s/data-platform/11-lakehouse.yaml`,
`ctx for` returns the exact active decisions (e.g. why HMS uses S3A and ESO,
why the Connect worker flushes every 10s) instead of relying on stale chat
memory or a mutable document.
