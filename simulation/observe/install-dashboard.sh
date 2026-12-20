#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
k(){ kubectl -n velura-sim --request-timeout=90s "$@" 2> >(grep -v 'config.yaml.d: permission denied' >&2); }
bash publish.sh
k create configmap bankops-dashboard --from-file=index.html --from-file=server.py --dry-run=client -o yaml | k apply -f -
revision=$(sha256sum server.py index.html | sha256sum | cut -c1-16)
k apply -f dashboard.yaml
k patch deployment bankops-dashboard -p "{\"spec\":{\"template\":{\"metadata\":{\"annotations\":{\"revision\":\"$revision\"}}}}}"
k rollout status deployment/bankops-dashboard --timeout=80s
dropin=$HOME/.config/systemd/user/velura-collect.service.d
mkdir -p "$dropin"
printf '[Service]\nExecStartPost=/bin/bash %s/publish.sh\n' "$PWD" > "$dropin/bankops-dashboard.conf"
systemctl --user daemon-reload
