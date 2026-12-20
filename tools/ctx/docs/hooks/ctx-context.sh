#!/usr/bin/env bash
# PreToolUse (Edit|Write): inject the recorded decision context for the file
# about to be changed.
#
# An Edit is reported for the lines it replaces (`ctx for -near`): the decisions owning them, and
# what moves reach from them, in full, with a count of the decisions on other lines (`elsewhere`).
# A Write, a replace_all, or text not found once in the committed file is reported for the whole
# file. What this agent has been shown of a file accumulates (`ctx render -union`), so an edit of
# other lines shows only decisions it has not seen.
#
# Silent when: ctx is missing, the path is outside a git repo, nothing is
# actually recorded, or nothing has changed since this agent last saw this
# file's report. Otherwise: the full report on first sight, and afterwards only
# what changed. ctx-forget.sh clears the memory on compaction or resume.
#
# CTX_HOOK_LOG, when set, names a JSON-lines file that gets one line per evaluation: the outcome,
# how long it took, the repository's directory name and the size of each section. Only fixed labels
# and numbers — never a path inside the repository, a decision, or a session id — so the log can be
# summarised and published without carrying anything the repository says. A relative CTX_HOOK_LOG
# is ignored: it would resolve against whatever directory the harness ran the hook from.
set -uo pipefail
PATH="${HOME:-}/.local/bin:$PATH"

log_file="${CTX_HOOK_LOG:-}"
case "$log_file" in /*) ;; *) log_file="" ;; esac
outcome="error"; repo_label=""; counts=""
now_ms() {
  if [ -n "${EPOCHREALTIME:-}" ]; then
    local s=${EPOCHREALTIME/[.,]/}; echo $(( s / 1000 ))
  else
    perl -MTime::HiRes=time -e 'printf "%d\n", time*1000' 2>/dev/null || echo 0
  fi
}
log_line() {
  [ -n "$log_file" ] || return 0
  local ms=$(( $(now_ms) - t0 ))
  mkdir -p "$(dirname "$log_file")" 2>/dev/null || return 0
  # The group carries the 2>/dev/null: a failed >> is reported before a redirect beside it applies,
  # which would print the log's path on stderr.
  { printf '{"ts":"%s","outcome":"%s","ms":%d,"repo":"%s"%s}\n' \
    "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$outcome" "$ms" "$repo_label" "$counts" >>"$log_file"; } 2>/dev/null || true
}
if [ -n "$log_file" ]; then t0=$(now_ms); trap log_line EXIT; fi

# jq is how stdin gets parsed at all; without it there is nothing to do.
outcome="no-jq"
command -v jq >/dev/null 2>&1 || exit 0
# One jq reads stdin: the three ids on the first line, split on the unit separator (a non-blank IFS
# keeps empty fields), then a "." and the text an Edit replaces, which narrows the report to its
# lines (empty for anything else).
# A subagent shares the parent's session_id AND transcript_path (measured).
# agent_id is the only field that tells them apart, and it is absent for the
# parent; without it in the key the parent's memory silences the subagent.
# read takes one line split on the separator, so an id holding a newline or the separator would be
# cut, and a cut path names another file: such a value is dropped instead (no path is silent; no
# session id fails open).
fields=$(jq -r '([.tool_input.file_path, .session_id, .agent_id]
    | map(. // "" | tostring | if test("[\n\u001f]") then "" else . end) | join("\u001f"))
  + "\n." + (if .tool_name == "Edit" and (.tool_input.replace_all // false) != true
    then .tool_input.old_string // "" | tostring else "" end)' 2>/dev/null) || fields=""
IFS=$'\x1f' read -r file session agent <<<"${fields%%$'\n'*}"
near=""; case "$fields" in *$'\n.'*) near=${fields#*$'\n.'} ;; esac
outcome="no-file"
[ -n "$file" ] || exit 0
outcome="no-ctx"
command -v ctx >/dev/null 2>&1 || exit 0

# Ids come from the harness, but this script trusts whatever is on stdin, so
# they are hashed before touching the filesystem: no id can ever resolve to a
# path outside ctx-hook-seen, whatever it contains.
# Linux ships md5sum, macOS ships md5, most things ship shasum. With none of
# them there is no safe key, so de-dup is simply off (full report every time)
# rather than a half-built path that errors on every edit.
if command -v md5sum >/dev/null 2>&1; then h() { printf '%s' "$1" | md5sum | cut -d' ' -f1; }
elif command -v md5 >/dev/null 2>&1;    then h() { printf '%s' "$1" | md5 -q; }
elif command -v shasum >/dev/null 2>&1; then h() { printf '%s' "$1" | shasum | cut -d' ' -f1; }
else h() { return 1; }; fi
root_seen="${TMPDIR:-/tmp}/ctx-hook-seen"
seen_dir=""; marker=""
if [ -n "$session" ] && h x >/dev/null 2>&1; then
  seen_dir="$root_seen/$(h "$session")/$(h "${agent:-parent}")"
  marker="$seen_dir/$(h "$file")"
  # Expire by marker age, never by directory age (a dir's mtime does not move
  # when a file inside it is rewritten), and never touch the root itself.
  find "$root_seen" -mindepth 1 -type f -mtime +2 -delete 2>/dev/null || true
  find "$root_seen" -mindepth 1 -type d -empty -delete 2>/dev/null || true
fi

outcome="outside-repo"
dir=$(dirname "$file")
while [ -n "$dir" ] && [ "$dir" != "/" ] && [ ! -d "$dir" ]; do
  dir=$(dirname "$dir")
done
[ -d "$dir" ] || exit 0
root=$(git -C "$dir" rev-parse --show-toplevel 2>/dev/null) || exit 0
[ -n "$root" ] || exit 0
rel=${file#"$root"/}
# The directory name only, reduced to a closed alphabet so it is always a valid JSON string.
repo_label=$(basename "$root" | LC_ALL=C tr -cd 'A-Za-z0-9._-')

# The ONE compile per edit. Everything below re-renders this JSON.
outcome="compile-failed"
json=""
if [ -n "$near" ]; then
  # An older ctx without -near fails here: fall back to the whole file, never to silence.
  json=$(cd "$root" && printf '%s' "$near" | ctx for "$rel" -near - -format json 2>/dev/null) || json=""
fi
[ -n "$json" ] || json=$(cd "$root" && ctx for "$rel" -format json 2>/dev/null) || exit 0
[ -n "$json" ] || exit 0
# One jq reads the report: whether it carries an error, whether anything is recorded, and the
# metrics counts, which are built only when there is a log to write them to.
outcome="report-unparsed"
meta=$(printf '%s' "$json" | jq -r --arg log "$log_file" '
  [ (if (.error // "") != "" then "error" else "ok" end),
    ((([.active[], .superseded[], .orphaned[]] | map(select(.stated)) | length) > 0)
     or (.removed != null) or ((.elsewhere // 0) > 0)),
    (if $log == "" then "" else
      ",\"active\":\([.active[] | select(.stated)] | length)" +
      ",\"superseded\":\([.superseded[] | select(.stated)] | length)" +
      ",\"orphaned\":\([.orphaned[] | select(.stated)] | length)" +
      ",\"never\":\([.active[] | select(.stated and .reversible == "never")] | length)" +
      ",\"incidents\":\(.open_incidents | length)" +
      ",\"removed\":\(.removed != null)" +
      ",\"shallow\":\(any(.warnings[]?; startswith("shallow")))" +
      ",\"elsewhere\":\(.elsewhere // 0)"
    end)
  ] | join("\u001f")' 2>/dev/null) || exit 0
IFS=$'\x1f' read -r failed worth counts <<<"$meta"
# A report that carries an error is not a report of nothing: say so in the metrics, stay quiet.
outcome="compile-error"
[ "$failed" = "ok" ] || exit 0
outcome="unrecorded"
[ "$worth" = "true" ] || exit 0

# Rendering failed until a report comes out of it: `ctx render` and the fallback both failing, or
# a full report that renders to nothing, showed the agent nothing.
outcome="render-failed"
report=""; delta=""; preamble="Recorded decision context for this file (\`ctx for\`; a scope with a line range is the lines this edit replaces, and \`elsewhere\` counts the decisions on its other lines). Treat \`rejected\` as already-tried, \`reversible: never\` as do-not-proceed-alone, an open incident as a warning, and \`orphaned\` as a decision whose code went away without anyone retiring it:"
if [ -n "$marker" ] && [ -f "$marker" ]; then
  if report=$(printf '%s' "$json" | ctx render -since "$marker" 2>/dev/null); then
    preamble=""   # the delta carries its own one-line header
    delta=1
  else
    # An older ctx without `render`, or an unreadable baseline: fall back to
    # the full report. A hook updated ahead of its binary must get louder.
    report=$(printf '%s' "$json" | ctx render 2>/dev/null) || report=$(cd "$root" && ctx for "$rel" 2>/dev/null) || exit 0
  fi
else
  report=$(printf '%s' "$json" | ctx render 2>/dev/null) || report=$(cd "$root" && ctx for "$rel" 2>/dev/null) || exit 0
fi

# Only a delta may be empty: nothing new. An empty full report leaves the baseline alone, so the
# next edit tries the full report again rather than a delta against something never shown.
[ -n "$delta" ] || [ -n "$report" ] || exit 0
if [ -n "$delta" ]; then outcome="delta"; else outcome="full"; fi

# The baseline is what this agent has most recently been able to compare
# against, so it is refreshed on EVERY evaluation — including silent ones.
# Leaving it stale after a silent run is how a closed-then-reopened incident,
# or a second deletion of a resurrected file, went unannounced.
if [ -n "$marker" ]; then
  if mkdir -p "$seen_dir" 2>/dev/null; then
    # Everything shown so far, so a narrowed report never hides what an earlier one showed.
    if [ -f "$marker" ] && merged=$(printf '%s' "$json" | ctx render -union "$marker" 2>/dev/null) && [ -n "$merged" ]; then
      printf '%s' "$merged" > "$marker" 2>/dev/null || true
    else
      printf '%s' "$json" > "$marker" 2>/dev/null || true
    fi
  fi
fi
[ -n "$report" ] || { outcome="unchanged"; exit 0; }

jq -n --arg c "$report" --arg p "$preamble" '{
  hookSpecificOutput: {
    hookEventName: "PreToolUse",
    additionalContext: (if $p == "" then $c else $p + "\n\n" + $c end)
  }
}' || outcome="output-failed"
