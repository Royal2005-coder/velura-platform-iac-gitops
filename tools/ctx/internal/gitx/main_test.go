package gitx_test

import (
	"os"
	"testing"

	"ctx/internal/testutil"
)

// TestMain isolates git from the developer's config before any test runs (testutil.IsolateGitConfig).
func TestMain(m *testing.M) {
	testutil.IsolateGitConfig()
	os.Exit(m.Run())
}
