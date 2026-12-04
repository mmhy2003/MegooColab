package worktree

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

// Entry is one worktree the runner made: <cacheRoot>/worktrees/<agent>/<key>.
type Entry struct {
	AgentID, Key string
	Path         string // <cacheRoot>/worktrees/<agent>/<key>; the folder may be gone when only its lock file is left
}

// Root is the folder that holds every agent's worktrees.
func Root(cacheRoot string) string {
	return filepath.Join(cacheRoot, "worktrees")
}

// PathFor is the worktree path of an agent's task or question, refusing ids that could leave Root.
func PathFor(cacheRoot, agentID, key string) (string, error) {
	if !safeID.MatchString(key) || !safeID.MatchString(agentID) {
		return "", fmt.Errorf("worktree: unsafe agent id or task key")
	}
	path := filepath.Join(Root(cacheRoot), agentID, key)
	if rel, e := filepath.Rel(Root(cacheRoot), path); e != nil || rel == ".." || strings.HasPrefix(rel, ".."+string(filepath.Separator)) {
		return "", fmt.Errorf("worktree: path escapes the worktree root")
	}
	return path, nil
}

// List gives the worktrees under Root, sorted by agent then key: each folder with a safe name, and each
// <key>.lock whose folder is gone (a removal that was interrupted after the folder went). Symbolic links and
// anything else are not the runner's and are left out. A missing Root is an empty list.
func List(cacheRoot string) ([]Entry, error) {
	agents, err := os.ReadDir(Root(cacheRoot))
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	} else if err != nil {
		return nil, fmt.Errorf("worktree: %w", err)
	}
	var out []Entry
	for _, a := range agents {
		if !a.IsDir() || !safeID.MatchString(a.Name()) {
			continue
		}
		dir := filepath.Join(Root(cacheRoot), a.Name())
		items, err := os.ReadDir(dir)
		if err != nil {
			return nil, fmt.Errorf("worktree: %w", err)
		}
		for _, it := range items {
			if it.Type()&os.ModeSymlink != 0 {
				continue
			}
			key := it.Name()
			if !it.IsDir() {
				k, ok := strings.CutSuffix(key, ".lock")
				if !ok || !it.Type().IsRegular() {
					continue
				}
				if _, err := os.Lstat(filepath.Join(dir, k)); !errors.Is(err, os.ErrNotExist) {
					continue // the folder (or something else of that name) is there: counted as itself
				}
				key = k
			}
			if !safeID.MatchString(key) {
				continue
			}
			out = append(out, Entry{AgentID: a.Name(), Key: key, Path: filepath.Join(dir, key)})
		}
	}
	sort.Slice(out, func(i, j int) bool {
		if out[i].AgentID != out[j].AgentID {
			return out[i].AgentID < out[j].AgentID
		}
		return out[i].Key < out[j].Key
	})
	return out, nil
}

// LastRun is the last time a run used the worktree at path: its lock file's modification time, which a run sets
// when it lets go. A worktree no run has locked yet (made before the lock existed) has the newest modification
// time of its folder and of its git admin files HEAD, index and logs/HEAD. Nothing found is the zero time.
func LastRun(path string) time.Time {
	if fi, err := os.Stat(LockPath(path)); err == nil {
		return fi.ModTime()
	}
	var last time.Time
	newer := func(p string) {
		if fi, err := os.Stat(p); err == nil && fi.ModTime().After(last) {
			last = fi.ModTime()
		}
	}
	newer(path)
	if admin, ok := gitAdminDir(path); ok {
		for _, f := range []string{"HEAD", "index", filepath.Join("logs", "HEAD")} {
			newer(filepath.Join(admin, f))
		}
	}
	return last
}

// gitAdminDir is the worktree's admin directory, from the gitdir: line of its .git file, as broken reads it.
func gitAdminDir(path string) (string, bool) {
	b, err := os.ReadFile(filepath.Join(path, ".git"))
	if err != nil {
		return "", false
	}
	admin, ok := strings.CutPrefix(strings.TrimSpace(string(b)), "gitdir:")
	if !ok {
		return "", false
	}
	if admin = strings.TrimSpace(admin); !filepath.IsAbs(admin) {
		admin = filepath.Join(path, admin)
	}
	return admin, true
}
