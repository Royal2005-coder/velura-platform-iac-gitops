package gitx_test

import (
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"ctx/internal/testutil"
)

func TestIsDir(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("app/nested/a.ts", "export const a = 1;\n")
	r.Write("top.txt", "x\n")
	r.Commit("seed")

	cases := map[string]bool{
		"app":             true,
		"app/nested":      true,
		"":                true, // the repository root
		"top.txt":         false,
		"app/missing":     false,
		"app/nested/a.ts": false,
	}
	for path, want := range cases {
		if got := r.IsDir(testutil.Ctx(), path); got != want {
			t.Errorf("IsDir(%q) = %v, want %v", path, got, want)
		}
	}
}

func TestFiles(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("app/b.ts", "b\n")
	r.Write("app/nested/a.ts", "a\n")
	r.Write("app/odd name.ts", "o\n")
	r.Write("elsewhere.ts", "e\n")
	r.Commit("seed")

	got := r.Files(testutil.Ctx(), "app")
	want := []string{"app/b.ts", "app/nested/a.ts", "app/odd name.ts"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("Files(app) = %v, want %v", got, want)
	}
	if all := r.Files(testutil.Ctx(), ""); len(all) != 4 {
		t.Fatalf("Files(root) = %v, want all four files", all)
	}
	if none := r.Files(testutil.Ctx(), "nope"); len(none) != 0 {
		t.Fatalf("Files(nope) = %v, want none", none)
	}
}

func TestTreeDecisionsSpansEveryFileBeneathTheDirectory(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("app/a.ts", "a\n")
	a := r.Commit("a", "Decision:a")
	r.Write("app/sub/b.ts", "b\n")
	b := r.Commit("b", "Decision:b")
	r.Write("other/c.ts", "c\n")
	r.Commit("c", "Decision:c")

	got := r.TreeDecisions(testutil.Ctx(), "app")
	want := []string{b, a} // newest first
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("TreeDecisions(app) = %v, want %v", got, want)
	}
}

// TestBlameIgnoreRevsFiles lists what git opens: every non-empty value. An empty value in config
// resets nothing (git sorts config values, so "" is always first), so a missing file before it
// still makes plain `git blame` die, and ctx must still see it.
// TestBlameIgnoreRevsFilesExpandsHome: a value starting with ~/ is read as git reads a path
// (git config --path), so it names the file under HOME, as plain git blame would open it.
func TestBlameIgnoreRevsFilesExpandsHome(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	r := testutil.NewRepo(t)
	r.Write("f.txt", "x\n")
	r.Commit("seed")
	r.Git("config", "--add", "blame.ignoreRevsFile", "~/ign")
	want := []string{filepath.Join(home, "ign")}
	if got := r.BlameIgnoreRevsFiles(testutil.Ctx()); !reflect.DeepEqual(got, want) {
		t.Fatalf("got %#v, want %#v", got, want)
	}
}

func TestBlameIgnoreRevsFiles(t *testing.T) {
	r := testutil.NewRepo(t)
	r.Write("f.txt", "x\n")
	r.Commit("seed")
	if got := r.BlameIgnoreRevsFiles(testutil.Ctx()); got != nil {
		t.Fatalf("unset: got %#v, want nil", got)
	}
	r.Git("config", "--add", "blame.ignoreRevsFile", "nope")
	r.Git("config", "--add", "blame.ignoreRevsFile", "")
	r.Git("config", "--add", "blame.ignoreRevsFile", ".config/ignore-revs")
	r.Git("config", "--add", "blame.ignoreRevsFile", "")
	want := []string{"nope", ".config/ignore-revs"}
	if got := r.BlameIgnoreRevsFiles(testutil.Ctx()); !reflect.DeepEqual(got, want) {
		t.Fatalf("got %#v, want %#v", got, want)
	}
	// The premise, pinned against the git running the tests: the empty value did not reset the list,
	// so git still opens the missing "nope" and dies, though the file after "" exists.
	r.Write(".config/ignore-revs", "")
	if out, err := r.GitErr("blame", "--", "f.txt"); err == nil || !strings.Contains(out, "nope") {
		t.Fatalf("plain git blame with [nope, \"\", ...]: err %v, output %q; want it to die opening nope", err, out)
	}
}
