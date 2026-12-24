package cmd

import (
	"bytes"
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/mmhy2003/megoocolab/runner/internal/config"
	"github.com/mmhy2003/megoocolab/runner/internal/testserver"
	"github.com/mmhy2003/megoocolab/runner/internal/worktree"
)

func TestParseOlderThan(t *testing.T) {
	for in, want := range map[string]time.Duration{
		"7d":    7 * 24 * time.Hour,
		"36h":   36 * time.Hour,
		"0d":    0,
		"1h30m": 90 * time.Minute,
	} {
		got, err := parseOlderThan(in)
		if err != nil || got != want {
			t.Errorf("parseOlderThan(%q) = %v, %v; want %v, nil", in, got, err, want)
		}
	}
	for _, in := range []string{"x", "-1d", "7", "-2h"} {
		if got, err := parseOlderThan(in); err == nil {
			t.Errorf("parseOlderThan(%q) = %v, nil; want an error", in, got)
		}
	}
}

const pruneAgent = "a1b2c3d4"

// pruneFixture is a clone with main pushed to its origin, the runner's cache redirected to a temp dir, a login
// pointing at a fake server, and the server's answers by key.
type pruneFixture struct {
	repo, cache string
	server      *testserver.Server
	retention   *int

	mu      sync.Mutex
	answers map[string]map[string]any
}

func gitIn(t *testing.T, dir string, args ...string) {
	t.Helper()
	out, err := exec.Command("git", append([]string{"-C", dir}, args...)...).CombinedOutput()
	if err != nil {
		t.Fatalf("git %v: %v\n%s", args, err, out)
	}
}

func newPruneFixture(t *testing.T) *pruneFixture {
	t.Helper()
	home := t.TempDir()
	t.Setenv("XDG_CACHE_HOME", filepath.Join(home, "cache"))
	t.Setenv("LOCALAPPDATA", filepath.Join(home, "cache"))
	t.Setenv("HOME", home)
	cache, err := cacheRoot()
	if err != nil {
		t.Fatal(err)
	}

	f := &pruneFixture{repo: t.TempDir(), cache: cache, answers: map[string]map[string]any{}}
	origin := filepath.Join(t.TempDir(), "origin.git")
	gitIn(t, f.repo, "init", "-q")
	gitIn(t, f.repo, "config", "user.name", "T")
	gitIn(t, f.repo, "config", "user.email", "t@example.com")
	gitIn(t, f.repo, "config", "commit.gpgsign", "false")
	if err := os.WriteFile(filepath.Join(f.repo, "a.txt"), []byte("a"), 0o644); err != nil {
		t.Fatal(err)
	}
	gitIn(t, f.repo, "add", ".")
	gitIn(t, f.repo, "commit", "-q", "-m", "init")
	gitIn(t, f.repo, "init", "-q", "--bare", origin)
	gitIn(t, f.repo, "remote", "add", "origin", origin)
	gitIn(t, f.repo, "push", "-q", "origin", "HEAD:refs/heads/main")

	f.server = testserver.New(t, "tok")
	f.server.SetWorktrees(func(items []map[string]string) []map[string]any {
		f.mu.Lock()
		defer f.mu.Unlock()
		out := make([]map[string]any, 0, len(items))
		for _, it := range items {
			a := map[string]any{"agent_id": it["agent_id"], "key": it["key"], "state": "unknown"}
			for k, v := range f.answers[it["key"]] {
				a[k] = v
			}
			out = append(out, a)
		}
		return out
	})

	orig := loadConfig
	t.Cleanup(func() { loadConfig = orig })
	loadConfig = func() (config.Config, error) {
		return config.Config{URL: f.server.URL(), Token: "tok", WorktreeRetentionDays: f.retention}, nil
	}
	return f
}

// worktree makes the worktree <agent>/<key>, with nothing of its own, last used 30 days ago.
func (f *pruneFixture) worktree(t *testing.T, agent, key string) string {
	t.Helper()
	path, _, _, err := worktree.EnsureFrom(context.Background(), nil, f.repo, f.cache, agent, key, "t", "", nil)
	if err != nil {
		t.Fatal(err)
	}
	u, err := worktree.TryUse(path, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	u.Release(false)
	old := time.Now().Add(-30 * 24 * time.Hour)
	if err := os.Chtimes(worktree.LockPath(path), old, old); err != nil {
		t.Fatal(err)
	}
	return path
}

func (f *pruneFixture) released(key, reason string, at time.Time) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.answers[key] = map[string]any{"state": "released", "reason": reason, "released_at": at.UTC().Format(time.RFC3339)}
}

// runPrune runs `worktrees prune args...` and gives its error, stdout and stderr.
func runPrune(t *testing.T, args ...string) (error, string, string) {
	t.Helper()
	var out, errOut bytes.Buffer
	c := newWorktreesCmd()
	c.SetOut(&out)
	c.SetErr(&errOut)
	c.SetArgs(append([]string{"prune"}, args...))
	err := c.Execute()
	return err, out.String(), errOut.String()
}

// pruneLine finds the output line whose fields are want, the padding aside.
func pruneLine(out string, want ...string) bool {
	for _, l := range strings.Split(out, "\n") {
		if strings.Join(strings.Fields(l), " ") == strings.Join(want, " ") {
			return true
		}
	}
	return false
}

func exists(path string) bool {
	_, err := os.Lstat(path)
	return err == nil
}

func TestPruneDryRunRemovesNothingAndPrints(t *testing.T) {
	f := newPruneFixture(t)
	p1 := f.worktree(t, pruneAgent, "MC-1")
	p2 := f.worktree(t, pruneAgent, "MC-2")
	if err := os.WriteFile(filepath.Join(p2, "dirty.txt"), []byte("x"), 0o644); err != nil {
		t.Fatal(err)
	}
	f.released("MC-1", "pr_merged", time.Date(2026, 11, 20, 12, 0, 0, 0, time.UTC))
	f.released("MC-2", "done", time.Date(2026, 11, 20, 12, 0, 0, 0, time.UTC))

	err, out, _ := runPrune(t, "--dry-run")
	if err != nil {
		t.Fatalf("prune --dry-run: %v\n%s", err, out)
	}
	if !pruneLine(out, "would remove", "MC-1", "pull request merged 2026-11-20") {
		t.Errorf("output lacks the MC-1 line:\n%s", out)
	}
	if !pruneLine(out, "kept", "MC-2", "uncommitted changes") {
		t.Errorf("output lacks the MC-2 line:\n%s", out)
	}
	if !strings.Contains(out, "would remove 1 worktrees, keep 1\n") {
		t.Errorf("output lacks the total:\n%s", out)
	}
	if !exists(p1) || !exists(p2) {
		t.Error("a dry run removed a worktree")
	}
}

func TestPruneOlderThanReplacesRetention(t *testing.T) {
	f := newPruneFixture(t)
	path := f.worktree(t, pruneAgent, "MC-1")
	f.released("MC-1", "done", time.Now().Add(-2*24*time.Hour))

	err, out, _ := runPrune(t)
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out, "retention not reached") || !exists(path) {
		t.Fatalf("with the default retention: want kept, got\n%s", out)
	}

	err, out, _ = runPrune(t, "--older-than", "1d")
	if err != nil {
		t.Fatal(err)
	}
	if !strings.HasPrefix(out, "removed ") || !strings.Contains(out, "removed 1 worktrees, kept 0\n") || exists(path) {
		t.Errorf("with --older-than 1d: want removed, got\n%s", out)
	}
}

func TestPruneDefaultsWhenAutoOff(t *testing.T) {
	f := newPruneFixture(t)
	off := -1
	f.retention = &off
	path := f.worktree(t, pruneAgent, "MC-1")
	f.released("MC-1", "done", time.Now().Add(-3*24*time.Hour))

	err, out, _ := runPrune(t)
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out, "retention not reached") || !exists(path) {
		t.Errorf("want kept for 7 days, got\n%s", out)
	}
}

func TestPruneExitCodes(t *testing.T) {
	f := newPruneFixture(t)
	f.worktree(t, pruneAgent, "MC-1")

	err, _, _ := runPrune(t)
	if err != nil {
		t.Errorf("prune with a kept worktree = %v, want nil", err)
	}

	f.server.SetWorktrees(nil) // 404
	err, out, errOut := runPrune(t)
	if code, ok := exitStatus(err); !ok || code != 1 {
		t.Errorf("prune against a 404 = %v, want exit status 1", err)
	}
	if !strings.Contains(errOut, "megoocolab-runner worktrees:") || !strings.Contains(errOut, "HTTP 404") {
		t.Errorf("stderr = %q, want the server error", errOut)
	}
	if strings.Contains(out, "worktrees, ") {
		t.Errorf("stdout = %q, want no total after a server error", out)
	}
}

func TestPruneNamesUnknownAgents(t *testing.T) {
	f := newPruneFixture(t)
	f.worktree(t, pruneAgent, "MC-3")

	err, out, _ := runPrune(t)
	if err != nil {
		t.Fatal(err)
	}
	if !pruneLine(out, "kept", "a1b2…/MC-3", "unknown to the server") {
		t.Errorf("output lacks the unknown line:\n%s", out)
	}
}
