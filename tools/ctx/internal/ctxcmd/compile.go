package ctxcmd

import (
	"context"
	"fmt"
	"path/filepath"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"time"

	"ctx/internal/gitx"
	"ctx/internal/model"
)

// maxBlameWorkers bounds the git processes in flight while resolving a scope.
// Each record costs up to five git invocations, so a wide range over a long
// history is process-bound, not CPU-bound.
var maxBlameWorkers = min(8, runtime.NumCPU())

// maxOrphansShown caps the orphaned section. The cost threshold alone does not
// bound it: a file rewritten many times, each rewrite declaring Reversible:
// never, yields one qualifying orphan per generation. Benchmarked at 120
// generations that is a 485-line report — fast to produce and useless to read.
// The newest are kept, since PathDecisions returns newest first; the rest are
// counted in orphaned_hidden, and -all lifts the cap.
const maxOrphansShown = 10

// maxDirFiles bounds a directory scope. Each file costs a blame, so a scope over a whole
// monorepo is cut off and says so rather than running for minutes. Narrow the scope to see the rest.
const maxDirFiles = 400

var lineRange = regexp.MustCompile(`^(\d+)(?:-(\d+))?$`)

// Scope is a file, optionally narrowed to a line range.
type Scope struct {
	Path   string
	Lo, Hi int
}

func (s Scope) String() string {
	if s.Lo > 0 {
		return fmt.Sprintf("%s:%d-%d", s.Path, s.Lo, s.Hi)
	}
	return s.Path
}

// ParseScope splits "path:start-end". A path that exists on disk wins over a
// range spec, because "foo:12" is a legal filename.
func ParseScope(arg string) Scope {
	if FileExists(arg) {
		return Scope{Path: arg}
	}
	i := strings.LastIndex(arg, ":")
	if i <= 0 {
		return Scope{Path: arg}
	}
	m := lineRange.FindStringSubmatch(arg[i+1:])
	if m == nil {
		return Scope{Path: arg}
	}
	lo, _ := strconv.Atoi(m[1])
	hi := lo
	if m[2] != "" {
		if parsed, _ := strconv.Atoi(m[2]); parsed > lo {
			hi = parsed
		}
	}
	return Scope{Path: arg[:i], Lo: lo, Hi: hi}
}

// CompileOpts tunes what a scope report includes.
type CompileOpts struct {
	AllOrphaned bool // include orphaned decisions that declared no cost to undo
	// Near narrows a file scope to the lines this text occupies in the file at HEAD, when it occurs
	// there exactly once: the text an edit replaces. Otherwise the scope stays the whole file.
	Near string
}

// Compile is `ctx for`: blame the scope, then join every commit it names
// against its trailers and its derived notes.
//
// It answers three questions, not one. What governs these lines now (active),
// what was deliberately retired (superseded), and what was decided about this
// path but no longer owns any surviving line (orphaned) — the last being the
// case blame alone cannot see.
func Compile(ctx context.Context, repo *gitx.Repo, arg string, opts CompileOpts) model.Report {
	scope := ParseScope(arg)
	scope.Path = normalizeDir(scope.Path)
	report := model.Report{Scope: scope.String()}

	if repo.IsShallow(ctx) {
		report.Warnings = append(report.Warnings,
			"shallow clone; blame stops at the graft boundary, so these SHAs may be wrong")
	}

	blame, warning := blameIgnoreRevs(ctx, repo)
	if warning != "" {
		report.Warnings = append(report.Warnings, warning)
	}

	// A directory is a scope of its own. It must be recognised before blame, because blame
	// refuses one and the failure would otherwise fall through to the tombstone lookup, which
	// matches any file ever deleted beneath it and calls a live directory removed.
	if repo.IsDir(ctx, scope.Path) {
		return compileDir(ctx, repo, report, scope, blame, opts)
	}

	blame.Path = scope.Path
	lines, err := repo.Blame(ctx, blame)
	if err != nil {
		// The path is not in HEAD. Either it was removed — in which case its
		// decisions are still the answer, and why it went is the headline — or
		// it never existed, which stays an error.
		return removedReport(ctx, repo, report, scope, err)
	}

	// Reading the file at a revision needs its name from the top of the repository.
	name := repo.TrackedName(ctx, scope.Path)
	if name == "" {
		name = scope.Path
	}
	if opts.Near != "" && scope.Lo == 0 {
		if lo, hi, ok := locate(ctx, repo, name, opts.Near); ok {
			scope.Lo, scope.Hi = lo, hi
			report.Scope = scope.String()
		}
	}

	// The moves of the whole file are followed once: every commit they reach owns text of the file,
	// so none is orphaned, and a narrowed scope draws its own from the same caches.
	whole := newFollower(repo)
	whole.follow(ctx, name, "HEAD", lines, gitx.InRange(0, 0), 0)
	report.Warnings = append(report.Warnings, whole.warnings...)
	moved := whole
	if scope.Lo > 0 {
		moved = whole.child()
		moved.follow(ctx, name, "HEAD", lines, gitx.InRange(scope.Lo, scope.Hi), 0)
	}
	origins := map[string]*model.Origin{}
	inScope := addReached(gitx.SHAsIn(lines, scope.Lo, scope.Hi), moved.found, origins)

	owners := map[string]bool{}
	for _, l := range lines {
		owners[l.SHA] = true
	}
	for _, found := range whole.found {
		owners[found.sha] = true
	}

	// Orphans are file-level: a commit that owns surviving lines anywhere in
	// the file is not orphaned, even when the queried range excludes them.
	var orphanSHAs []string
	for _, sha := range repo.PathDecisions(ctx, scope.Path) {
		if !owners[sha] {
			orphanSHAs = append(orphanSHAs, sha)
		}
	}
	loaded := map[string]model.Record{}
	if scope.Lo > 0 {
		inScope, report.Elsewhere = otherLines(ctx, repo, whole, lines, inScope, origins, loaded)
	}

	fill(ctx, repo, &report, inScope, orphanSHAs, origins, loaded, opts)
	return report
}

// compileDir answers for a directory: the decisions that own a surviving line in any file beneath
// it are active, and the ones that touched it but own none are orphaned. Ownership is judged across
// the whole directory, so a decision that survives in one file is not orphaned by another's rewrite.
func compileDir(ctx context.Context, repo *gitx.Repo, report model.Report, scope Scope, blame gitx.BlameOpts, opts CompileOpts) model.Report {
	if scope.Lo > 0 {
		report.Error = fmt.Sprintf("a line range applies to a file; %q is a directory", scope.Path)
		return report
	}
	files := repo.Files(ctx, scope.Path)
	if len(files) > maxDirFiles {
		report.Warnings = append(report.Warnings, fmt.Sprintf(
			"%d files beneath %s; only the first %d were blamed, so decisions on the rest are missing: narrow the scope",
			len(files), scope.Path, maxDirFiles))
		files = files[:maxDirFiles]
	}

	blamed := blameAll(ctx, repo, files, blame)
	origins := map[string]*model.Origin{}
	var inScope []string
	owners := map[string]bool{}
	seen := map[string]bool{}
	failed := 0
	for _, lines := range blamed {
		if lines == nil {
			failed++
			continue
		}
		for _, l := range lines {
			owners[l.SHA] = true
			if !seen[l.SHA] {
				seen[l.SHA] = true
				inScope = append(inScope, l.SHA)
			}
		}
	}
	if failed > 0 {
		report.Warnings = append(report.Warnings,
			fmt.Sprintf("%d file(s) could not be blamed (a submodule, or a file git refused)", failed))
	}

	// Moves first: a commit they reach owns text beneath the directory, so it is not orphaned.
	for i, lines := range blamed {
		if lines != nil {
			f := newFollower(repo)
			f.follow(ctx, files[i], "HEAD", lines, gitx.InRange(0, 0), 0)
			report.Warnings = append(report.Warnings, f.warnings...)
			inScope = addReached(inScope, f.found, origins)
			for _, found := range f.found {
				owners[found.sha] = true
			}
		}
	}
	var orphanSHAs []string
	for _, sha := range repo.TreeDecisions(ctx, scope.Path) {
		if !owners[sha] {
			orphanSHAs = append(orphanSHAs, sha)
		}
	}
	fill(ctx, repo, &report, inScope, orphanSHAs, origins, nil, opts)
	return report
}

// blameAll blames every file concurrently, bounded like record loading. A file that cannot be
// blamed is nil in the result, in the position of the file, so the order stays stable.
func blameAll(ctx context.Context, repo *gitx.Repo, files []string, blame gitx.BlameOpts) [][]gitx.BlameLine {
	out := make([][]gitx.BlameLine, len(files))
	sem := make(chan struct{}, maxBlameWorkers)
	var wg sync.WaitGroup
	for i, file := range files {
		wg.Add(1)
		go func(i int, file string) {
			defer wg.Done()
			sem <- struct{}{}
			defer func() { <-sem }()
			opts := blame
			opts.Path = file
			lines, err := repo.Blame(ctx, opts)
			if err == nil && lines == nil {
				lines = []gitx.BlameLine{} // an empty file blamed fine: not a failure
			}
			out[i] = lines
		}(i, file)
	}
	wg.Wait()
	return out
}

// fill joins the commits a scope names against their trailers and notes, and files each under
// active, superseded or orphaned.
func fill(ctx context.Context, repo *gitx.Repo, report *model.Report, inScope, orphanSHAs []string, origins map[string]*model.Origin, loaded map[string]model.Record, opts CompileOpts) {
	var missing []string
	for _, sha := range inScope {
		if _, ok := loaded[sha]; !ok {
			missing = append(missing, sha)
		}
	}
	fresh := map[string]model.Record{}
	for _, record := range loadRecords(ctx, repo, missing) {
		fresh[record.SHA] = record
	}
	for _, sha := range inScope {
		record, ok := loaded[sha]
		if !ok {
			record = fresh[sha]
		}
		record.MovedFrom = origins[record.SHA]
		if record.Superseded() {
			report.Superseded = append(report.Superseded, record)
		} else {
			report.Active = append(report.Active, record)
		}
		addIncidents(report, record)
	}
	collectOrphans(ctx, repo, report, orphanSHAs, opts)
}

// blameIgnoreRevs decides once per scope which revisions blame looks through. It follows git: the
// blame.ignoreRevsFile list from git's own config (repository, global or a custom name) applies as
// it would to plain `git blame`, and .git-blame-ignore-revs is added when this checkout has it and
// config does not already name it, because config is never cloned and the file is.
//
// Only when a configured file is missing, the normal state of a linked worktree, where config is
// shared and the file is not, would git die opening it. Then the configured list is reset, the
// files that do exist are re-added, and the warning names the file blame went without. It says
// only what is true wherever it fires: the file may never have existed here (a global relative
// name in a repository without one), so it claims no lost revision, only the skip.
func blameIgnoreRevs(ctx context.Context, repo *gitx.Repo) (gitx.BlameOpts, string) {
	top := repo.TopLevel(ctx)
	abs := func(p string) string {
		if filepath.IsAbs(p) {
			return filepath.Clean(p)
		}
		return filepath.Join(top, p)
	}
	var opts gitx.BlameOpts
	var present, missing []string
	listed := map[string]bool{}
	for _, f := range repo.BlameIgnoreRevsFiles(ctx) {
		path := abs(f)
		listed[path] = true
		if FileExists(path) {
			present = append(present, path)
		} else {
			missing = append(missing, f)
		}
	}
	if len(missing) > 0 {
		opts.ResetIgnoreRevs = true
		opts.IgnoreRevsFiles = present
	}
	if def := abs(BlameIgnoreFile); !listed[def] && FileExists(def) {
		opts.IgnoreRevsFiles = append(opts.IgnoreRevsFiles, def)
	}
	if len(missing) == 0 {
		return opts, ""
	}
	return opts, fmt.Sprintf("blame.ignoreRevsFile %s is configured but not in this checkout; "+
		"blamed without it, where plain git blame would fail",
		strings.Join(missing, ", "))
}

// addReached adds the commits moves reached to a scope's commits: one already in the scope keeps its
// place and no origin; a reached one comes after, in the order it was reached, with the move it came
// by.
func addReached(inScope []string, found []inherited, origins map[string]*model.Origin) []string {
	present := map[string]bool{}
	for _, sha := range inScope {
		present[sha] = true
	}
	for _, f := range found {
		if present[f.sha] {
			continue
		}
		present[f.sha] = true
		origin := f.origin
		origins[f.sha] = &origin
		inScope = append(inScope, f.sha)
	}
	return inScope
}

// locate finds the lines a text occupies in a file at HEAD, when it occurs there exactly once. HEAD,
// not the working tree, because blame's line numbers are HEAD's: text the edit replaces that is not
// committed yet is not found, and the scope stays the whole file.
func locate(ctx context.Context, repo *gitx.Repo, path, text string) (lo, hi int, ok bool) {
	text = strings.TrimSuffix(text, "\n")
	if strings.TrimSpace(text) == "" {
		return 0, 0, false
	}
	body, err := repo.Show(ctx, "HEAD", path)
	if err != nil || strings.Count(body, text) != 1 {
		return 0, 0, false
	}
	lo = 1 + strings.Count(body[:strings.Index(body, text)], "\n")
	return lo, lo + strings.Count(text, "\n"), true
}

// otherLines judges the decisions a narrowed scope leaves out: those owning the file's other lines
// and those its moves reach from them. One that must not go unseen — a one-way door or a
// restore-only change, an open incident, a last run that failed — joins the scope; the other stated
// ones are counted. Unstated commits are neither.
func otherLines(ctx context.Context, repo *gitx.Repo, whole *follower, lines []gitx.BlameLine, inScope []string, origins map[string]*model.Origin, loaded map[string]model.Record) ([]string, int) {
	shown := map[string]bool{}
	for _, sha := range inScope {
		shown[sha] = true
	}
	var others []string
	reachedBy := map[string]model.Origin{}
	add := func(sha string) {
		if !shown[sha] && whole.stated(ctx, sha) {
			shown[sha] = true
			others = append(others, sha)
		}
	}
	for _, l := range lines {
		add(l.SHA)
	}
	for _, f := range whole.found {
		if _, ok := reachedBy[f.sha]; !ok {
			reachedBy[f.sha] = f.origin
		}
		add(f.sha)
	}
	count := 0
	for _, record := range loadRecords(ctx, repo, others) {
		loaded[record.SHA] = record
		if !mustShow(record) {
			count++
			continue
		}
		if origin, ok := reachedBy[record.SHA]; ok && !owns(lines, record.SHA) {
			origins[record.SHA] = &origin
		}
		inScope = append(inScope, record.SHA)
	}
	return inScope, count
}

// mustShow is a decision a report on some lines of a file shows whatever lines it owns.
func mustShow(record model.Record) bool {
	if record.Costly() {
		return true
	}
	last := len(record.Runs) - 1
	return last >= 0 && strings.EqualFold(record.Runs[last].Status, "fail")
}

func owns(lines []gitx.BlameLine, sha string) bool {
	for _, l := range lines {
		if l.SHA == sha {
			return true
		}
	}
	return false
}

// normalizeDir turns the spellings of a directory into the one git wants: no trailing slash, and
// "" for the repository root.
func normalizeDir(path string) string {
	path = strings.TrimSuffix(strings.TrimPrefix(path, "./"), "/")
	if path == "." {
		return ""
	}
	return path
}

// removedReport turns a failed blame into the tombstone report when the path
// was removed, and leaves it an error when the path never existed.
func removedReport(ctx context.Context, repo *gitx.Repo, report model.Report, scope Scope, blameErr error) model.Report {
	tomb := repo.FindTombstone(ctx, scope.Path)
	if tomb == nil {
		report.Error = blameErr.Error()
		return report
	}
	tombstone := LoadRecord(ctx, repo, tomb.SHA)
	report.Removed = &model.Removal{
		By:         tomb.SHA,
		At:         tomb.At,
		Decision:   tombstone.Decision.Decision,
		Reversible: tombstone.Reversible,
		Oracle:     tombstone.Oracle,
		RenamedTo:  tomb.RenamedTo,
	}
	// Nothing survives, so every decision ever made about the path is orphaned
	// — except the tombstone itself, which the removed: headline already states.
	var orphans []string
	for _, sha := range repo.PathDecisions(ctx, scope.Path) {
		if sha != tomb.SHA {
			orphans = append(orphans, sha)
		}
	}
	collectOrphans(ctx, repo, &report, orphans, CompileOpts{AllOrphaned: true})
	return report
}

// collectOrphans loads candidate orphans and files them. A commit that was
// explicitly superseded belongs under that heading instead: a reviewed
// retirement outranks an implicit one.
func collectOrphans(ctx context.Context, repo *gitx.Repo, report *model.Report, shas []string, opts CompileOpts) {
	for _, record := range loadRecords(ctx, repo, shas) {
		// --grep matches prose too, so confirm the trailer actually parsed.
		if !record.Stated {
			continue
		}
		if record.Superseded() {
			report.Superseded = append(report.Superseded, record)
			addIncidents(report, record)
			continue
		}
		if !opts.AllOrphaned && (!record.Costly() || len(report.Orphaned) >= maxOrphansShown) {
			report.OrphanedHidden++
			continue
		}
		report.Orphaned = append(report.Orphaned, record)
		addIncidents(report, record)
	}
}

// addIncidents lists a shown record's open incidents, and lifts the warnings about its notes.
func addIncidents(report *model.Report, record model.Record) {
	report.Warnings = append(report.Warnings, record.Warnings...)
	for _, incident := range record.Incidents {
		report.OpenIncidents = append(report.OpenIncidents,
			model.OpenIncident{SHA: record.SHA, Summary: incident.Summary})
	}
}

// loadRecords resolves every SHA concurrently but returns them in blame order.
func loadRecords(ctx context.Context, repo *gitx.Repo, shas []string) []model.Record {
	records := make([]model.Record, len(shas))
	sem := make(chan struct{}, maxBlameWorkers)
	var wg sync.WaitGroup
	for i, sha := range shas {
		wg.Add(1)
		go func(i int, sha string) {
			defer wg.Done()
			sem <- struct{}{}
			defer func() { <-sem }()
			records[i] = LoadRecord(ctx, repo, sha)
		}(i, sha)
	}
	wg.Wait()
	return records
}

// LoadRecord joins one commit's trailers (source of truth) with the notes
// derived from them (secondary index).
func LoadRecord(ctx context.Context, repo *gitx.Repo, sha string) model.Record {
	trailers := repo.TrailersOf(ctx, sha)

	decision := trailers.First("decision")
	stated := strings.TrimSpace(decision) != ""
	if !stated {
		// No Decision: trailer. The subject is a weak substitute, but an agent
		// reading "style: fmt sweep" learns more than it does from an empty field.
		decision = repo.Subject(ctx, sha)
	}
	record := model.Record{Decision: model.Decision{
		SHA:        sha,
		Stated:     stated,
		Decision:   decision,
		Rejected:   trailers["rejected"],
		Reversible: model.Tier(trailers.First("reversible")),
		Oracle:     model.Oracle(trailers.First("oracle")),
	}}

	for _, line := range repo.NoteLines(ctx, gitx.NotesDecisions, sha) {
		f := gitx.Fields(line)
		if f["superseded-by"] == "" {
			continue
		}
		record.SupersededBy = append(record.SupersededBy, model.Supersession{
			By:     f["superseded-by"],
			At:     f["at"],
			Reason: orDefault(f["reason"], "unspecified"),
		})
	}
	for _, line := range repo.NoteLines(ctx, gitx.NotesRuns, sha) {
		f := gitx.Fields(line)
		if f["at"] == "" {
			record.Runs = append(record.Runs, model.Run{Raw: line})
			continue
		}
		record.Runs = append(record.Runs, model.Run{
			At: f["at"], Status: orDefault(f["status"], "unknown"), Incident: f["incident"],
		})
	}
	// An incident is its summary; its state is its newest line. Closing one is appending a
	// `status: closed` line with the same summary (the documented contract), so an earlier `open`
	// line for it must not keep it open. Newest is the latest `at` as an instant, not as text: CI
	// writes `date -Iseconds`, whose offset is each runner's local zone. Notes merged with
	// cat_sort_uniq come back sorted, not in append order, so line order only breaks a tie.
	latest := map[string]incidentLine{}
	var order []string
	undated, unparsed := 0, 0
	for _, line := range repo.NoteLines(ctx, gitx.NotesIncidents, sha) {
		f := gitx.Fields(line)
		c := incidentLine{Incident: model.Incident{
			At: strings.TrimSpace(f["at"]), Status: f["status"], Summary: orDefault(f["summary"], line),
		}}
		switch {
		case c.At == "":
			undated++
		default:
			if c.when, c.dated = parseIncidentAt(c.At); !c.dated {
				unparsed++
			}
		}
		prev, seen := latest[c.Summary]
		if !seen {
			order = append(order, c.Summary)
		}
		if !seen || c.supersedes(prev) {
			latest[c.Summary] = c
		}
	}
	if undated > 0 {
		record.Warnings = append(record.Warnings, fmt.Sprintf(
			"%d incident line(s) on %s carry no `at`; such a line decides an incident's state only "+
				"when no line for it has a valid one", undated, shortSHA(sha)))
	}
	if unparsed > 0 {
		record.Warnings = append(record.Warnings, fmt.Sprintf(
			"%d incident line(s) on %s carry an `at` that is not an RFC 3339 time; such a line decides "+
				"an incident's state only when no line for it has a valid one", unparsed, shortSHA(sha)))
	}
	for _, summary := range order {
		if c := latest[summary]; c.Open() {
			record.Incidents = append(record.Incidents, c.Incident)
		}
	}
	return record
}

// incidentLine is one line of an incident note, with its `at` read as an instant when it can be.
type incidentLine struct {
	model.Incident
	when  time.Time
	dated bool // At parsed; a line without one, or with one that does not parse, cannot be placed in time
}

// incidentAtLayouts are the spellings of an RFC 3339 time `at` accepts: RFC 3339 itself (fractional
// seconds included), the same with a space for the T (RFC 3339 §5.6 allows it), and each with a
// colon-less offset, which is what BusyBox `date -Iseconds` writes (+0700).
var incidentAtLayouts = []string{
	time.RFC3339,
	"2006-01-02T15:04:05Z0700",
	"2006-01-02 15:04:05Z07:00",
	"2006-01-02 15:04:05Z0700",
}

// parseIncidentAt reads `at` as an instant. RFC 3339 allows a lowercase t and z; Go does not, so
// the value is upper-cased first (digits, signs and colons are unaffected).
func parseIncidentAt(at string) (time.Time, bool) {
	at = strings.ToUpper(at)
	for _, layout := range incidentAtLayouts {
		if t, err := time.Parse(layout, at); err == nil {
			return t, true
		}
	}
	return time.Time{}, false
}

// supersedes reports whether line c is newer than p, the newest line so far for the same incident.
// A line whose `at` parses outranks one whose `at` is missing or does not parse, so such a line
// never overrides a dated one, while an incident written only with such lines still has a state:
// the later line, as before. Between dated lines the instants decide. On the same instant a closing
// line wins: the two cannot be ordered, and sorted notes would otherwise let "open" < "closed"
// decide by the spelling of the status rather than by anything that happened.
func (c incidentLine) supersedes(p incidentLine) bool {
	switch {
	case !c.dated && !p.dated:
		return true
	case !c.dated:
		return false
	case !p.dated:
		return true
	}
	if cmp := c.when.Compare(p.when); cmp != 0 {
		return cmp > 0
	}
	return !c.Open() || p.Open()
}

func orDefault(s, fallback string) string {
	if strings.TrimSpace(s) == "" {
		return fallback
	}
	return s
}
