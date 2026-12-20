package ctxcmd

import (
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"ctx/internal/gitx"
	"ctx/internal/testutil"
)

// The rules a commit wrote as a Python string, one sentence a line.
const rulesPy = `RULES = (
    "A customs invoice is the pre-shipment print of our own invoice number. "
    "A commercial invoice names the bill of lading, the vessel or the voyage. "
    "A file name alone never makes a paper a proforma invoice, whatever it says. "
)
`

func from(path string) func(string) []string {
	return func(wrote string) []string { return []string{"Moved-From:" + path + "@" + wrote} }
}

func none(string) []string { return nil }

// The same sentences as JSON, quoted, re-indented and re-wrapped: blame -C sees none of it.
const rulesJSON = `{
  "rules": [
    "A customs invoice is the pre-shipment print of our own invoice number.",
    "A commercial invoice names the bill of lading, the vessel or the voyage.",
    "A file name alone never makes a paper a proforma invoice,",
    "whatever it says."
  ]
}
`

// writeMove commits the rules as Python with a decision, then moves them into JSON with a rewrite;
// movedFrom, given the writing commit, returns the moving commit's Moved-From trailers.
func writeMove(t *testing.T, r *testutil.Repo, movedFrom func(wrote string) []string) (wrote, moved string) {
	t.Helper()
	r.Write("rules.py", rulesPy)
	wrote = r.Commit("write the rules",
		"Decision:a file name never types a paper",
		"Rejected:typing a paper by the words of its file name",
		"Reversible:true")
	if err := os.Remove(filepath.Join(r.Dir, "rules.py")); err != nil {
		t.Fatal(err)
	}
	r.Write("rules.json", rulesJSON)
	moved = r.Commit("move the rules to data", append([]string{"Decision:the rules are data"}, movedFrom(wrote)...)...)
	return wrote, moved
}

func TestCompile_MovedFromReachesTheDecisionsOfRewrittenText(t *testing.T) {
	r := testutil.NewRepo(t)
	wrote, moved := writeMove(t, r, from("rules.py"))

	report := Compile(testutil.Ctx(), r.Repo, "rules.json", CompileOpts{})
	if report.Error != "" || len(report.Warnings) > 0 {
		t.Fatalf("error %q, warnings %v", report.Error, report.Warnings)
	}
	shas := make([]string, len(report.Active))
	for i, record := range report.Active {
		shas[i] = record.SHA
	}
	if want := []string{moved, wrote}; !reflect.DeepEqual(shas, want) {
		t.Fatalf("active = %v, want the move then the decision it carried %v", shas, want)
	}
	reached := report.Active[1]
	if reached.MovedFrom == nil || reached.MovedFrom.Path != "rules.py" || reached.MovedFrom.At != wrote || reached.MovedFrom.By != moved {
		t.Errorf("MovedFrom = %+v, want rules.py at %s by %s", reached.MovedFrom, wrote, moved)
	}
	if !reflect.DeepEqual(reached.Rejected, []string{"typing a paper by the words of its file name"}) {
		t.Errorf("the rejected list did not come along: %v", reached.Rejected)
	}
	if report.Active[0].MovedFrom != nil {
		t.Errorf("a commit owning the scope's own lines has no origin: %+v", report.Active[0].MovedFrom)
	}
}

func TestCompile_WithoutMovedFromTheRewrittenTextLosesItsDecisions(t *testing.T) {
	// The defect the trailer fixes, pinned so the test above cannot pass for another reason.
	r := testutil.NewRepo(t)
	_, moved := writeMove(t, r, none)
	report := Compile(testutil.Ctx(), r.Repo, "rules.json", CompileOpts{})
	if len(report.Active) != 1 || report.Active[0].SHA != moved {
		t.Fatalf("active = %+v, want only the moving commit", report.Active)
	}
}

func TestCompile_MovedFromOnlyReachesTheLinesTheMovedTextHolds(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("rules.py", rulesPy)
	r.Commit("write the rules", "Decision:the invoice rules")
	r.Write("other.py", "UNRELATED = 'a sentence about weights and the weighbridge ticket, nothing else'\n")
	r.Commit("write another rule", "Decision:the weight rules")
	r.Write("all.py", rulesPy+"UNRELATED = 'a sentence about weights and the weighbridge ticket, nothing else'\n")
	for _, gone := range []string{"rules.py", "other.py"} { // a verbatim move, which blame -C follows
		if err := os.Remove(filepath.Join(r.Dir, gone)); err != nil {
			t.Fatal(err)
		}
	}
	both := r.Commit("put both in one file", "Decision:one file of rules")
	r.Write("rules.json", rulesJSON) // only the invoice sentences move
	r.Commit("move the invoice rules", "Decision:the invoice rules are data", "Moved-From:all.py@"+both)

	report := Compile(testutil.Ctx(), r.Repo, "rules.json", CompileOpts{})
	var decisions []string
	for _, record := range report.Active {
		decisions = append(decisions, record.Decision.Decision)
	}
	// all.py's lines were moved verbatim from rules.py and other.py, so blame -C at `both` gives them
	// to their writers; only the invoice writer's lines hold the moved text, so the weight rules and
	// the verbatim move are not reached.
	if want := []string{"the invoice rules are data", "the invoice rules"}; !reflect.DeepEqual(decisions, want) {
		t.Fatalf("decisions = %v, want %v", decisions, want)
	}
}

func TestCompile_MovedFromIsFollowedThroughASecondMove(t *testing.T) {
	r := testutil.NewRepo(t)
	wrote, first := writeMove(t, r, from("rules.py"))
	r.Write("rules.yaml", "rules:\n  - A customs invoice is the pre-shipment print of our own invoice number.\n")
	if err := os.Remove(filepath.Join(r.Dir, "rules.json")); err != nil {
		t.Fatal(err)
	}
	second := r.Commit("rules as yaml", "Decision:the rules are yaml", "Moved-From:rules.json@"+first)

	report := Compile(testutil.Ctx(), r.Repo, "rules.yaml", CompileOpts{})
	var shas []string
	for _, record := range report.Active {
		shas = append(shas, record.SHA)
	}
	if want := []string{second, first, wrote}; !reflect.DeepEqual(shas, want) {
		t.Fatalf("active = %v, want both moves and the first decision %v", shas, want)
	}
	if got := report.Active[2].MovedFrom; got == nil || got.Path != "rules.py" || got.By != first {
		t.Errorf("the decision is reached through the first move, got %+v", got)
	}
}

func TestCompile_AMovedFromThatNamesNoFileIsAWarning(t *testing.T) {
	r := testutil.NewRepo(t)
	writeMove(t, r, from("rulez.py"))
	report := Compile(testutil.Ctx(), r.Repo, "rules.json", CompileOpts{})
	if len(report.Warnings) != 1 || !strings.Contains(report.Warnings[0], "names no file") {
		t.Fatalf("warnings = %v, want one naming the bad Moved-From", report.Warnings)
	}
}

func TestGate_RefusesAMovedFromThatNamesNoFileForGood(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("rules.py", rulesPy)
	head := r.Commit("write the rules", "Decision:seed")
	for value, want := range map[string]string{
		"rules.py@" + head:                    "",
		"rulez.py@" + head:                    "is not a file at",
		"rules.py@" + strings.Repeat("0", 40): "is not a commit",
		"rules.py@HEAD":                       "full SHA", // HEAD is the parent now and this commit once made
		"rules.py@" + head[:8]:                "full SHA", // a short SHA can turn ambiguous
		"rules.py":                            "is not <path>@<rev>",
	} {
		trailers := r.Repo.ParseTrailers(testutil.Ctx(), "subject\n\nDecision: x\nMoved-From: "+value+"\n")
		got := MovedFromViolations(testutil.Ctx(), r.Repo, trailers)
		if want == "" {
			if len(got) != 0 {
				t.Errorf("%s: want no violation, got %v", value, got)
			}
			continue
		}
		if len(got) != 1 || !strings.Contains(got[0], want) {
			t.Errorf("%s: violations %v, want one containing %q", value, got, want)
		}
	}
}

func TestMatchLines_FindsRewrappedTextAndShortTextThatOccursOnce(t *testing.T) {
	source := []string{
		`    "A file name alone never makes a paper a proforma invoice, "`,
		`    "whatever it says. "`,
		`    "One claim per seal. "`,
		`    "rules": "the rules",`,
		`    "rules": "more rules",`,
	}
	held, err := matchLines(source, []string{
		`"A file name alone never makes a paper a proforma invoice, whatever it says."`,
		`"One claim per seal."`, // short, and once in the source: found
		`"rules": [`,            // short and recurring: no evidence of a move
		`"per seal"`,            // too short to mean anything
	})
	if err != nil {
		t.Fatal(err)
	}
	if got := sortedLines(held); !reflect.DeepEqual(got, []int{1, 2, 3}) {
		t.Errorf("held lines = %v, want [1 2 3]", got)
	}
}

func TestParseMovedFrom(t *testing.T) {
	got, err := ParseMovedFrom(" src/a@b.py@abc123 ")
	if err != nil || got != (MovedFrom{Path: "src/a@b.py", Rev: "abc123"}) {
		t.Errorf("got %+v, %v", got, err)
	}
	for _, bad := range []string{"a.py", "@abc", "a.py@", ""} {
		if _, err := ParseMovedFrom(bad); err == nil {
			t.Errorf("%q: want an error", bad)
		}
	}
}

func TestCompile_NearNarrowsToTheEditedLinesAndCountsTheRest(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("a.tf", "one\ntwo\n")
	r.Commit("first", "Decision:the first two lines", "Rejected:one line")
	r.Write("a.tf", "one\ntwo\nthree\nfour\n")
	second := r.Commit("second", "Decision:the last two lines")
	r.Write("a.tf", "one\ntwo\nthree\nfour\nfive\n")
	r.Commit("a line without a decision")

	report := Compile(testutil.Ctx(), r.Repo, "a.tf", CompileOpts{Near: "three\nfour\n"})
	if report.Scope != "a.tf:3-4" {
		t.Fatalf("scope = %q, want a.tf:3-4", report.Scope)
	}
	if len(report.Active) != 1 || report.Active[0].SHA != second {
		t.Fatalf("active = %+v, want only the decision on lines 3-4", report.Active)
	}
	if report.Elsewhere != 1 {
		t.Errorf("elsewhere = %d, want 1 (the first decision; the undecided commit is not one)", report.Elsewhere)
	}

	for _, near := range []string{"o\n", "not in the file", "  \n"} { // twice, absent, blank
		whole := Compile(testutil.Ctx(), r.Repo, "a.tf", CompileOpts{Near: near})
		if whole.Scope != "a.tf" || whole.Elsewhere != 0 || len(whole.Active) != 3 {
			t.Errorf("near %q: scope %q, elsewhere %d, %d active; want the whole file", near, whole.Scope, whole.Elsewhere, len(whole.Active))
		}
	}
}

func TestCompile_NearCountsTheDecisionsMovesReachFromOtherLines(t *testing.T) {
	r := testutil.NewRepo(t)
	wrote, moved := writeMove(t, r, from("rules.py"))
	r.Write("rules.json", rulesJSON+"\n")
	r.Commit("a trailing line", "Decision:a blank line ends the file")

	report := Compile(testutil.Ctx(), r.Repo, "rules.json", CompileOpts{Near: "{\n  \"rules\": [\n"})
	if len(report.Active) != 1 || report.Active[0].SHA != moved {
		t.Fatalf("active = %+v, want only the move, which owns the opening lines", report.Active)
	}
	if report.Elsewhere != 2 {
		t.Errorf("elsewhere = %d, want 2: the trailing line's decision and %s, reached by the move", report.Elsewhere, wrote)
	}
}

func TestCompile_MovesAreFollowedFromASubdirectory(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("pkg/rules.py", rulesPy)
	wrote := r.Commit("write the rules", "Decision:the invoice rules")
	if err := os.Remove(filepath.Join(r.Dir, "pkg/rules.py")); err != nil {
		t.Fatal(err)
	}
	r.Write("pkg/data/rules.json", rulesJSON)
	r.Commit("move the rules", "Decision:the rules are data", "Moved-From:pkg/rules.py@"+wrote)

	sub := gitx.New(gitx.ExecRunner{Dir: filepath.Join(r.Dir, "pkg")})
	report := Compile(testutil.Ctx(), sub, "data/rules.json", CompileOpts{})
	if len(report.Warnings) > 0 || len(report.Active) != 2 || report.Active[1].SHA != wrote {
		t.Fatalf("warnings %v, active %+v; want the move and %s", report.Warnings, report.Active, wrote)
	}
}

func TestCompile_AMovedDecisionIsNeverAlsoOrphaned(t *testing.T) {
	r := testutil.NewRepo(t)
	var helpers strings.Builder
	for i := range 20 {
		fmt.Fprintf(&helpers, "def helper_%d(x): return x + %d\n", i, i)
	}
	r.Write("a.py", helpers.String())
	r.Commit("helpers", "Decision:helpers")
	r.Write("a.py", helpers.String()+`RULE = "A customs invoice is the pre-shipment print of our own invoice number."`+"\n")
	wrote := r.Commit("the rule", "Decision:the customs invoice rule", "Reversible:never", "Oracle:test")
	// A rename git detects (the helpers are unchanged), so `--follow` gives b.py the rule's commit,
	// while the rule's line is re-quoted, which blame -C does not follow.
	r.Git("mv", "a.py", "b.py")
	r.Write("b.py", helpers.String()+`RULE = 'A customs invoice is the pre-shipment print of our own invoice number.'`+"\n")
	r.Commit("re-quote", "Decision:single quotes", "Moved-From:a.py@"+wrote)

	report := Compile(testutil.Ctx(), r.Repo, "b.py", CompileOpts{})
	for _, o := range report.Orphaned {
		if o.SHA == wrote {
			t.Fatalf("%s is active through the move and reported orphaned too", wrote)
		}
	}
	reached := false
	for _, a := range report.Active {
		reached = reached || (a.SHA == wrote && a.MovedFrom != nil)
	}
	if !reached {
		t.Fatalf("active = %+v, want %s reached through the move", report.Active, wrote)
	}
}

func TestCompile_ANarrowedScopeCountsOnlyStatedDecisionsAndShowsCostlyOnes(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("a.tf", "one\n")
	r.Commit("prose only", "Note:We left the decision: open for later") // no Decision: trailer
	r.Write("a.tf", "one\ntwo\n")
	r.Commit("two", "Decision:line two")
	r.Write("a.tf", "one\ntwo\nthree\n")
	never := r.Commit("three", "Decision:a one-way door", "Reversible:never", "Oracle:test")
	r.Write("a.tf", "one\ntwo\nthree\nfour\n")
	incident := r.Commit("four", "Decision:broke once")
	r.Git("notes", "--ref=incidents", "add", "-m", "at: 2026-01-01T00:00:00Z | status: open | summary: it broke", incident)
	r.Write("a.tf", "one\ntwo\nthree\nfour\nfive\n")
	failing := r.Commit("five", "Decision:its last run failed")
	r.Git("notes", "--ref=runs", "add", "-m", "at: 2026-01-01T00:00:00Z | status: fail | incident: none", failing)
	r.Write("a.tf", "one\ntwo\nthree\nfour\nfive\nsix\n")
	edited := r.Commit("six", "Decision:line six")

	report := Compile(testutil.Ctx(), r.Repo, "a.tf", CompileOpts{Near: "six\n"})
	var shas []string
	for _, a := range report.Active {
		shas = append(shas, a.SHA)
	}
	if want := []string{edited, never, incident, failing}; !reflect.DeepEqual(shas, want) {
		t.Errorf("active = %v, want the edited line's then every one that must be seen %v", shas, want)
	}
	if report.Elsewhere != 1 {
		t.Errorf("elsewhere = %d, want 1: line two; the prose-only commit states no decision", report.Elsewhere)
	}
	if len(report.OpenIncidents) != 1 {
		t.Errorf("open incidents = %+v, want the one on line four", report.OpenIncidents)
	}
}

func TestMatchLines_AKeyLineIsNotProseThatHasItsLetters(t *testing.T) {
	source := []string{`    "A weight note keeps its own type (WEIGHT_CERTIFICATE), whatever it says. "`}
	held, err := matchLines(source, []string{`"type": "WEIGHT_CERTIFICATE",`})
	if err != nil {
		t.Fatal(err)
	}
	if len(held) != 0 {
		t.Errorf("held lines = %v, want none: the key line is not that sentence", sortedLines(held))
	}
}

func TestCompile_AShortRuleWrittenTwiceByOneCommitReachesIt(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("rules.py", "A = \"One claim per seal.\"\nB = \"the other side\"\nC = \"One claim per seal.\"\n")
	wrote := r.Commit("both sides", "Decision:state the boundary on both sides")
	if err := os.Remove(filepath.Join(r.Dir, "rules.py")); err != nil {
		t.Fatal(err)
	}
	r.Write("rules.json", "[\n  \"One claim per seal.\"\n]\n")
	r.Commit("as json", "Decision:data", "Moved-From:rules.py@"+wrote)
	report := Compile(testutil.Ctx(), r.Repo, "rules.json", CompileOpts{})
	if len(report.Active) != 2 || report.Active[1].SHA != wrote {
		t.Fatalf("active = %+v, want the move and %s, which wrote every copy", report.Active, wrote)
	}

	// Copies under two owners are evidence of neither.
	r.Write("rules.py", "A = \"One claim per seal.\"\n")
	r.Commit("one copy", "Decision:first copy")
	r.Write("rules.py", "A = \"One claim per seal.\"\nC = \"One claim per seal.\"\n")
	second := r.Commit("another copy", "Decision:second copy")
	if err := os.Remove(filepath.Join(r.Dir, "rules.py")); err != nil {
		t.Fatal(err)
	}
	r.Write("other.json", "[\n  \"One claim per seal.\"\n]\n")
	r.Commit("as json again", "Decision:data again", "Moved-From:rules.py@"+second)
	if again := Compile(testutil.Ctx(), r.Repo, "other.json", CompileOpts{}); len(again.Active) != 1 {
		t.Errorf("active = %+v, want only the move", again.Active)
	}
}

func TestMatchLines_ManyShortLinesStayFast(t *testing.T) {
	var source, moved []string
	for i := range 40000 {
		source = append(source, fmt.Sprintf("    \"rule number %d of the table.\"", i))
		moved = append(moved, fmt.Sprintf("  \"rule number %d of the table.\",", i))
	}
	start := time.Now()
	held, err := matchLines(source, moved)
	if err != nil {
		t.Fatal(err)
	}
	if len(held) != 40000 {
		t.Errorf("held %d lines, want 40000", len(held))
	}
	if elapsed := time.Since(start); elapsed > 5*time.Second {
		t.Errorf("40000 short lines took %s; the hook's timeout is 15s for everything", elapsed)
	}
}
