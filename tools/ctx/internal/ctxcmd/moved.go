package ctxcmd

import (
	"context"
	"fmt"
	"hash/fnv"
	"index/suffixarray"
	"path/filepath"
	"sort"
	"strings"
	"unicode"

	"ctx/internal/gitx"
	"ctx/internal/model"
)

// MovedFromKey is the trailer a commit names the source of text it moved with a rewrite by:
// `Moved-From: <path>@<rev>`, repeatable. git blame -C follows only verbatim copies; a move that
// also re-wraps, re-quotes, re-indents or changes format (a string constant into a data file)
// hands every line to the moving commit, and the decisions that governed the text stop reaching
// it. The trailer says where to look, and ctx matches the lines by their text.
const MovedFromKey = "moved-from"

// moveWindow is how many letters and digits two lines must share in a row to count as the same
// text, git -C's own threshold, so a common phrase is not mistaken for a move.
const moveWindow = 40

// maxMoveDepth bounds how many moves in a row are followed (a move of a move of ...).
const maxMoveDepth = 5

// maxMoveRunes bounds the source text indexed for one move, so one huge file cannot stall an edit.
const maxMoveRunes = 1 << 20

// minShortMove is the fewest letters and digits a moved line shorter than moveWindow needs to be
// matched at all. It is matched by its text, punctuation included, where that occurs exactly once in
// the source, or where every occurrence is owned by one commit: a short rule ("One claim per seal.")
// is found, a key or a phrase that recurs under several owners is not.
const minShortMove = 12

// maxShortRepeats is the most occurrences of a short moved line weighed for one owner.
const maxShortRepeats = 8

// MovedFrom is one parsed `Moved-From:` value.
type MovedFrom struct {
	Path string
	Rev  string
}

// ParseMovedFrom splits `<path>@<rev>` at its last `@`, so a path may hold one.
func ParseMovedFrom(value string) (MovedFrom, error) {
	value = strings.TrimSpace(value)
	i := strings.LastIndex(value, "@")
	if i <= 0 || i == len(value)-1 {
		return MovedFrom{}, fmt.Errorf("`Moved-From: %s` is not <path>@<rev>", value)
	}
	return MovedFrom{Path: strings.TrimSpace(value[:i]), Rev: strings.TrimSpace(value[i+1:])}, nil
}

// inherited is a commit reached through a move, and the move it was reached through.
type inherited struct {
	sha    string
	origin model.Origin
}

// follower walks the moves behind the lines of a scope. One follower serves one compile, so a
// source is matched and blamed once however many lines lead to it.
type follower struct {
	repo     *gitx.Repo
	seen     map[string]bool // path@sha already followed from a given set of lines
	cache    *moveCache
	found    []inherited
	reached  map[string]bool
	warnings []string
}

// moveCache is what followers of one compile share: sources read and blamed, trailers parsed.
type moveCache struct {
	top      string
	indexes  map[string]*sourceIndex
	blames   map[string][]gitx.BlameLine
	trailers map[string]gitx.Trailers
}

func newFollower(repo *gitx.Repo) *follower {
	return &follower{
		repo: repo, seen: map[string]bool{}, reached: map[string]bool{},
		cache: &moveCache{
			indexes: map[string]*sourceIndex{}, blames: map[string][]gitx.BlameLine{}, trailers: map[string]gitx.Trailers{},
		},
	}
}

// child is a follower of its own lines that shares this one's caches.
func (f *follower) child() *follower {
	c := newFollower(f.repo)
	c.cache = f.cache
	return c
}

func (f *follower) trailersOf(ctx context.Context, sha string) gitx.Trailers {
	t, ok := f.cache.trailers[sha]
	if !ok {
		t = f.repo.TrailersOf(ctx, sha)
		f.cache.trailers[sha] = t
	}
	return t
}

// stated reports whether a commit states a decision in a trailer, not in prose.
func (f *follower) stated(ctx context.Context, sha string) bool {
	return f.trailersOf(ctx, sha).Has("decision")
}

// absolute is a repository-relative path as an absolute one: blame reads a path against the
// directory git runs in, and ctx may run in a subdirectory.
func (f *follower) absolute(ctx context.Context, path string) string {
	if f.cache.top == "" {
		f.cache.top = f.repo.TopLevel(ctx)
	}
	return filepath.Join(f.cache.top, path)
}

// follow looks at the commits owning the wanted lines of path at rev (its blame is lines); for
// each one that names a move, it finds the source lines those lines came from, blames them at the
// source revision, and records their owners, then follows those owners' own moves.
func (f *follower) follow(ctx context.Context, path, rev string, lines []gitx.BlameLine, wanted func(int) bool, depth int) {
	if depth >= maxMoveDepth {
		return
	}
	byOwner := map[string][]int{}
	var owners []string
	for _, l := range lines {
		if !wanted(l.Line) {
			continue
		}
		if _, ok := byOwner[l.SHA]; !ok {
			owners = append(owners, l.SHA)
		}
		byOwner[l.SHA] = append(byOwner[l.SHA], l.Line)
	}
	var text []string // the file at rev, read once and only when a move needs it
	for _, owner := range owners {
		for _, value := range f.trailersOf(ctx, owner)[MovedFromKey] {
			moved, err := ParseMovedFrom(value)
			if err != nil {
				f.warn(fmt.Sprintf("%s: %v", shortSHA(owner), err))
				continue
			}
			source, err := f.repo.Resolve(ctx, moved.Rev)
			if err != nil || !f.repo.HasPath(ctx, source, moved.Path) {
				f.warn(fmt.Sprintf("%s: Moved-From %s@%s names no file; its history is not followed",
					shortSHA(owner), moved.Path, moved.Rev))
				continue
			}
			if text == nil {
				body, err := f.repo.Show(ctx, rev, path)
				if err != nil {
					f.warn(fmt.Sprintf("cannot read %s at %s to follow its moves", path, shortSHA(rev)))
					return
				}
				text = strings.Split(body, "\n")
			}
			f.move(ctx, owner, moved.Path, source, pick(text, byOwner[owner]), depth)
		}
	}
}

// move matches the moved lines against the source file and follows the source lines they hold.
func (f *follower) move(ctx context.Context, by, path, source string, moved []string, depth int) {
	key := path + "@" + source + "@" + strings.Join(moved, "\n")
	if f.seen[key] {
		return
	}
	f.seen[key] = true
	at := path + "@" + source
	ix, ok := f.cache.indexes[at]
	if !ok {
		body, err := f.repo.Show(ctx, source, path)
		if err != nil {
			f.warn(fmt.Sprintf("cannot read %s at %s", path, shortSHA(source)))
			return
		}
		if ix, err = newSourceIndex(strings.Split(body, "\n")); err != nil {
			f.warn(fmt.Sprintf("%s at %s: %v", path, shortSHA(source), err))
		}
		f.cache.indexes[at] = ix
	}
	if ix == nil {
		return
	}
	held, groups := ix.match(moved)
	if len(held) == 0 && len(groups) == 0 {
		return
	}
	lines, ok := f.cache.blames[at]
	if !ok {
		var err error
		// The same list the scope was blamed with; its report already carries any warning about it.
		opts, _ := blameIgnoreRevs(ctx, f.repo)
		opts.Path, opts.Rev = f.absolute(ctx, path), source
		lines, err = f.repo.Blame(ctx, opts)
		if err != nil {
			f.warn(fmt.Sprintf("cannot blame %s at %s", path, shortSHA(source)))
			return
		}
		f.cache.blames[at] = lines
	}
	owner := map[int]string{}
	for _, l := range lines {
		owner[l.Line] = l.SHA
	}
	for _, group := range groups {
		// A short line written more than once is the work of one commit when that commit owns
		// every copy; under several owners it is no evidence of any of them.
		one := owner[group[0]]
		for _, n := range group {
			if owner[n] != one {
				one = ""
				break
			}
		}
		if one != "" {
			for _, n := range group {
				held[n] = true
			}
		}
	}
	origin := model.Origin{Path: path, At: source, By: by}
	for _, sha := range gitx.SHAsWhere(lines, func(n int) bool { return held[n] }) {
		if !f.reached[sha] {
			f.reached[sha] = true
			f.found = append(f.found, inherited{sha: sha, origin: origin})
		}
	}
	f.follow(ctx, path, source, lines, func(n int) bool { return held[n] }, depth+1)
}

func (f *follower) warn(message string) {
	for _, w := range f.warnings {
		if w == message {
			return
		}
	}
	f.warnings = append(f.warnings, message)
}

// pick returns the given 1-indexed lines of text, in order, skipping any past its end.
func pick(text []string, numbers []int) []string {
	out := make([]string, 0, len(numbers))
	for _, n := range numbers {
		if n >= 1 && n <= len(text) {
			out = append(out, text[n-1])
		}
	}
	return out
}

// letters is a line as the match compares it: its letters and digits only, so quoting, escaping,
// punctuation, indentation and where a line was wrapped make no difference.
func letters(line string) []rune {
	var out []rune
	for _, r := range line {
		if unicode.IsLetter(r) || unicode.IsDigit(r) {
			out = append(out, r)
		}
	}
	return out
}

func windowHash(runes []rune) uint64 {
	h := fnv.New64a()
	_, _ = h.Write([]byte(string(runes)))
	return h.Sum64()
}

// sourceIndex is one source file prepared for matching: its letters and digits as one stream with
// every run of moveWindow indexed, for long moved lines, and its text with quotes, escapes and
// wrapping taken out under a suffix array, for short ones. It is built once per source and revision.
type sourceIndex struct {
	stream  []rune
	lineOf  []int
	windows map[uint64][]int
	text    string
	starts  []int // the offset in text where each source line begins
	sa      *suffixarray.Index
}

func newSourceIndex(source []string) (*sourceIndex, error) {
	ix := &sourceIndex{windows: map[uint64][]int{}}
	for i, line := range source {
		for _, r := range letters(line) {
			ix.stream = append(ix.stream, r)
			ix.lineOf = append(ix.lineOf, i+1)
		}
	}
	if len(ix.stream) > maxMoveRunes {
		return nil, fmt.Errorf("too large to match (%d letters and digits); its history is not followed", len(ix.stream))
	}
	for p := 0; p+moveWindow <= len(ix.stream); p++ {
		h := windowHash(ix.stream[p : p+moveWindow])
		ix.windows[h] = append(ix.windows[h], p)
	}
	var text strings.Builder
	for _, line := range source {
		ix.starts = append(ix.starts, text.Len())
		text.WriteString(plain(line))
		text.WriteByte(' ')
	}
	ix.text = text.String()
	ix.sa = suffixarray.New([]byte(ix.text))
	return ix, nil
}

// plain is a line's text as a short match compares it: without quotes and escapes, its spaces
// collapsed to one, and no space or comma at either end, so a sentence reads the same as a Python
// string, a JSON value or wrapped over several lines. Unlike a long line's letters and digits, the
// punctuation stays: `"type": "X"` is not the prose "type (X".
func plain(line string) string {
	line = strings.Map(func(r rune) rune {
		if r == '"' || r == '\'' || r == '\\' {
			return -1
		}
		return r
	}, line)
	return strings.Trim(strings.Join(strings.Fields(line), " "), " ,")
}

// lineAt is the 1-indexed source line an offset of text falls in.
func (ix *sourceIndex) lineAt(offset int) int {
	return sort.Search(len(ix.starts), func(i int) bool { return ix.starts[i] > offset })
}

// match returns the 1-indexed source lines whose text a moved line holds. A line of moveWindow
// letters and digits or more holds every source line one of its runs of moveWindow spans. A
// shorter one, of minShortMove or more, holds the source lines its plain text spans where it occurs
// exactly once; where it occurs more than once (at most maxShortRepeats), every occurrence's lines
// are returned as one group, which the caller accepts when a single commit owns them all.
func (ix *sourceIndex) match(moved []string) (held map[int]bool, groups [][]int) {
	held = map[int]bool{}
	for _, line := range moved {
		runes := letters(line)
		if len(runes) >= moveWindow {
			for q := 0; q+moveWindow <= len(runes); q++ {
				window := runes[q : q+moveWindow]
				for _, p := range ix.windows[windowHash(window)] {
					if !sameRunes(ix.stream[p:p+moveWindow], window) {
						continue // a hash collision, not the same text
					}
					for _, n := range ix.lineOf[p : p+moveWindow] {
						held[n] = true
					}
				}
			}
			continue
		}
		pattern := plain(line)
		if len(runes) < minShortMove || pattern == "" {
			continue
		}
		offsets := ix.sa.Lookup([]byte(pattern), maxShortRepeats+1)
		if len(offsets) == 0 || len(offsets) > maxShortRepeats {
			continue
		}
		var spanned []int
		for _, off := range offsets {
			for n := ix.lineAt(off); n <= ix.lineAt(off+len(pattern)-1); n++ {
				spanned = append(spanned, n)
			}
		}
		if len(offsets) == 1 {
			for _, n := range spanned {
				held[n] = true
			}
		} else {
			groups = append(groups, spanned)
		}
	}
	return held, groups
}

// matchLines is match over a source read once, for one set of moved lines: the lines held, with
// every repeated short line's group held too (as if one commit owned them all).
func matchLines(source, moved []string) (map[int]bool, error) {
	ix, err := newSourceIndex(source)
	if err != nil {
		return nil, err
	}
	held, groups := ix.match(moved)
	for _, group := range groups {
		for _, n := range group {
			held[n] = true
		}
	}
	return held, nil
}

func sameRunes(a, b []rune) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

func shortSHA(sha string) string {
	if len(sha) > 12 {
		return sha[:12]
	}
	return sha
}

// sortedLines is a set of line numbers in order, for messages and tests.
func sortedLines(set map[int]bool) []int {
	out := make([]int, 0, len(set))
	for n := range set {
		out = append(out, n)
	}
	sort.Ints(out)
	return out
}
