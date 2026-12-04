package gitstate

import (
	"path/filepath"
	"testing"
)

func TestStashedOnFindsTheTasksStash(t *testing.T) {
	main := repo(t)
	run(t, main, "branch", "-M", "main")
	wt := filepath.Join(t.TempDir(), "wt")
	run(t, main, "worktree", "add", "-q", "-b", "megoo/MC-1-x", wt)
	stashed := func() bool {
		t.Helper()
		got, err := StashedOn(wt, "megoo/MC-1-")
		if err != nil {
			t.Fatal(err)
		}
		return got
	}
	if stashed() {
		t.Fatal("no stash, yet StashedOn is true")
	}
	writeText(t, filepath.Join(main, "a.txt"), "m\n")
	run(t, main, "stash")
	if stashed() {
		t.Fatal("a stash on main counted as the task's")
	}
	writeText(t, filepath.Join(wt, "a.txt"), "w\n")
	run(t, wt, "stash")
	if !stashed() {
		t.Fatal("the stash on megoo/MC-1-x was not found")
	}
}
