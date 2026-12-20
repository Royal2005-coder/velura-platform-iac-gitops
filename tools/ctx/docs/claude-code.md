# Claude Code integration

Two pieces, and they do different jobs. The **skill** teaches the agent how to
read and write the decision record when it decides to. The **hook** removes the
"when it decides to" — it fires on every edit, whether the agent thought to ask
or not.

Install both; the hook is the one that changes behaviour.

## Skill

`~/.claude/skills/ctx/SKILL.md` — loaded when a task looks like editing code in
a repository that carries decision trailers. It documents how to interpret each
field, and how to write trailers and supersessions back.

Ships with this repository; copy it to a machine with:

```sh
mkdir -p ~/.claude/skills/ctx
cp docs/skill/SKILL.md ~/.claude/skills/ctx/SKILL.md
```

Invoke it explicitly with `/ctx` when you want the agent to consult the record
before a specific change.

## Hook

Ships with this repository; install both hook scripts, from the same checkout as the binary, with:

```sh
make install-hooks      # ~/.local/share/ctx/hooks, override with HOOKDIR=
```

The paths below assume that default. Copying `docs/hooks/*.sh` anywhere else by hand works too;
wire the path you chose.

Upgrading from a setup that copied the scripts into `~/.claude/hooks/` by hand, as this guide once
said: run `make install-hooks`, change the `command` of each hook in `~/.claude/settings.json` to
the `~/.local/share/ctx/hooks/` path below, then delete the old copies. Left wired, the old copies
keep running whatever version they were copied from, whatever ctx you install.

Then wire it as a `PreToolUse` hook on `Edit|Write` in
`~/.claude/settings.json`:

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Edit|Write",
        "hooks": [
          {
            "type": "command",
            "command": "bash ~/.local/share/ctx/hooks/ctx-context.sh",
            "timeout": 15,
            "statusMessage": "Reading decision context (ctx)"
          }
        ]
      }
    ]
  }
}
```

Before any file is edited or written, the hook runs `ctx for` on it and returns
the report as `additionalContext`, so the decision record is in front of the
model *before* it makes the change rather than after.

It is a silent no-op — exit 0, no output — when any of these hold:

- `ctx` is not installed
- the target is not inside a git repository, or its path holds a newline (a
  cut path would name another file)
- nothing about the file was actually *recorded*: no `stated` decision in
  `active`/`superseded`/`orphaned`, and the path is not `removed`
- nothing has changed since this agent last saw this file's report

That last one is a diff, not a memory of having spoken. On first sight of a
file the hook stores the full report JSON as a baseline under
`$TMPDIR/ctx-hook-seen/`. Every later edit compiles the scope once, and if
the report differs from the baseline, `ctx render -since` prints **only what
appeared** — a decision retired, an incident opened, a constraint orphaned,
the file deleted, a run that failed — under a preamble saying the context
CHANGED. A passing run or an unstated commit is not news. Measured: ~800
bytes for the first fire, ~260 for a delta naming one new incident, 0 while
nothing changes.

The baseline is refreshed on every evaluation, silent ones included, so a
closed-then-reopened incident or a re-deleted file is announced rather than
masked by a stale comparison. Only the records accumulate across edits; the
removal, warnings and open incidents are always the current report's, so a
reopened incident still fires.

Three facts about the key, all measured rather than assumed:

- A subagent shares the parent's `session_id` **and** `transcript_path`.
  `agent_id` is the only field that tells them apart, and it is absent for
  the parent — so the key is `session_id` + `agent_id`, and a subagent is
  never silenced by a report only its parent was shown.
- Both ids are hashed before they touch the filesystem. The harness is the
  normal producer, but the script reads whatever is on stdin, and an id like
  `../..` must not be able to name a path outside `ctx-hook-seen`.
- No `session_id` at all fails **open**: the hook shows the full report every
  time rather than risk hiding the one thing worth surfacing.

### Compaction and resume

A long session compacts, and the injected report may be summarised away
while the baseline survives — leaving the hook silent about a decision the
agent can no longer see. `ctx-forget.sh` drops the session's baselines so the
next edit to each file starts over. `make install-hooks` installed it beside the first; wire it:

```json
"PostCompact":  [{ "hooks": [{ "type": "command", "command": "bash ~/.local/share/ctx/hooks/ctx-forget.sh", "timeout": 10 }] }],
"SessionStart": [{ "hooks": [{ "type": "command", "command": "bash ~/.local/share/ctx/hooks/ctx-forget.sh", "timeout": 10 }] }]
```

Baselines older than two days are expired by their own age, never by the
age of the directory holding them.

Adoption therefore stays genuinely incremental — the hook is invisible in a
repository that has not adopted the contract, and costs nothing there.

### What it looks like

Editing a file whose commit says `Decision: retries capped at 3 …` with
`Reversible: never` injects:

```
Recorded decision context for this file (`ctx for`). Treat `rejected` as
already-tried, `reversible: never` as do-not-proceed-alone, and an open
incident as a warning:

scope: config.toml
active:
  - sha: 4b00a3ebed78
    decision: retries capped at 3 because the upstream LB already retries
    rejected:
      - exponential backoff with jitter
    reversible: never
    oracle: contract
```

### Scope and cost

An `Edit` is reported for the lines it replaces: the hook passes `old_string` to
`ctx for -near -`, which finds it in the committed file, and the report lists the
decisions on those lines in full, plus any on other lines that is a one-way door,
restore-only, under an open incident or failing its last run, and counts the rest
as `elsewhere: N`. A
`Write`, a `replace_all`, or text that is not found exactly once at HEAD (new,
uncommitted or repeated text) is reported for the whole file. The baseline is
the union of everything this agent has been shown of the file
(`ctx render -union`), so an edit of other lines shows only decisions not yet
seen, and returning to lines already shown is silent. An older `ctx` without
`-near` gets the whole file, never silence.

Typically 30ms; a file whose lines were moved with a rewrite (`Moved-From:`)
costs a blame of each source and a read of every owner's trailers, about 2s
for a 900-line table. The 15s timeout
is generous protection against a wedged git, not an expected duration.

To limit it to particular repositories, add a guard to the script rather than
narrowing the matcher — the matcher cannot see paths.

### Metrics

Set `CTX_HOOK_LOG` to a file and the hook appends one JSON line per evaluation:

```json
{"ts":"2026-12-06T01:20:00Z","outcome":"full","ms":41,"repo":"core","active":2,"superseded":0,"orphaned":1,"never":0,"incidents":0,"removed":false,"shallow":false}
```

`outcome` is one of `full` (first report), `delta` (what changed), `unchanged` (silent, already
seen), `unrecorded` (nothing stated about the file), `compile-error` (the report carried an
error), `report-unparsed` (`ctx for` printed something that is not a report), `output-failed` (the
hook could not print the context it had), `render-failed` (neither `ctx render` nor the `ctx for`
fallback produced the report, or it came out empty; the baseline is left alone), `outside-repo`, `compile-failed`, `no-file`, `no-ctx`,
`no-jq`. The counts are of *stated* records only, and are computed only when the log is set. Nothing a repository says reaches the
log — no path inside it, no decision, no session id — only the repository's directory name,
reduced to `[A-Za-z0-9._-]`, so the log can be summarised or published without leaking content.
Unset, or set to a relative path (which would resolve against wherever the harness started the
hook), nothing is written; a log that cannot be written is skipped without a word on stderr.

```json
"command": "CTX_HOOK_LOG=$HOME/.local/state/ctx/hook.jsonl bash ~/.local/share/ctx/hooks/ctx-context.sh"
```

`CTX_HOOK_LOG` must be an absolute path.

### Verifying

```sh
echo '{"tool_name":"Edit","tool_input":{"file_path":"/abs/path/to/file"}}' \
  | bash ~/.local/share/ctx/hooks/ctx-context.sh
```

Prints JSON when there is context, nothing when there is not. If the hook does
not fire in a running session, open `/hooks` once to reload the config.

## The write-back half

Reading is only half the loop. An agent that consumes decisions but never
records them degrades the record over time. The skill instructs it to add
trailers when a change rests on a new decision, and `ctx init -hooks` installs
the `commit-msg` gate so a gated path cannot be committed without one — by a
human or by an agent.
