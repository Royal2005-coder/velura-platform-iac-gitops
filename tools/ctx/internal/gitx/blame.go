package gitx

import (
	"context"
	"regexp"
	"strconv"
	"strings"
)

// Every --line-porcelain entry opens with "<40-hex> <orig> <final> [count]".
var blameHeader = regexp.MustCompile(`^([0-9a-f]{40}) \d+ (\d+)`)

// zeroSHA marks a line that is not committed yet.
const zeroSHA = "0000000000000000000000000000000000000000"

// BlameLine attributes one surviving line to the commit that last touched it.
type BlameLine struct {
	SHA  string
	Line int // line number in HEAD, 1-indexed
}

// BlameOpts selects what to attribute.
type BlameOpts struct {
	Path string
	Rev  string // the revision to blame at; HEAD when empty
	// ResetIgnoreRevs drops the blame.ignoreRevsFile list git builds from its config
	// (--no-ignore-revs-file). Without it git applies its configured list itself, as plain
	// `git blame` would, and IgnoreRevsFiles are added to it.
	ResetIgnoreRevs bool
	IgnoreRevsFiles []string // absolute paths, so they resolve from any directory
}

// Blame attributes every surviving line of a file.
//
// The whole file is always blamed, never a -L range: a range is filtered by
// the caller from this result. One git process serves both the ranged view and
// the file-level ownership set that orphan detection needs, and the porcelain
// header already carries the final line number to filter on.
func (r *Repo) Blame(ctx context.Context, o BlameOpts) ([]BlameLine, error) {
	// -C credits a line moved or copied from another file that the same commit changed to the
	// commit that wrote it, not to the commit that moved it. Without it, extracting code into a
	// new file (the ordinary refactor) hands every moved line to the refactor, and the decisions
	// that governed it stop reaching the file where it now lives. git ignores copies shorter than
	// 40 alphanumeric characters, so boilerplate lines are not mistaken for moves.
	//
	// git opens every configured blame.ignoreRevsFile itself and dies on one that is missing, the
	// normal state of a linked worktree, where config is shared and the file is not. Only then does
	// the caller ask for ResetIgnoreRevs and re-add the files that do exist.
	args := []string{"blame", "--line-porcelain", "-C"}
	if o.ResetIgnoreRevs {
		args = append(args, "--no-ignore-revs-file")
	}
	for _, f := range o.IgnoreRevsFiles {
		args = append(args, "--ignore-revs-file", f)
	}
	rev := o.Rev
	if rev == "" {
		rev = "HEAD"
	}
	args = append(args, rev, "--", o.Path)

	out, err := r.Text(ctx, args...)
	if err != nil {
		return nil, err
	}
	var lines []BlameLine
	for _, line := range strings.Split(out, "\n") {
		m := blameHeader.FindStringSubmatch(line)
		if m == nil || m[1] == zeroSHA {
			continue
		}
		n, _ := strconv.Atoi(m[2])
		lines = append(lines, BlameLine{SHA: m[1], Line: n})
	}
	return lines, nil
}

// SHAsIn returns the distinct commits owning lines within [lo,hi], in
// first-appearance order. A zero lo means every line.
func SHAsIn(lines []BlameLine, lo, hi int) []string {
	return SHAsWhere(lines, InRange(lo, hi))
}

// InRange is the line filter of [lo,hi]; a zero lo means every line.
func InRange(lo, hi int) func(int) bool {
	return func(n int) bool { return lo == 0 || (n >= lo && n <= hi) }
}

// SHAsWhere returns the distinct commits owning the lines a filter keeps, in first-appearance order.
func SHAsWhere(lines []BlameLine, keep func(int) bool) []string {
	var shas []string
	seen := map[string]bool{}
	for _, l := range lines {
		if !keep(l.Line) {
			continue
		}
		if seen[l.SHA] {
			continue
		}
		seen[l.SHA] = true
		shas = append(shas, l.SHA)
	}
	return shas
}
