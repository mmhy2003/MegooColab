package worktree

import (
	"context"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"
)

func usePath(t *testing.T) string {
	t.Helper()
	return filepath.Join(t.TempDir(), "worktrees", "a1", "MC-1")
}

func TestTryUseIsExclusive(t *testing.T) {
	path := usePath(t)
	u, err := TryUse(path, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	if !u.Created() {
		t.Fatal("the first TryUse did not create the lock file")
	}
	if _, err := os.Stat(LockPath(path)); err != nil {
		t.Fatalf("lock file: %v", err)
	}
	if _, err := TryUse(path, time.Now()); !errors.Is(err, ErrInUse) {
		t.Fatalf("second TryUse = %v, want ErrInUse", err)
	}
	u.Release(false)
	again, err := TryUse(path, time.Now())
	if err != nil {
		t.Fatalf("TryUse after Release: %v", err)
	}
	defer again.Release(false)
	if again.Created() {
		t.Fatal("TryUse says it created a lock file that was already there")
	}
}

func TestUseHoldsAcrossProcesses(t *testing.T) {
	path := usePath(t)
	ready := filepath.Join(t.TempDir(), "ready")
	cmd := exec.Command(os.Args[0], "-test.run=^$")
	cmd.Env = append(os.Environ(), "WORKTREE_HOLD_USE="+path, "WORKTREE_HOLD_READY="+ready)
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = cmd.Process.Kill(); _ = cmd.Wait() })
	deadline := time.Now().Add(20 * time.Second)
	for {
		if _, err := os.Stat(ready); err == nil {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("the child never took the use lock")
		}
		time.Sleep(20 * time.Millisecond)
	}
	if _, err := TryUse(path, time.Now()); !errors.Is(err, ErrInUse) {
		t.Fatalf("TryUse while another process holds it = %v, want ErrInUse", err)
	}
	// a process that dies holding the lock leaves no stale lock behind
	if err := cmd.Process.Kill(); err != nil {
		t.Fatal(err)
	}
	_ = cmd.Wait()
	u, err := TryUse(path, time.Now())
	if err != nil {
		t.Fatalf("TryUse after the holder died: %v", err)
	}
	u.Release(false)
}

func TestAwaitUseWaitsAndHonoursCtx(t *testing.T) {
	path := usePath(t)
	held, err := TryUse(path, time.Now())
	if err != nil {
		t.Fatal(err)
	}

	ctx, cancel := context.WithTimeout(context.Background(), 250*time.Millisecond)
	defer cancel()
	if _, err := AwaitUse(ctx, path); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("AwaitUse on a held lock = %v, want the ctx's error", err)
	}

	go func() {
		time.Sleep(200 * time.Millisecond)
		held.Release(false)
	}()
	start := time.Now()
	u, err := AwaitUse(context.Background(), path)
	if err != nil {
		t.Fatalf("AwaitUse: %v", err)
	}
	defer u.Release(false)
	if waited := time.Since(start); waited < 150*time.Millisecond {
		t.Fatalf("AwaitUse returned after %v, before the holder let go", waited)
	}
}

func TestReleaseTouchSetsLastRun(t *testing.T) {
	path := usePath(t)
	u, err := TryUse(path, time.Now().Add(-30*24*time.Hour))
	if err != nil {
		t.Fatal(err)
	}
	before := time.Now().Add(-2 * time.Second)
	u.Release(true)
	if got := LastRun(path); got.Before(before) || got.After(time.Now().Add(2*time.Second)) {
		t.Fatalf("LastRun after Release(true) = %v, want about now", got)
	}
}

func TestTryUseSetsCreatedTime(t *testing.T) {
	path := usePath(t)
	created := time.Now().Add(-5 * 24 * time.Hour).Truncate(time.Second)
	u, err := TryUse(path, created)
	if err != nil {
		t.Fatal(err)
	}
	mtime := func() time.Time {
		t.Helper()
		fi, err := os.Stat(LockPath(path))
		if err != nil {
			t.Fatal(err)
		}
		return fi.ModTime()
	}
	if got := mtime(); !got.Equal(created) {
		t.Fatalf("new lock file mtime = %v, want %v", got, created)
	}
	u.Release(false)
	if got := mtime(); !got.Equal(created) {
		t.Fatalf("mtime after Release(false) = %v, want %v", got, created)
	}
	// an existing lock file keeps its time: created applies only to a new one
	again, err := TryUse(path, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	again.Release(false)
	if got := mtime(); !got.Equal(created) {
		t.Fatalf("mtime after reopening = %v, want %v", got, created)
	}
}

func TestRemovingMarkRoundTrip(t *testing.T) {
	path := usePath(t)
	if _, ok := RemovingMark(path); ok {
		t.Fatal("RemovingMark without a lock file says removing")
	}
	lastRun := time.Now().Add(-3 * 24 * time.Hour).Truncate(time.Second)
	u, err := TryUse(path, lastRun)
	if err != nil {
		t.Fatal(err)
	}
	if _, ok := u.Removing(); ok {
		t.Fatal("a new lock file says removing")
	}
	if err := u.MarkRemoving("/r"); err != nil {
		t.Fatal(err)
	}
	if repo, ok := u.Removing(); !ok || repo != "/r" {
		t.Fatalf("Removing = %q, %v; want /r", repo, ok)
	}
	// read while the lock is held, as another process would
	if repo, ok := RemovingMark(path); !ok || repo != "/r" {
		t.Fatalf("RemovingMark = %q, %v; want /r", repo, ok)
	}
	if got := LastRun(path); !got.Equal(lastRun) {
		t.Fatalf("LastRun after MarkRemoving = %v, want it kept at %v", got, lastRun)
	}
	if err := u.ClearMark(); err != nil {
		t.Fatal(err)
	}
	if _, ok := RemovingMark(path); ok {
		t.Fatal("RemovingMark after ClearMark says removing")
	}
	if got := LastRun(path); !got.Equal(lastRun) {
		t.Fatalf("LastRun after ClearMark = %v, want it kept at %v", got, lastRun)
	}
	if err := u.MarkRemoving("/r"); err != nil {
		t.Fatal(err)
	}
	if err := u.Delete(); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(LockPath(path)); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("lock file after Delete: %v", err)
	}
	u2, err := TryUse(path, time.Now())
	if err != nil {
		t.Fatalf("TryUse after Delete: %v", err)
	}
	u2.Release(false)
}
