package ctxcmd

import (
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"ctx/internal/gitx"
	"ctx/internal/model"
	"ctx/internal/testutil"
)

// TestParseScope locks in the "path" vs "path:range" disambiguation, including
// the case that sent this into a bug report: a file literally named "foo:12"
// must never be misread as a line-range spec.
func TestParseScope(t *testing.T) {
	cases := []struct {
		name   string
		arg    string
		exists map[string]bool
		want   Scope
	}{
		{
			name: "plain path with no colon",
			arg:  "path",
			want: Scope{Path: "path"},
		},
		{
			name: "single line number",
			arg:  "path:5",
			want: Scope{Path: "path", Lo: 5, Hi: 5},
		},
		{
			name: "line range",
			arg:  "path:3-7",
			want: Scope{Path: "path", Lo: 3, Hi: 7},
		},
		{
			name: "reversed range clamps Hi down to Lo",
			arg:  "path:7-3",
			want: Scope{Path: "path", Lo: 7, Hi: 7},
		},
		{
			name: "non-numeric suffix is the whole path",
			arg:  "path:abc",
			want: Scope{Path: "path:abc"},
		},
		{
			name: "windows-ish drive path is the whole path",
			arg:  "C:/x",
			want: Scope{Path: "C:/x"},
		},
		{
			name:   "a file literally named foo:12 wins over range parsing",
			arg:    "foo:12",
			exists: map[string]bool{"foo:12": true},
			want:   Scope{Path: "foo:12"},
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			orig := FileExists
			FileExists = func(path string) bool { return tc.exists[path] }
			t.Cleanup(func() { FileExists = orig })

			if got := ParseScope(tc.arg); got != tc.want {
				t.Errorf("ParseScope(%q) = %+v, want %+v", tc.arg, got, tc.want)
			}
		})
	}
}

// TestCompile_TrailersJoinedThroughBlameWithFallback covers the compile happy
// path: a commit with the full trailer set, blamed through a real file, plus a
// commit with no Decision: trailer falling back to its subject line.
func TestCompile_TrailersJoinedThroughBlameWithFallback(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("infra/main.tf", "line one\n")
	shaA := r.Commit("add main.tf") // no Decision: trailer

	r.Write("infra/main.tf", "line one\nline two\n")
	shaB := r.Commit("tighten policy",
		"Decision:require review",
		"Rejected:auto-approve",
		"Rejected:skip review",
		"Reversible:true",
		"Oracle:test",
	)

	report := Compile(testutil.Ctx(), r.Repo, "infra/main.tf", CompileOpts{})
	if report.Error != "" {
		t.Fatalf("unexpected Report.Error: %s", report.Error)
	}
	if len(report.Active) != 2 {
		t.Fatalf("want 2 active records, got %d: %+v", len(report.Active), report.Active)
	}

	first, second := report.Active[0], report.Active[1]
	if first.SHA != shaA {
		t.Errorf("blame order: Active[0].SHA = %s, want %s (shaA)", first.SHA, shaA)
	}
	if first.Decision.Decision != "add main.tf" {
		t.Errorf("commit with no Decision: trailer should fall back to its subject, got %q", first.Decision.Decision)
	}

	if second.SHA != shaB {
		t.Errorf("blame order: Active[1].SHA = %s, want %s (shaB)", second.SHA, shaB)
	}
	if second.Decision.Decision != "require review" {
		t.Errorf("Decision = %q, want %q", second.Decision.Decision, "require review")
	}
	if want := []string{"auto-approve", "skip review"}; !reflect.DeepEqual([]string(second.Rejected), want) {
		t.Errorf("Rejected = %v, want %v", second.Rejected, want)
	}
	if second.Reversible != model.TierTrue {
		t.Errorf("Reversible = %q, want %q", second.Reversible, model.TierTrue)
	}
	if second.Oracle != model.OracleTest {
		t.Errorf("Oracle = %q, want %q", second.Oracle, model.OracleTest)
	}
}

// TestCompile_DedupsRepeatedSHA locks in that a commit touching every line in
// scope appears exactly once, not once per line.
func TestCompile_DedupsRepeatedSHA(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("f.txt", "a\nb\nc\n")
	sha := r.Commit("add f", "Decision:seed file")

	report := Compile(testutil.Ctx(), r.Repo, "f.txt", CompileOpts{})
	if len(report.Active) != 1 {
		t.Fatalf("want 1 record (one SHA touching all 3 lines), got %d: %+v", len(report.Active), report.Active)
	}
	if report.Active[0].SHA != sha {
		t.Errorf("SHA = %s, want %s", report.Active[0].SHA, sha)
	}
}

// TestCompile_LineRangeScopeOnlyIncludesTouchingCommits checks that a scope
// narrowed to a line range picks up only the commit(s) that touched those
// lines, not every commit that ever touched the file.
func TestCompile_LineRangeScopeOnlyIncludesTouchingCommits(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("f.txt", "a\n")
	r.Commit("add a", "Decision:seed")
	r.Write("f.txt", "a\nb\n")
	shaB := r.Commit("add b", "Decision:extend")
	r.Write("f.txt", "a\nb\nc\n")
	r.Commit("add c", "Decision:extend more")

	report := Compile(testutil.Ctx(), r.Repo, "f.txt:2-2", CompileOpts{})
	if len(report.Active) != 1 {
		t.Fatalf("want 1 record for line 2 only, got %d: %+v", len(report.Active), report.Active)
	}
	if report.Active[0].SHA != shaB {
		t.Errorf("SHA = %s, want %s (the commit that added line 2)", report.Active[0].SHA, shaB)
	}
}

// TestCompile_BlameIgnoreRevsFileHonoured commits a real mechanical reformat
// (reindenting a line, no content change worth attributing), lists it in
// .git-blame-ignore-revs, and asserts blame walks through it to the
// decision-bearing commit underneath.
func TestCompile_BlameIgnoreRevsFileHonoured(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("f.txt", "alpha\nbeta\ngamma\n")
	shaDecision := r.Commit("add f", "Decision:seed the file")

	r.Write("f.txt", "alpha\n   beta\ngamma\n")
	shaReformat := r.Commit("style: reindent")

	r.Write(BlameIgnoreFile, shaReformat+"\n")
	r.Commit("record blame-ignore revision")

	report := Compile(testutil.Ctx(), r.Repo, "f.txt", CompileOpts{})
	if report.Error != "" {
		t.Fatalf("unexpected Report.Error: %s", report.Error)
	}

	for _, rec := range report.Active {
		if rec.SHA == shaReformat {
			t.Fatalf("reformat commit %s should be ignored by blame, but resurfaced: %+v", shaReformat, report.Active)
		}
	}
	var found bool
	for _, rec := range report.Active {
		if rec.SHA == shaDecision {
			found = true
			if rec.Decision.Decision != "seed the file" {
				t.Errorf("Decision = %q, want %q", rec.Decision.Decision, "seed the file")
			}
		}
	}
	if !found {
		t.Fatalf("decision-bearing commit %s did not resurface in %+v", shaDecision, report.Active)
	}
}

// TestCompile_PathNotInHeadSetsError checks the graceful-failure path: a scope
// that blame cannot resolve sets Report.Error and returns empty sections
// rather than failing the whole command.
func TestCompile_PathNotInHeadSetsError(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("f.txt", "a\n")
	r.Commit("seed", "Decision:seed")

	report := Compile(testutil.Ctx(), r.Repo, "does-not-exist.txt", CompileOpts{})
	if report.Error == "" {
		t.Fatal("want Report.Error set for a path that is not in HEAD")
	}
	if len(report.Active) != 0 || len(report.Superseded) != 0 || len(report.OpenIncidents) != 0 {
		t.Errorf("want empty sections when Report.Error is set, got %+v", report)
	}
}

// TestCompile_ShallowCloneAddsWarning checks that a shallow clone gets flagged:
// blame may stop at the graft boundary and report the wrong SHA.
func TestCompile_ShallowCloneAddsWarning(t *testing.T) {
	src := testutil.NewRepo(t)
	src.Write("f.txt", "a\n")
	src.Commit("c1", "Decision:one")
	src.Write("f.txt", "a\nb\n")
	src.Commit("c2", "Decision:two")

	cloneDir := t.TempDir()
	if out, err := exec.Command("git", "clone", "-q", "--depth", "1", "file://"+src.Dir, cloneDir).CombinedOutput(); err != nil {
		t.Fatalf("git clone --depth 1: %v\n%s", err, out)
	}
	clone := gitx.New(gitx.ExecRunner{Dir: cloneDir})

	report := Compile(testutil.Ctx(), clone, "f.txt", CompileOpts{})
	var found bool
	for _, w := range report.Warnings {
		if strings.Contains(w, "shallow") {
			found = true
		}
	}
	if !found {
		t.Errorf("want a shallow-clone warning, got %v", report.Warnings)
	}
}

// TestCompile_SupersededByMultipleCommits locks in that two different
// superseding commits naming the same target both show up in
// Record.SupersededBy: an earlier version overwrote instead of appending.
func TestCompile_SupersededByMultipleCommits(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("f.txt", "a\n")
	target := r.Commit("original decision", "Decision:use approach A")

	r.Write("f.txt", "a\nb\n")
	r.Commit("unrelated change")

	if _, err := Supersede(testutil.Ctx(), r.Repo, target, "switched to approach B"); err != nil {
		t.Fatalf("Supersede 1: %v", err)
	}
	if _, err := Supersede(testutil.Ctx(), r.Repo, target, "switched again to approach C"); err != nil {
		t.Fatalf("Supersede 2: %v", err)
	}
	if _, err := Reindex(testutil.Ctx(), r.Repo); err != nil {
		t.Fatalf("Reindex: %v", err)
	}

	record := LoadRecord(testutil.Ctx(), r.Repo, target)
	if len(record.SupersededBy) != 2 {
		t.Fatalf("want 2 supersessions on the same target, got %d: %+v", len(record.SupersededBy), record.SupersededBy)
	}
}

// TestCompile_IncidentSummaryPreservesLiteralPipe locks in that an incident
// summary containing a literal "|" survives whole through the pipe-delimited
// note-line parser instead of being truncated at the first pipe.
func TestCompile_IncidentSummaryPreservesLiteralPipe(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("f.txt", "a\n")
	sha := r.Commit("add f", "Decision:seed")

	summary := "disk io | network both degraded"
	line := "at: 2026-01-01T00:00:00Z | status: open | summary: " + summary
	if err := r.AppendNote(testutil.Ctx(), gitx.NotesIncidents, sha, line); err != nil {
		t.Fatalf("AppendNote: %v", err)
	}

	report := Compile(testutil.Ctx(), r.Repo, "f.txt", CompileOpts{})
	if len(report.OpenIncidents) != 1 {
		t.Fatalf("want 1 open incident, got %d: %+v", len(report.OpenIncidents), report.OpenIncidents)
	}
	if got := report.OpenIncidents[0].Summary; got != summary {
		t.Errorf("Summary = %q, want %q (the pipe must survive)", got, summary)
	}
}

// TestCompile_OpenIncidentsExcludesClosedAndResolved checks the status filter:
// closed/resolved incidents (in either case) are excluded, and an incident
// with no status field at all is treated as open.
func TestCompile_OpenIncidentsExcludesClosedAndResolved(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("f.txt", "a\n")
	sha := r.Commit("add f", "Decision:seed")

	notes := []string{
		"at: t1 | status: closed | summary: fixed already",
		"at: t2 | status: Resolved | summary: also fixed",
		"at: t3 | status: CLOSED | summary: still fixed",
		"at: t4 | status: open | summary: still broken",
		"summary: no status field at all",
	}
	for _, n := range notes {
		if err := r.AppendNote(testutil.Ctx(), gitx.NotesIncidents, sha, n); err != nil {
			t.Fatalf("AppendNote(%q): %v", n, err)
		}
	}

	report := Compile(testutil.Ctx(), r.Repo, "f.txt", CompileOpts{})
	var summaries []string
	for _, inc := range report.OpenIncidents {
		summaries = append(summaries, inc.Summary)
	}
	want := []string{"still broken", "no status field at all"}
	if !reflect.DeepEqual(summaries, want) {
		t.Errorf("open incident summaries = %v, want %v", summaries, want)
	}
}

// TestCompile_MissingBlameIgnoreFileIsNotFatal reproduces a linked worktree: blame.ignoreRevsFile
// is set in the shared config while the file itself is absent from this checkout. git blame opens
// the configured file and dies, so the report came back empty with an error, and the pre-edit hook
// read that as "nothing recorded" and stayed silent.
func TestCompile_MissingBlameIgnoreFileIsNotFatal(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("f.txt", "alpha\n")
	sha := r.Commit("add f", "Decision:seed the file")
	r.Git("config", "blame.ignoreRevsFile", BlameIgnoreFile)

	report := Compile(testutil.Ctx(), r.Repo, "f.txt", CompileOpts{})
	if report.Error != "" {
		t.Fatalf("a missing ignore file must not fail the compile: %s", report.Error)
	}
	if len(report.Active) != 1 || report.Active[0].SHA != sha {
		t.Fatalf("want the decision %s active, got %+v", sha, report.Active)
	}
	// Blaming without a configured list changes the answer, so the report says it did.
	if len(report.Warnings) != 1 || !strings.Contains(report.Warnings[0], "blame.ignoreRevsFile "+BlameIgnoreFile) {
		t.Fatalf("want one warning naming the missing file, got %q", report.Warnings)
	}
}

// reformatted commits a decision, a pure reindent of it, and returns both SHAs.
func reformatted(r *testutil.Repo) (decision, reformat string) {
	r.Write("f.txt", "alpha\nbeta\ngamma\n")
	decision = r.Commit("add f", "Decision:seed the file")
	r.Write("f.txt", "alpha\n   beta\ngamma\n")
	return decision, r.Commit("style: reindent")
}

func owners(report model.Report) []string {
	var shas []string
	for _, rec := range report.Active {
		shas = append(shas, rec.SHA)
	}
	return shas
}

// TestCompile_CustomBlameIgnoreRevsFileHonoured: a blame.ignoreRevsFile under another name, set by
// the repository or globally, is git's to apply, exactly as plain `git blame` applies it. Resetting
// git's list unconditionally handed every reformatted line back to the reformat.
func TestCompile_CustomBlameIgnoreRevsFileHonoured(t *testing.T) {
	r := testutil.NewRepo(t)
	shaDecision, shaReformat := reformatted(r)
	r.Write(".config/ignore-revs", shaReformat+"\n")
	r.Commit("ignore list")
	r.Git("config", "blame.ignoreRevsFile", ".config/ignore-revs")

	report := Compile(testutil.Ctx(), r.Repo, "f.txt", CompileOpts{})
	if report.Error != "" || len(report.Warnings) != 0 {
		t.Fatalf("error %q, warnings %q; want neither", report.Error, report.Warnings)
	}
	if got := owners(report); !reflect.DeepEqual(got, []string{shaDecision}) {
		t.Fatalf("active = %v, want only the decision %s (reformat %s ignored)", got, shaDecision, shaReformat)
	}
}

// TestCompile_MovedSourceIsBlamedWithTheConfiguredIgnoreList: the source a Moved-From names is
// blamed with the same list as the scope, so a reformat of the source before the move hands its lines
// back to the decision that wrote them, not to the reformat.
func TestCompile_MovedSourceIsBlamedWithTheConfiguredIgnoreList(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("rules.py", rulesPy)
	wrote := r.Commit("write the rules", "Decision:a file name never types a paper")
	r.Write("rules.py", strings.ReplaceAll(rulesPy, "    \"", "        \""))
	reformat := r.Commit("style: reindent")
	r.Write(".config/ignore-revs", reformat+"\n")
	r.Commit("ignore list")
	r.Git("config", "blame.ignoreRevsFile", ".config/ignore-revs")
	if err := os.Remove(filepath.Join(r.Dir, "rules.py")); err != nil {
		t.Fatal(err)
	}
	r.Write("rules.json", rulesJSON)
	moved := r.Commit("move the rules to data", "Decision:the rules are data", "Moved-From:rules.py@"+reformat)

	report := Compile(testutil.Ctx(), r.Repo, "rules.json", CompileOpts{})
	if report.Error != "" || len(report.Warnings) != 0 {
		t.Fatalf("error %q, warnings %q; want neither", report.Error, report.Warnings)
	}
	if got := owners(report); !reflect.DeepEqual(got, []string{moved, wrote}) {
		t.Fatalf("active = %v, want the move %s then the decision %s (reformat %s ignored)", got, moved, wrote, reformat)
	}
}

// TestCompile_MissingCustomIgnoreFileKeepsTheDefault: when the configured file is missing, the
// fallback still looks through what .git-blame-ignore-revs lists, and warns about the rest.
func TestCompile_MissingCustomIgnoreFileKeepsTheDefault(t *testing.T) {
	r := testutil.NewRepo(t)
	shaDecision, shaReformat := reformatted(r)
	r.Write(BlameIgnoreFile, shaReformat+"\n")
	r.Commit("ignore list")
	r.Git("config", "blame.ignoreRevsFile", ".config/absent")

	report := Compile(testutil.Ctx(), r.Repo, "f.txt", CompileOpts{})
	if report.Error != "" {
		t.Fatalf("unexpected error: %s", report.Error)
	}
	if got := owners(report); !reflect.DeepEqual(got, []string{shaDecision}) {
		t.Fatalf("active = %v, want only the decision %s", got, shaDecision)
	}
	if len(report.Warnings) != 1 || !strings.Contains(report.Warnings[0], ".config/absent") {
		t.Fatalf("want one warning naming .config/absent, got %q", report.Warnings)
	}
}

// TestCompile_EmptyIgnoreRevsValueResetsNothing: an empty blame.ignoreRevsFile in config clears
// nothing in git (config values are kept sorted, so "" comes first), so a missing file listed
// before it still makes git die. ctx must still see the missing file, reset, and keep the custom
// list that does exist.
func TestCompile_EmptyIgnoreRevsValueResetsNothing(t *testing.T) {
	r := testutil.NewRepo(t)
	shaDecision, shaReformat := reformatted(r)
	r.Write(".config/ignore-revs", shaReformat+"\n")
	r.Commit("ignore list")
	r.Git("config", "--add", "blame.ignoreRevsFile", "nope")
	r.Git("config", "--add", "blame.ignoreRevsFile", "")
	r.Git("config", "--add", "blame.ignoreRevsFile", ".config/ignore-revs")

	report := Compile(testutil.Ctx(), r.Repo, "f.txt", CompileOpts{})
	if report.Error != "" {
		t.Fatalf("unexpected error: %s", report.Error)
	}
	if got := owners(report); !reflect.DeepEqual(got, []string{shaDecision}) {
		t.Fatalf("active = %v, want only the decision %s (reformat %s ignored)", got, shaDecision, shaReformat)
	}
	if len(report.Warnings) != 1 || !strings.Contains(report.Warnings[0], "blame.ignoreRevsFile nope ") {
		t.Fatalf("want one warning naming nope, got %q", report.Warnings)
	}
}

// TestCompile_AppendingClosedClosesTheIncident is the documented way to close one: append a
// `status: closed` line with the same summary. The earlier `open` line must stop counting, also when
// the notes come back sorted (cat_sort_uniq) and a reopened incident must show again.
func TestCompile_AppendingClosedClosesTheIncident(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("f.txt", "a\n")
	sha := r.Commit("add f", "Decision:seed")
	open := func() []string {
		var out []string
		for _, inc := range Compile(testutil.Ctx(), r.Repo, "f.txt", CompileOpts{}).OpenIncidents {
			out = append(out, inc.Summary)
		}
		return out
	}
	add := func(n string) {
		if err := r.AppendNote(testutil.Ctx(), gitx.NotesIncidents, sha, n); err != nil {
			t.Fatalf("AppendNote(%q): %v", n, err)
		}
	}

	add("at: 2026-01-01T00:00:00Z | status: open | summary: LB melted")
	add("at: 2026-01-01T00:00:00Z | status: open | summary: disk full")
	add("at: 2026-01-02T00:00:00Z | status: closed | summary: LB melted")
	if got, want := open(), []string{"disk full"}; !reflect.DeepEqual(got, want) {
		t.Fatalf("after closing: open = %v, want %v", got, want)
	}
	add("at: 2026-01-03T00:00:00Z | status: open | summary: LB melted")
	if got, want := open(), []string{"LB melted", "disk full"}; !reflect.DeepEqual(got, want) {
		t.Fatalf("after reopening: open = %v, want %v", got, want)
	}
}

// openIncidents compiles f.txt after appending each note line to sha's incidents.
func openIncidents(t *testing.T, r *testutil.Repo, sha string, lines ...string) ([]string, model.Report) {
	t.Helper()
	for _, n := range lines {
		if err := r.AppendNote(testutil.Ctx(), gitx.NotesIncidents, sha, n); err != nil {
			t.Fatalf("AppendNote(%q): %v", n, err)
		}
	}
	report := Compile(testutil.Ctx(), r.Repo, "f.txt", CompileOpts{})
	var out []string
	for _, inc := range report.OpenIncidents {
		out = append(out, inc.Summary)
	}
	return out, report
}

func seededFile(t *testing.T) (*testutil.Repo, string) {
	r := testutil.NewRepo(t)
	r.Write("f.txt", "a\n")
	return r, r.Commit("add f", "Decision:seed")
}

// TestCompile_IncidentOrderIsByInstant: `date -Iseconds` writes the runner's local offset, so a
// line stamped 10:00+07:00 (03:00Z) is older than one stamped 04:00Z, though it sorts after it.
func TestCompile_IncidentOrderIsByInstant(t *testing.T) {
	r, sha := seededFile(t)
	got, report := openIncidents(t, r, sha,
		"at: 2026-01-02T10:00:00+07:00 | status: open | summary: LB melted",
		"at: 2026-01-02T04:00:00Z | status: closed | summary: LB melted",
		"at: 2026-01-03T01:00:00+07:00 | status: closed | summary: disk full",
		"at: 2026-01-02T19:00:00Z | status: open | summary: disk full",
	)
	if want := []string{"disk full"}; !reflect.DeepEqual(got, want) {
		t.Fatalf("open = %v, want %v (LB melted closed an hour after it opened; disk full reopened after its close)", got, want)
	}
	if len(report.Warnings) != 0 {
		t.Fatalf("unexpected warnings %q", report.Warnings)
	}
}

// TestCompile_IncidentTieGoesToTheClose: two lines on the same instant cannot be ordered; sorted
// notes put "open" after "closed", which must not decide it.
func TestCompile_IncidentTieGoesToTheClose(t *testing.T) {
	r, sha := seededFile(t)
	got, _ := openIncidents(t, r, sha,
		"at: 2026-01-05T00:00:00Z | status: closed | summary: disk full",
		"at: 2026-01-05T07:00:00+07:00 | status: open | summary: disk full",
	)
	if len(got) != 0 {
		t.Fatalf("open = %v, want none: the close and the open share an instant", got)
	}
}

// TestCompile_UndatedIncidentLineWarnsAndDoesNotOverride: a line without `at` cannot be placed in
// time. It never overrides a dated line, still gives an incident that has only undated lines a
// state (so a hand-written incident is not dropped), and the report says such lines exist.
func TestCompile_UndatedIncidentLineWarnsAndDoesNotOverride(t *testing.T) {
	r, sha := seededFile(t)
	got, report := openIncidents(t, r, sha,
		"at: 2026-01-02T00:00:00Z | status: open | summary: LB melted",
		"status: closed | summary: LB melted",
		"status: open | summary: hand written",
	)
	if want := []string{"LB melted", "hand written"}; !reflect.DeepEqual(got, want) {
		t.Fatalf("open = %v, want %v", got, want)
	}
	if len(report.Warnings) != 1 || !strings.Contains(report.Warnings[0], "2 incident line(s)") ||
		!strings.Contains(report.Warnings[0], sha[:12]) {
		t.Fatalf("want one warning counting the 2 undated lines on %s, got %q", sha[:12], report.Warnings)
	}
}

// TestCompile_IncidentColonlessOffsetIsAnInstant: BusyBox `date -Iseconds` writes +0700, not +07:00,
// and RFC 3339 allows a lowercase t. Read as text either opening line sorts after its close; read
// as an instant each is an hour before it. Both line orders must give the same answer.
func TestCompile_IncidentColonlessOffsetIsAnInstant(t *testing.T) {
	open := "at: 2026-01-02T10:00:00+0700 | status: open | summary: LB melted"
	closed := "at: 2026-01-02T04:00:00Z | status: closed | summary: LB melted"
	lower := "at: 2026-01-02t10:00:00+07:00 | status: open | summary: disk full"
	lowerClosed := "at: 2026-01-02T04:00:00z | status: closed | summary: disk full"
	spaced := "at: 2026-01-02 10:00:00.5+07:00 | status: open | summary: queue stuck"
	spacedClosed := "at: 2026-01-02 04:00:00.25Z | status: closed | summary: queue stuck"
	for _, lines := range [][]string{
		{open, closed, lower, lowerClosed, spaced, spacedClosed},
		{closed, open, lowerClosed, lower, spacedClosed, spaced},
	} {
		r, sha := seededFile(t)
		got, report := openIncidents(t, r, sha, lines...)
		if len(got) != 0 {
			t.Fatalf("lines %q: open = %v, want none (03:00Z opened, 04:00Z closed)", lines, got)
		}
		if len(report.Warnings) != 0 {
			t.Fatalf("lines %q: unexpected warnings %q", lines, report.Warnings)
		}
	}
}

// TestCompile_UnparsableIncidentAtWarnsAndDoesNotOverride: an `at` that is not an RFC 3339 time
// cannot be placed in time either. It never overrides a line whose `at` parses, in either order,
// and the report says such lines exist.
func TestCompile_UnparsableIncidentAtWarnsAndDoesNotOverride(t *testing.T) {
	dated := "at: 2026-01-02T00:00:00Z | status: open | summary: LB melted"
	garbled := "at: yesterday | status: closed | summary: LB melted"
	for _, lines := range [][]string{{dated, garbled}, {garbled, dated}} {
		r, sha := seededFile(t)
		got, report := openIncidents(t, r, sha, lines...)
		if want := []string{"LB melted"}; !reflect.DeepEqual(got, want) {
			t.Fatalf("lines %q: open = %v, want %v", lines, got, want)
		}
		if len(report.Warnings) != 1 || !strings.Contains(report.Warnings[0], "1 incident line(s)") ||
			!strings.Contains(report.Warnings[0], "not an RFC 3339 time") {
			t.Fatalf("lines %q: want one warning about 1 unparsable at, got %q", lines, report.Warnings)
		}
	}
}
