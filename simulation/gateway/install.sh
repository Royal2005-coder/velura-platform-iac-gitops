#!/bin/bash
# User-level only: no root, no cluster resources, no TCP listener.
set -euo pipefail
cd "$(dirname "$0")"
dest=$HOME/.config/systemd/user
install -m 0600 velura-support.socket velura-support@.service "$dest/"
systemctl --user daemon-reload
systemctl --user enable --now velura-support.socket
