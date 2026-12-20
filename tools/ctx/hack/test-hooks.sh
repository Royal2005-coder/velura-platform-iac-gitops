#!/usr/bin/env bash
# Tests for the Claude Code hook scripts. Runs the vendored copies in
# docs/hooks/ against a throwaway repo and a private TMPDIR, so nothing here
# can touch the real ~/.claude state or a real session's markers.
set -uo pipefail
here=$(cd "$(dirname "$0")/.." && pwd)
CTX_BIN="${CTX_BIN:-$here/bin/ctx}"
HOOK="$here/docs/hooks/ctx-context.sh"
FORGET="$here/docs/hooks/ctx-forget.sh"

export TMPDIR; TMPDIR=$(mktemp -d)
PATH="$(dirname "$CTX_BIN"):$PATH"; export PATH
# The hook puts ~/.local/bin first, so a real HOME would test the installed ctx, not this build.
export HOME="$TMPDIR/home"; mkdir -p "$HOME"
# A private HOME drops ~/.gitconfig, but not a GIT_CONFIG_GLOBAL or the system config.
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
trap 'rm -rf "$TMPDIR"' EXIT

pass=0; fail=0
ok()   { pass=$((pass+1)); printf '  ok   %s\n' "$1"; }
bad()  { fail=$((fail+1)); printf '  FAIL %s\n' "$1"; }
check(){ if [ "$2" = "$3" ]; then ok "$1"; else bad "$1 (got '$2', want '$3')"; fi; }

repo=$TMPDIR/repo; mkdir -p "$repo"; cd "$repo" || exit 1
git init -q -b main . && git config user.email t@t && git config user.name T
printf 'retries = 3\n' > cfg.toml && git add -A
git commit -q -m "cap retries" --trailer "Decision:retries capped at 3" --trailer "Reversible:never" --trailer "Oracle:contract"
sha=$(git rev-parse HEAD)
printf 'x\n' > plain.txt && git add -A && git commit -q -m "chore: plain"

payload(){ printf '{"session_id":"%s"%s,"tool_name":"Edit","tool_input":{"file_path":"%s"}}' "$1" "${3:+,\"agent_id\":\"$3\"}" "$2"; }
fire(){ payload "$@" | bash "$HOOK" | wc -c | tr -d ' '; }
nonzero(){ [ "$1" -gt 0 ] && echo yes || echo no; }

echo "de-dup and re-fire"
check "first edit fires"                "$(nonzero "$(fire S1 "$repo/cfg.toml")")" yes
check "unchanged repeat is silent"      "$(fire S1 "$repo/cfg.toml")" 0
git notes --ref=incidents add -f -m "at: 2026-01-01T00:00:00Z | status: open | summary: LB melted" "$sha"
check "opened incident fires a delta"   "$(nonzero "$(fire S1 "$repo/cfg.toml")")" yes
git notes --ref=incidents add -f -m "at: 2026-01-01T00:00:00Z | status: closed | summary: LB melted" "$sha"
check "closed incident is silent"       "$(fire S1 "$repo/cfg.toml")" 0
git notes --ref=incidents add -f -m "at: 2026-01-02T00:00:00Z | status: open | summary: LB melted" "$sha"
check "REOPENED incident fires (stale baseline bug)" "$(nonzero "$(fire S1 "$repo/cfg.toml")")" yes

echo "buckets"
check "subagent gets its own report"    "$(nonzero "$(fire S1 "$repo/cfg.toml" agentA)")" yes
check "new session fires again"         "$(nonzero "$(fire S2 "$repo/cfg.toml")")" yes
check "no session_id fails open, twice" "$(printf '{"tool_name":"Edit","tool_input":{"file_path":"%s"}}' "$repo/cfg.toml" | bash "$HOOK" | wc -c | tr -d ' ')" \
                                        "$(printf '{"tool_name":"Edit","tool_input":{"file_path":"%s"}}' "$repo/cfg.toml" | bash "$HOOK" | wc -c | tr -d ' ')"

echo "silence where nothing is recorded"
check "unstated file is silent"         "$(fire S3 "$repo/plain.txt")" 0
check "outside a repo is silent"        "$(fire S3 "$TMPDIR/nowhere.txt")" 0
check "no file_path is silent"          "$(printf '{"session_id":"S3","tool_name":"Bash","tool_input":{}}' | bash "$HOOK" | wc -c | tr -d ' ')" 0
# Cut at the newline, the path would name cfg.toml, whose context this session has not seen.
check "a path with a newline is silent" "$(fire S5 "$repo/cfg.toml\\nx")" 0

echo "an edit is reported for its lines"
printf 'a = 1\nb = 2\n' > two.py && git add -A && git commit -q -m "a" --trailer "Decision:a is one" --trailer "Rejected:a as zero"
printf 'a = 1\nb = 2\nc = 3\n' > two.py && git add -A && git commit -q -m "c" --trailer "Decision:c is three"
efire(){ jq -n --arg s "$1" --arg f "$2" --arg o "$3" '{session_id:$s,tool_name:"Edit",tool_input:{file_path:$f,old_string:$o}}' | bash "$HOOK"; }
out=$(efire E1 "$repo/two.py" "c = 3")
check "the edited line's decision is shown"     "$(printf '%s' "$out" | grep -c 'c is three')" 1
check "other lines' decisions are not"          "$(printf '%s' "$out" | grep -c 'a is one')" 0
check "they are counted"                        "$(printf '%s' "$out" | grep -c 'elsewhere: 1')" 1
check "the same lines again are silent"         "$(efire E1 "$repo/two.py" "c = 3" | wc -c | tr -d ' ')" 0
out=$(efire E1 "$repo/two.py" "a = 1")
check "other lines show what was not seen"      "$(printf '%s' "$out" | grep -c 'a is one')" 1
check "and not what was"                        "$(printf '%s' "$out" | grep -c 'c is three')" 0
check "back to the first lines is silent"       "$(efire E1 "$repo/two.py" "c = 3" | wc -c | tr -d ' ')" 0
git notes --ref=incidents add -m "at: 2026-01-01T00:00:00Z | status: open | summary: a broke prod" "$(git log -1 --format=%H --grep='a is one')"
out=$(efire E4 "$repo/two.py" "c = 3")
check "an incident on other lines is shown"     "$(printf '%s' "$out" | grep -c 'a broke prod')" 1
efire E4 "$repo/two.py" "a = 1" >/dev/null
check "back and forth stays silent"             "$(efire E4 "$repo/two.py" "c = 3" | wc -c | tr -d ' ')" 0
git notes --ref=incidents remove "$(git log -1 --format=%H --grep='a is one')" 2>/dev/null
out=$(jq -n --arg f "$repo/two.py" '{session_id:"E2",tool_name:"Write",tool_input:{file_path:$f,content:"x"}}' | bash "$HOOK")
check "a Write gets the whole file"             "$(printf '%s' "$out" | grep -o -e 'a is one' -e 'c is three' | wc -l | tr -d ' ')" 2
out=$(efire E3 "$repo/two.py" "not committed text")
check "text not in HEAD gets the whole file"    "$(printf '%s' "$out" | grep -o -e 'a is one' -e 'c is three' | wc -l | tr -d ' ')" 2
# old_string holds newlines; read whole, the edit of b and c reaches c's decision too.
check "a multi-line old_string is read whole"   "$(efire E5 "$repo/two.py" "$(printf 'b = 2\nc = 3')" | grep -c 'c is three')" 1

echo "forget"
mkdir -p "$TMPDIR/ctx-hook-seen/keepme/parent"; touch "$TMPDIR/ctx-hook-seen/keepme/parent/m"
printf '{"session_id":"S1"}' | bash "$FORGET"
check "forget clears its own session"   "$(nonzero "$(fire S1 "$repo/cfg.toml")")" yes
check "forget leaves other sessions"    "$([ -f "$TMPDIR/ctx-hook-seen/keepme/parent/m" ] && echo kept || echo gone)" kept
printf '{"session_id":"never-existed"}' | bash "$FORGET"; check "forget on a missing dir exits 0" "$?" 0
printf '{}' | bash "$FORGET"; check "forget with no session_id exits 0" "$?" 0

echo "safety"
mkdir -p "$TMPDIR/canary"; touch "$TMPDIR/canary/f"
printf '{"session_id":"../canary"}' | bash "$FORGET"
check "forget cannot traverse out"      "$([ -f "$TMPDIR/canary/f" ] && echo safe || echo ESCAPED)" safe
payload "../canary" "$repo/cfg.toml" | bash "$HOOK" >/dev/null
check "hook markers stay under ctx-hook-seen" "$(find "$TMPDIR" -type f -newer "$TMPDIR/canary/f" -not -path "$TMPDIR/ctx-hook-seen/*" -not -path "$repo/*" | wc -l | tr -d ' ')" 0

echo "prune"
mkdir -p "$TMPDIR/ctx-hook-seen/stale/parent"; touch "$TMPDIR/ctx-hook-seen/stale/parent/old"
# BSD date (macOS) spells "three days ago" -v-3d, GNU date -d; BusyBox takes only -d @<epoch>.
# touch -t takes any of their output.
old=$(date -v-3d +%Y%m%d%H%M 2>/dev/null || date -d '3 days ago' +%Y%m%d%H%M 2>/dev/null ||
  date -d "@$(( $(date +%s) - 3 * 86400 ))" +%Y%m%d%H%M)
touch -t "$old" "$TMPDIR/ctx-hook-seen/stale/parent/old" "$TMPDIR/ctx-hook-seen/stale" "$TMPDIR/ctx-hook-seen"
fire S9 "$repo/cfg.toml" >/dev/null
check "stale marker expired"            "$([ -f "$TMPDIR/ctx-hook-seen/stale/parent/old" ] && echo kept || echo expired)" expired
check "root survives an old mtime"      "$([ -d "$TMPDIR/ctx-hook-seen" ] && echo yes || echo no)" yes
check "fresh markers survive"           "$(nonzero "$(find "$TMPDIR/ctx-hook-seen" -type f | wc -l | tr -d ' ')")" yes

echo "metrics"
log=$TMPDIR/metrics/hook.jsonl
mfire(){ payload "$@" | CTX_HOOK_LOG="$log" bash "$HOOK" >/dev/null; }
check "no CTX_HOOK_LOG writes no log"   "$([ -e "$log" ] && echo written || echo none)" none
mfire M1 "$repo/cfg.toml"
check "a fire writes one line"          "$(wc -l <"$log" | tr -d ' ')" 1
check "the line is valid JSON"          "$(tail -1 "$log" | jq -r .outcome)" full
check "it counts the stated decision"   "$(tail -1 "$log" | jq -r '"\(.active) \(.never) \(.incidents) \(.removed)"')" "1 1 1 false"
check "it names the repo, not the file" "$(tail -1 "$log" | jq -r .repo)" repo
mfire M1 "$repo/cfg.toml"
check "an unchanged repeat is logged"   "$(tail -1 "$log" | jq -r .outcome)" unchanged
mfire M1 "$repo/plain.txt"
check "an unstated file is logged"      "$(tail -1 "$log" | jq -r .outcome)" unrecorded
mfire M1 "$TMPDIR/nowhere.txt"
check "outside a repo is logged"        "$(tail -1 "$log" | jq -r .outcome)" outside-repo
git -C "$repo" config blame.ignoreRevsFile .git-blame-ignore-revs
mfire M1 "$repo/cfg.toml"
check "missing ignore file still reports, with its warning as news" "$(tail -1 "$log" | jq -r .outcome)" delta
mfire M1 "$repo/cfg.toml"
check "the same warning is not news twice" "$(tail -1 "$log" | jq -r .outcome)" unchanged
git -C "$repo" config --unset blame.ignoreRevsFile
check "no line carries a path"          "$(grep -c -e "$repo/" -e cfg.toml -e plain.txt -e nowhere "$log" | tr -d ' ')" 0
check "the ms field is a number"        "$(jq -r '.ms | type' "$log" | sort -u)" number

rel=$TMPDIR/relcwd; mkdir -p "$rel"
(cd "$rel" && payload M2 "$repo/cfg.toml" | CTX_HOOK_LOG=hook.jsonl bash "$HOOK" >/dev/null)
check "a relative CTX_HOOK_LOG is ignored" "$([ -e "$rel/hook.jsonl" ] && echo written || echo none)" none
if [ "$(id -u)" -eq 0 ]; then
  echo "  skip an unwritable log stays off stderr (root writes through chmod 444)"
else
  ro=$TMPDIR/ro/hook.jsonl; mkdir -p "$(dirname "$ro")"; : >"$ro"; chmod 444 "$ro"
  check "an unwritable log stays off stderr" "$(payload M3 "$repo/cfg.toml" | CTX_HOOK_LOG="$ro" bash "$HOOK" 2>&1 >/dev/null | wc -c | tr -d ' ')" 0
fi

echo "jq calls and outcome labels"
shim=$TMPDIR/shim; mkdir -p "$shim"; calls=$TMPDIR/jq-calls
# shellcheck disable=SC2016 # $1 and $@ belong to the generated script, not to this one
printf '#!/bin/sh\necho x >>"%s"\n[ -n "${JQ_FAIL_N:-}" ] && [ "$1" = "-n" ] && exit 1\nexec "%s" "$@"\n' "$calls" "$(command -v jq)" >"$shim/jq"
chmod +x "$shim/jq"
jqcount(){ : >"$calls"; payload "$@" | PATH="$shim:$PATH" bash "$HOOK" >/dev/null; wc -l <"$calls" | tr -d ' '; }
check "a fire without a log runs jq 3 times"      "$(jqcount J1 "$repo/cfg.toml")" 3
check "an unrecorded file runs jq twice"          "$(jqcount J1 "$repo/plain.txt")" 2
check "an edit narrowed by its text runs jq 3 times" "$(: >"$calls"; jq -n --arg f "$repo/two.py" '{session_id:"J4b",tool_name:"Edit",tool_input:{file_path:$f,old_string:"c = 3"}}' | PATH="$shim:$PATH" bash "$HOOK" >/dev/null; wc -l <"$calls" | tr -d ' ')" 3
payload J2 "$repo/cfg.toml" | PATH="$shim:$PATH" JQ_FAIL_N=1 CTX_HOOK_LOG="$log" bash "$HOOK" >/dev/null
check "a failed output is not logged as full"   "$(tail -1 "$log" | jq -r .outcome)" output-failed
badctx=$TMPDIR/badctx; mkdir -p "$badctx"; printf '#!/bin/sh\necho not json\n' >"$badctx/ctx"; chmod +x "$badctx/ctx"
payload J3 "$repo/cfg.toml" | PATH="$badctx:$PATH" CTX_HOOK_LOG="$log" bash "$HOOK" >/dev/null
check "an unreadable report is not unrecorded"  "$(tail -1 "$log" | jq -r .outcome)" report-unparsed
# A ctx whose compile works but whose render and text fallback both fail, then one whose render
# prints nothing: neither showed the agent anything, so neither is full, nor unchanged.
rfail=$TMPDIR/rfail; mkdir -p "$rfail"
# shellcheck disable=SC2016 # $* and $@ belong to the generated script
printf '#!/bin/sh\ncase " $* " in *" json "*) exec "%s" "$@";; esac\nexit 1\n' "$CTX_BIN" >"$rfail/ctx"
chmod +x "$rfail/ctx"
check "a failed render prints nothing"          "$(payload R1 "$repo/cfg.toml" | PATH="$rfail:$PATH" CTX_HOOK_LOG="$log" bash "$HOOK" | wc -c | tr -d ' ')" 0
check "a failed render is not logged as full"   "$(tail -1 "$log" | jq -r .outcome)" render-failed
rempty=$TMPDIR/rempty; mkdir -p "$rempty"
# shellcheck disable=SC2016 # $1 and $@ belong to the generated script
printf '#!/bin/sh\n[ "$1" = render ] && exit 0\nexec "%s" "$@"\n' "$CTX_BIN" >"$rempty/ctx"
chmod +x "$rempty/ctx"
payload R2 "$repo/cfg.toml" | PATH="$rempty:$PATH" CTX_HOOK_LOG="$log" bash "$HOOK" >/dev/null
check "an empty first render is not unchanged"  "$(tail -1 "$log" | jq -r .outcome)" render-failed
payload R2 "$repo/cfg.toml" | CTX_HOOK_LOG="$log" bash "$HOOK" >/dev/null
check "and leaves no baseline: next is full"    "$(tail -1 "$log" | jq -r .outcome)" full

echo "robustness"
check "HOME unset does not abort"       "$(printf '{"tool_name":"Bash","tool_input":{}}' | env -u HOME bash "$HOOK" >/dev/null 2>&1; echo $?)" 0
stub=$TMPDIR/stub; mkdir -p "$stub"; for t in md5sum md5 shasum; do printf '#!/bin/sh\nexit 127\n' > "$stub/$t"; chmod +x "$stub/$t"; done
check "no hasher fails open, no stderr" "$(payload S4 "$repo/cfg.toml" | PATH="$stub:$PATH" bash "$HOOK" 2>&1 >/dev/null | wc -c | tr -d ' ')" 0

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
