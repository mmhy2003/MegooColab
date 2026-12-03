package gitstate

import (
	"path/filepath"
	"testing"
)

// MC-256: every worktree of a repository shares its git dir, so another task's
// writes to it must not make this task's read-only run look like it changed the
// repository.

// pair is a bound repo with two linked worktrees of it, A on megoo/MEG-5-a and
// B on megoo/MEG-6-b, both pinned.
func pair(t *testing.T) (main, a, b string) {
	t.Helper()
	main = repo(t)
	a, b = filepath.Join(t.TempDir(), "a"), filepath.Join(t.TempDir(), "b")
	run(t, main, "worktree", "add", "-q", "-b", "megoo/MEG-5-a", a)
	run(t, main, "worktree", "add", "-q", "-b", "megoo/MEG-6-b", b)
	for _, wt := range []string{a, b} {
		if err := Pin(wt, main); err != nil {
			t.Fatal(err)
		}
	}
	return
}

const prefixA = "megoo/MEG-5-"

func TestAnotherWorktreesBranchSetupIsNotDirty(t *testing.T) {
	main, a, _ := pair(t)
	before, err := CapturePrefixed(a, prefixA)
	if err != nil {
		t.Fatal(err)
	}
	for _, kv := range [][2]string{
		{"branch.megoo/MEG-6-b.remote", "origin"},
		{"branch.megoo/MEG-6-b.merge", "refs/heads/megoo/MEG-6-b"},
		{"branch.megoo/MEG-6-b.megoocolab-start", "develop"},
		{"branch.megoo/MEG-6-b.megoocolab-default", "develop"},
		{"branch.megoo/MEG-6-b.megoocolab-repository", "https://example.com/x"},
		{"branch.megoo/MEG-7-c.megoocolab-start", "develop"}, // a branch with no worktree yet
	} {
		run(t, main, "config", kv[0], kv[1])
	}
	st, err := CaptureAfter(a, &before)
	if err != nil || st.Dirty {
		t.Fatalf("after another task set up its branch: %+v, %v", st, err)
	}
}

func TestSharedSettingsThatMatterStayDirty(t *testing.T) {
	for _, kv := range [][2]string{
		{"core.hooksPath", "/tmp/h"},
		{"filter.x.clean", "cat"},
		{"core.fsmonitor", "true"},
		{"include.path", "/tmp/inc"},
		{"branch.megoo/MEG-5-a.remote", "origin"}, // its own branch, under the prefix
	} {
		t.Run(kv[0], func(t *testing.T) {
			_, a, _ := pair(t)
			before, err := CapturePrefixed(a, prefixA)
			if err != nil {
				t.Fatal(err)
			}
			run(t, a, "config", kv[0], kv[1])
			if st, _ := CaptureAfter(a, &before); !st.Dirty {
				t.Fatalf("%s set by the run was not noticed: %+v", kv[0], st)
			}
		})
	}
}

func TestOwnBranchKeyWithoutPrefixIsDirty(t *testing.T) {
	_, a, _ := pair(t)
	before, err := Capture(a) // no prefix: the branch HEAD is on counts as its own
	if err != nil {
		t.Fatal(err)
	}
	run(t, a, "config", "branch.megoo/MEG-5-a.megoocolab-start", "x")
	if st, _ := CaptureAfter(a, &before); !st.Dirty {
		t.Fatalf("a key of HEAD's own branch was not noticed: %+v", st)
	}
}

func TestSwappedValuesOfOneKeyAreDirty(t *testing.T) {
	_, a, _ := pair(t)
	run(t, a, "config", "--add", "x.y", "1")
	run(t, a, "config", "--add", "x.y", "2")
	before, err := CapturePrefixed(a, prefixA)
	if err != nil {
		t.Fatal(err)
	}
	run(t, a, "config", "--unset-all", "x.y")
	run(t, a, "config", "--add", "x.y", "2")
	run(t, a, "config", "--add", "x.y", "1")
	if st, _ := CaptureAfter(a, &before); !st.Dirty {
		t.Fatalf("swapping the values of x.y was not noticed: %+v", st)
	}
}
