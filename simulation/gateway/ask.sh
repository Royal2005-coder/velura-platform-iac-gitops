#!/bin/bash
# Usage: ask.sh team|policy "question"   or   ask.sh risk
set -euo pipefail
agent=${1:?agent}
body=$(jq -nc --arg agent "$agent" --arg question "${2-}" \
  'if $agent == "risk" then {agent: $agent} else {agent: $agent, question: $question} end')
exec curl -fsS --max-time 840 --unix-socket "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/velura-support.sock" \
  -H 'Content-Type: application/json' -d "$body" http://support/v1/support
