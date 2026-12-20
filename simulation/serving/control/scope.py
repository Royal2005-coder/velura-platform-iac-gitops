"""Restrict KServe pod admission to BankOps without broadening its object selector."""
import sys

import yaml

manifests = [item for item in yaml.safe_load_all(sys.stdin) if item]
scoped = 0
for manifest in manifests:
    for hook in manifest.get('webhooks', []):
        if any('pods' in rule['resources'] for rule in hook['rules']):
            hook.setdefault('namespaceSelector', {}).setdefault('matchLabels', {})[
                'kubernetes.io/metadata.name'
            ] = 'bankops-serving'
            scoped += 1
if scoped != 1:
    raise SystemExit('Unexpected KServe pod admission rules')
yaml.safe_dump_all(manifests, sys.stdout, sort_keys=False)
