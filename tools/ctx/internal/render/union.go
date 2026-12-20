package render

import "ctx/internal/model"

// ScopePath is a scope without its line range: the file or directory a report is about.
func ScopePath(scope string) string {
	if i := lastRange(scope); i >= 0 {
		return scope[:i]
	}
	return scope
}

// lastRange is the index of the ":<a>-<b>" a scope ends with, or -1.
func lastRange(scope string) int {
	for i := len(scope) - 1; i >= 0; i-- {
		switch c := scope[i]; {
		case c == ':':
			if i == len(scope)-1 {
				return -1
			}
			return i
		case c == '-' || (c >= '0' && c <= '9'):
		default:
			return -1
		}
	}
	return -1
}

// Union is everything a reader has been shown of one file: the baseline's records with the
// current report's, by commit and section, the current one winning where both hold a commit. The
// removal, the warnings and the open incidents are the current report's alone: they are state, and
// keeping a closed incident in the baseline would silence it when it reopens. A
// hook that narrows each report to the lines being edited saves this as its baseline, so a
// decision shown for one edit is not shown again for the next edit of other lines, and one not yet
// shown is news when an edit reaches its lines.
func Union(current, baseline model.Report) model.Report {
	out := current
	out.Scope = ScopePath(current.Scope)
	// A commit the current report holds is judged by it alone: one that moved from active to
	// orphaned must not stay active in the baseline, or its return would be silent.
	held := map[string]bool{}
	for _, list := range [][]model.Record{current.Active, current.Superseded, current.Orphaned} {
		for _, r := range list {
			held[r.SHA] = true
		}
	}
	out.Active = unionRecords(current.Active, baseline.Active, held)
	out.Superseded = unionRecords(current.Superseded, baseline.Superseded, held)
	out.Orphaned = unionRecords(current.Orphaned, baseline.Orphaned, held)
	return out
}

func unionRecords(current, baseline []model.Record, held map[string]bool) []model.Record {
	out := append([]model.Record{}, current...)
	for _, r := range baseline {
		if !held[r.SHA] {
			out = append(out, r)
		}
	}
	return out
}
