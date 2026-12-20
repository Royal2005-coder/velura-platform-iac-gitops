#!/bin/bash
# Smoke test through the private socket; leaves no pod or service process behind.
set -euo pipefail
cd "$(dirname "$0")"
sock=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/velura-support.sock
post() { curl -sS --max-time 840 --unix-socket "$sock" -H 'Content-Type: application/json' -w '\n%{http_code}' "${@:2}" "http://support/$1"; }

[[ $(stat -c %a "$sock") == 600 ]]
! ss -ltnH | grep -Eq 'velura|:18763'
[[ $(post v1/support -d '{"agent":"risk","question":"x"}' | tail -1) == 400 ]]
[[ $(post v1/support -d '{"agent":"policy","question":"card 1234567890123456"}' | tail -1) == 400 ]]
[[ $(post v1/support -H 'Transfer-Encoding: chunked' -d '{}' | tail -1) == 413 ]]
[[ $(post v1/support -d "{\"agent\":\"policy\",\"question\":\"$(printf 'x%.0s' {1..300})\"}" | tail -1) == 400 ]]
[[ $(post other -d '{}' | tail -1) == 404 ]]
[[ $(curl -sS --max-time 10 --unix-socket "$sock" -o /dev/null -w '%{http_code}' http://support/v1/support) == 501 ]]

./ask.sh risk | jq -e '.risk.authorizations > 0 and (.risk.decisions | add) == .risk.authorizations and (.risk.answer | length > 0)' >/dev/null
out=$(./ask.sh team 'What is the foreign transaction fee on a debit card?')
jq -e '.policy.sources[0].id and (.policy.answer | contains("2.5%")) and .risk.authorizations > 0' <<<"$out" >/dev/null
none=$(./ask.sh policy 'What is the capital of Neptune?')
jq -e '.policy.sources == [] and .policy.tokens == 0' <<<"$none" >/dev/null

sleep 3
! systemctl --user list-units 'velura-support@*' --no-legend | grep -q .
! kubectl -n velura-sim get pods -o name 2>/dev/null | grep -q gateway-policy
echo gateway-smoke-ok
