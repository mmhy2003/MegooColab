package gitstate

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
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

func writeText(t *testing.T, path, content string) {
	t.Helper()
	if err := os.WriteFile(path, []byte(content), 0o644); err != nil {
		t.Fatal(err)
	}
}

func TestAnotherWorktreesStashIsNotDirty(t *testing.T) {
	main, a, b := pair(t)
	before, err := CapturePrefixed(a, prefixA)
	if err != nil {
		t.Fatal(err)
	}
	writeText(t, filepath.Join(b, "a.txt"), "b\n")
	run(t, b, "stash")
	writeText(t, filepath.Join(main, "a.txt"), "m\n") // the developer's stash on another branch
	run(t, main, "stash")
	st, err := CaptureAfter(a, &before)
	if err != nil || st.Dirty {
		t.Fatalf("after other worktrees stashed: %+v, %v", st, err)
	}
}

func TestOwnStashIsDirty(t *testing.T) {
	_, a, _ := pair(t)
	before, err := CapturePrefixed(a, prefixA)
	if err != nil {
		t.Fatal(err)
	}
	writeText(t, filepath.Join(a, "a.txt"), "a2\n")
	run(t, a, "stash")
	if st, _ := CaptureAfter(a, &before); !st.Dirty {
		t.Fatalf("the run's own stash was not noticed: %+v", st)
	}
}

func TestDroppingOwnStashIsDirty(t *testing.T) {
	_, a, _ := pair(t)
	writeText(t, filepath.Join(a, "a.txt"), "a2\n")
	run(t, a, "stash")
	before, err := CapturePrefixed(a, prefixA)
	if err != nil {
		t.Fatal(err)
	}
	run(t, a, "stash", "drop")
	if st, _ := CaptureAfter(a, &before); !st.Dirty {
		t.Fatalf("dropping the run's own stash was not noticed: %+v", st)
	}
}

// stashCreate runs git stash create in dir and returns the commit id. Unlike
// run, it reads only stdout: with core.autocrlf (the default on Windows) git
// also prints an "LF will be replaced by CRLF" warning on stderr.
func stashCreate(t *testing.T, dir string) string {
	t.Helper()
	cmd := exec.Command("git", "-C", dir, "-c", "user.name=t", "-c", "user.email=t@t", "stash", "create")
	out, err := cmd.Output()
	if err != nil {
		t.Fatalf("git stash create: %v", err)
	}
	return strings.TrimSpace(string(out))
}

// git 2.34 writes the last part of the branch name in a stash subject ("WIP on
// MEG-5-a: "); a git that writes the full name ("WIP on megoo/MEG-5-a: ") must
// count the same. git stash store sets the subject, so either form can be made.
func TestOwnStashWithTheFullBranchNameIsDirty(t *testing.T) {
	_, a, b := pair(t)
	before, err := CapturePrefixed(a, prefixA)
	if err != nil {
		t.Fatal(err)
	}
	writeText(t, filepath.Join(b, "a.txt"), "b\n")
	other := stashCreate(t, b)
	run(t, b, "stash", "store", "-m", "WIP on megoo/MEG-6-b: other", other)
	if st, err := CaptureAfter(a, &before); err != nil || st.Dirty {
		t.Fatalf("another task's full-name stash: %+v, %v", st, err)
	}
	writeText(t, filepath.Join(a, "a.txt"), "a2\n")
	id := stashCreate(t, a)
	run(t, a, "checkout", "--", "a.txt") // only the stash entry differs, as after git stash
	if st, err := CaptureAfter(a, &before); err != nil || st.Dirty {
		t.Fatalf("before the entry is stored: %+v, %v", st, err)
	}
	run(t, a, "stash", "store", "-m", "WIP on megoo/MEG-5-a: mine", id)
	if st, _ := CaptureAfter(a, &before); !st.Dirty {
		t.Fatalf("the run's own full-name stash was not noticed: %+v", st)
	}
}
