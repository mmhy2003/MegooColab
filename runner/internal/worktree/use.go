package worktree

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// ErrInUse is TryUse's answer when a run, or a removal in this or another process, holds the worktree.
var ErrInUse = errors.New("in use by a run")

// Use is a held use lock: an OS file lock on <path>.lock, beside the worktree. Runs hold it for their whole
// length and a removal holds it while it checks and removes, so the two never meet, even across processes. The
// OS lets go of it when the process dies, so a crash leaves no stale lock. The file's modification time is the
// worktree's last run, and its content says whether a removal is under way.
type Use struct {
	f       *os.File
	path    string // the lock file
	created bool
}

// removingPrefix starts the content of a lock file whose worktree is being removed; the repository follows.
const removingPrefix = "removing\n"

// LockPath is the use lock's file for the worktree at path.
func LockPath(path string) string {
	return path + ".lock"
}

// TryUse takes the worktree's use lock without waiting: ErrInUse when it is held. A lock file it creates gets
// the modification time created, so a worktree that predates its lock file keeps its age.
func TryUse(path string, created time.Time) (*Use, error) {
	lp := LockPath(path)
	if err := os.MkdirAll(filepath.Dir(lp), 0o755); err != nil {
		return nil, fmt.Errorf("worktree: %w", err)
	}
	// a holder that deletes the file lets go after it is gone (see Delete): a lock taken on a file no longer
	// at lp is worth nothing, so it is taken again on the file that is there now
	for range 10 {
		isNew := true
		f, err := os.OpenFile(lp, os.O_RDWR|os.O_CREATE|os.O_EXCL, 0o600)
		if errors.Is(err, os.ErrExist) {
			isNew = false
			f, err = os.OpenFile(lp, os.O_RDWR, 0o600)
			if errors.Is(err, os.ErrNotExist) {
				continue
			}
		}
		if err != nil {
			return nil, fmt.Errorf("worktree: %w", err)
		}
		ok, err := tryLock(f)
		if err != nil {
			_ = f.Close()
			return nil, fmt.Errorf("worktree: lock %s: %w", lp, err)
		}
		if !ok {
			_ = f.Close()
			return nil, ErrInUse
		}
		if !sameFile(f, lp) {
			unlock(f)
			_ = f.Close()
			continue
		}
		if isNew {
			_ = os.Chtimes(lp, created, created)
		}
		return &Use{f: f, path: lp, created: isNew}, nil
	}
	return nil, ErrInUse
}

func sameFile(f *os.File, path string) bool {
	held, err := f.Stat()
	if err != nil {
		return false
	}
	now, err := os.Stat(path)
	return err == nil && os.SameFile(held, now)
}

// AwaitUse is TryUse(path, time.Now()) every 100 ms until it gets the lock or ctx ends.
func AwaitUse(ctx context.Context, path string) (*Use, error) {
	tick := time.NewTicker(100 * time.Millisecond)
	defer tick.Stop()
	for {
		u, err := TryUse(path, time.Now())
		if !errors.Is(err, ErrInUse) {
			return u, err
		}
		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-tick.C:
		}
	}
}

// Created says this TryUse made the lock file.
func (u *Use) Created() bool {
	return u.created
}

// Removing gives the repository of a removal that was under way when the lock was last let go.
func (u *Use) Removing() (repo string, ok bool) {
	b, err := os.ReadFile(u.path)
	if err != nil {
		return "", false
	}
	return parseMark(b)
}

// MarkRemoving records that the worktree of repo is being removed, so an interrupted removal can be finished.
// The modification time, the last run, is kept.
func (u *Use) MarkRemoving(repo string) error {
	return u.rewrite([]byte(removingPrefix + repo + "\n"))
}

// ClearMark empties the lock file, keeping its modification time.
func (u *Use) ClearMark() error {
	return u.rewrite(nil)
}

func (u *Use) rewrite(b []byte) error {
	fi, err := u.f.Stat()
	if err != nil {
		return fmt.Errorf("worktree: %w", err)
	}
	if err := u.f.Truncate(0); err != nil {
		return fmt.Errorf("worktree: %w", err)
	}
	if _, err := u.f.WriteAt(b, 0); err != nil {
		return fmt.Errorf("worktree: %w", err)
	}
	if err := u.f.Sync(); err != nil {
		return fmt.Errorf("worktree: %w", err)
	}
	if err := os.Chtimes(u.path, fi.ModTime(), fi.ModTime()); err != nil {
		return fmt.Errorf("worktree: %w", err)
	}
	return nil
}

// Release lets go of the lock. touch sets the lock file's modification time to now: a run ending.
func (u *Use) Release(touch bool) {
	if touch {
		now := time.Now()
		_ = os.Chtimes(u.path, now, now)
	}
	unlock(u.f)
	_ = u.f.Close()
}

// Delete lets go of the lock and removes the lock file: the worktree is gone.
func (u *Use) Delete() error {
	var err error
	if removeWhileLocked {
		err = os.Remove(u.path)
		unlock(u.f)
		_ = u.f.Close()
	} else {
		unlock(u.f)
		_ = u.f.Close()
		err = os.Remove(u.path)
	}
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return fmt.Errorf("worktree: %w", err)
	}
	return nil
}

// RemovingMark reads the lock file of the worktree at path without taking the lock: the repository of a removal
// under way or interrupted.
func RemovingMark(path string) (repo string, ok bool) {
	b, err := os.ReadFile(LockPath(path))
	if err != nil {
		return "", false
	}
	return parseMark(b)
}

func parseMark(b []byte) (string, bool) {
	rest, ok := strings.CutPrefix(strings.ReplaceAll(string(b), "\r\n", "\n"), removingPrefix)
	if !ok {
		return "", false
	}
	return strings.TrimSuffix(rest, "\n"), true
}
