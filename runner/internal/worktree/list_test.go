package worktree

import (
	"context"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestListFindsWorktreesAndLockOnlyEntries(t *testing.T) {
	cache := t.TempDir()
	a1 := filepath.Join(Root(cache), "a1")
	for _, d := range []string{"MC-1", "MC-Q2", ".x"} {
		if err := os.MkdirAll(filepath.Join(a1, d), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	// MC-1 has its lock file beside its folder: one entry, not two
	for _, f := range []string{"MC-1.lock", "MC-3.lock", "notes.txt"} {
		if err := os.WriteFile(filepath.Join(a1, f), nil, 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.Symlink(t.TempDir(), filepath.Join(a1, "MC-4")); err != nil {
		t.Fatal(err)
	}

	got, err := List(cache)
	if err != nil {
		t.Fatal(err)
	}
	want := []Entry{
		{AgentID: "a1", Key: "MC-1", Path: filepath.Join(a1, "MC-1")},
		{AgentID: "a1", Key: "MC-3", Path: filepath.Join(a1, "MC-3")},
		{AgentID: "a1", Key: "MC-Q2", Path: filepath.Join(a1, "MC-Q2")},
	}
	if len(got) != len(want) {
		t.Fatalf("List = %+v, want %+v", got, want)
	}
	for i := range want {
		if got[i] != want[i] {
			t.Fatalf("List[%d] = %+v, want %+v", i, got[i], want[i])
		}
	}
}

func TestListSortsByAgentThenKeyAndToleratesNoRoot(t *testing.T) {
	cache := t.TempDir()
	if got, err := List(cache); err != nil || len(got) != 0 {
		t.Fatalf("List of an empty cache = %v, %v", got, err)
	}
	for _, d := range []string{"b2/MC-1", "a1/MC-2", "a1/MC-10"} {
		if err := os.MkdirAll(filepath.Join(Root(cache), d), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	got, err := List(cache)
	if err != nil {
		t.Fatal(err)
	}
	var keys []string
	for _, e := range got {
		keys = append(keys, e.AgentID+"/"+e.Key)
	}
	if want := "[a1/MC-10 a1/MC-2 b2/MC-1]"; fmt.Sprint(keys) != want {
		t.Fatalf("List = %v, want %s", keys, want)
	}
}

func TestPathForRejectsUnsafeIDs(t *testing.T) {
	cache := t.TempDir()
	p, err := PathFor(cache, "a1", "MC-1")
	if err != nil {
		t.Fatal(err)
	}
	if want := filepath.Join(cache, "worktrees", "a1", "MC-1"); p != want {
		t.Fatalf("PathFor = %q, want %q", p, want)
	}
	for _, c := range [][2]string{{"..", "MC-1"}, {"a1", ".."}, {"a1/b", "MC-1"}, {"a1", "../x"}, {"", "MC-1"}, {"a1", ".x"}} {
		if _, err := PathFor(cache, c[0], c[1]); err == nil {
			t.Fatalf("PathFor(%q, %q) accepted", c[0], c[1])
		}
	}
}

func TestLastRunFallsBackToGitAdminFiles(t *testing.T) {
	repo, cache := newRepo(t), t.TempDir()
	path, _, err := Ensure(context.Background(), io.Discard, repo, cache, "agent-1", "MEG-1", "Title")
	if err != nil {
		t.Fatal(err)
	}
	admin := adminDir(t, path)
	base := time.Now().Add(-48 * time.Hour).Truncate(time.Second)
	set := func(p string, at time.Time) {
		t.Helper()
		if err := os.Chtimes(p, at, at); err != nil {
			t.Fatal(err)
		}
	}
	set(path, base)
	set(filepath.Join(admin, "HEAD"), base)
	set(filepath.Join(admin, "index"), base)
	set(filepath.Join(admin, "logs", "HEAD"), base)
	if got := LastRun(path); !got.Equal(base) {
		t.Fatalf("LastRun = %v, want %v", got, base)
	}
	for i, f := range []string{"HEAD", "index", filepath.Join("logs", "HEAD")} {
		at := base.Add(time.Duration(i+1) * time.Hour)
		set(filepath.Join(admin, f), at)
		if got := LastRun(path); !got.Equal(at) {
			t.Fatalf("after touching %s: LastRun = %v, want %v", f, got, at)
		}
	}
	newest := base.Add(10 * time.Hour)
	set(path, newest)
	if got := LastRun(path); !got.Equal(newest) {
		t.Fatalf("after touching the folder: LastRun = %v, want %v", got, newest)
	}
}

func TestLastRunIsTheLockFileTimeWhenThereIsOne(t *testing.T) {
	path := filepath.Join(t.TempDir(), "MC-1")
	if err := os.MkdirAll(path, 0o755); err != nil {
		t.Fatal(err)
	}
	created := time.Now().Add(-72 * time.Hour).Truncate(time.Second)
	u, err := TryUse(path, created)
	if err != nil {
		t.Fatal(err)
	}
	u.Release(false)
	if got := LastRun(path); !got.Equal(created) {
		t.Fatalf("LastRun = %v, want the lock file's %v", got, created)
	}
}

func TestLastRunOfNothingIsZero(t *testing.T) {
	if got := LastRun(filepath.Join(t.TempDir(), "MC-1")); !got.IsZero() {
		t.Fatalf("LastRun = %v, want zero", got)
	}
}
