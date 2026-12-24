package jobs

import (
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/mmhy2003/megoocolab/runner/internal/protocol"
	"github.com/mmhy2003/megoocolab/runner/internal/testserver"
	"github.com/mmhy2003/megoocolab/runner/internal/worktree"
)

// passCounter stands in for the real pass: it counts the passes and, while block is open, holds each one.
type passCounter struct {
	mu    sync.Mutex
	n     int
	block chan struct{} // nil: passes return at once
}

func (p *passCounter) pass(ctx context.Context) {
	p.mu.Lock()
	p.n++
	block := p.block
	p.mu.Unlock()
	if block != nil {
		select {
		case <-block:
		case <-ctx.Done():
		}
	}
}

func (p *passCounter) count() int {
	p.mu.Lock()
	defer p.mu.Unlock()
	return p.n
}

// waitPasses waits until want passes have started, then a little longer to see that no more come.
func (p *passCounter) waitPasses(t *testing.T, want int) {
	t.Helper()
	for end := time.Now().Add(10 * time.Second); p.count() < want && time.Now().Before(end); {
		time.Sleep(10 * time.Millisecond)
	}
	time.Sleep(300 * time.Millisecond)
	if got := p.count(); got != want {
		t.Fatalf("passes = %d, want %d", got, want)
	}
}

func autoPasses(p *passCounter, on bool) func(*Manager) {
	return func(m *Manager) {
		m.WorktreesAuto = on
		m.PassWorktrees = p.pass
	}
}

func TestWelcomeStartsAPass(t *testing.T) {
	p := &passCounter{}
	e := newEnvWithCache(t, `[]`, 1, t.TempDir(), autoPasses(p, true))
	p.waitPasses(t, 1)

	e.welcome(1) // the same connection again, as after config_changed
	p.waitPasses(t, 1)

	drop(e)
	accept(e)
	e.welcome(1)
	p.waitPasses(t, 2)
}

func TestWorktreesCheckStartsAPass(t *testing.T) {
	p := &passCounter{}
	e := newEnvWithCache(t, `[]`, 1, t.TempDir(), autoPasses(p, true))
	p.waitPasses(t, 1)

	if err := e.srv.Send(protocol.WorktreesCheck{Type: protocol.TypeWorktreesCheck}); err != nil {
		t.Fatal(err)
	}
	p.waitPasses(t, 2)
}

func TestChecksDuringAPassCauseExactlyOneMore(t *testing.T) {
	p := &passCounter{block: make(chan struct{})}
	e := newEnvWithCache(t, `[]`, 1, t.TempDir(), autoPasses(p, true))
	p.waitPasses(t, 1) // held open

	raw, _ := json.Marshal(protocol.WorktreesCheck{Type: protocol.TypeWorktreesCheck})
	for range 3 {
		e.mgr.Dispatch(context.Background(), protocol.Envelope{Type: protocol.TypeWorktreesCheck, Raw: raw, Conn: 1})
	}
	p.waitPasses(t, 1) // passes never overlap

	p.mu.Lock()
	close(p.block)
	p.block = nil
	p.mu.Unlock()
	p.waitPasses(t, 2)
}

func TestNoAutomaticPassWhenOff(t *testing.T) {
	p := &passCounter{}
	e := newEnvWithCache(t, `[]`, 1, t.TempDir(), autoPasses(p, false))
	if err := e.srv.Send(protocol.WorktreesCheck{Type: protocol.TypeWorktreesCheck}); err != nil {
		t.Fatal(err)
	}
	p.waitPasses(t, 0)
}

func gitIn(t *testing.T, dir string, args ...string) {
	t.Helper()
	cmd := exec.Command("git", append([]string{"-C", dir}, args...)...)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("git %v: %v\n%s", args, err, out)
	}
}

func TestPassLogsRemovalsAndChangedReasonsOnce(t *testing.T) {
	repo, cache := gitRepo(t), t.TempDir()
	origin := filepath.Join(t.TempDir(), "origin.git")
	gitIn(t, repo, "init", "-q", "--bare", origin)
	gitIn(t, repo, "remote", "add", "origin", origin)
	gitIn(t, repo, "push", "-q", "origin", "HEAD:refs/heads/main")
	ctx := context.Background()

	// MEG-1 holds an uncommitted file; MEG-2's branch is pushed, so it can go.
	dirty, _, _, err := worktree.EnsureFrom(ctx, nil, repo, cache, "agent-1", "MEG-1", "t", "", nil)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dirty, "wip.txt"), []byte("wip"), 0o644); err != nil {
		t.Fatal(err)
	}
	clean, branch, _, err := worktree.EnsureFrom(ctx, nil, repo, cache, "agent-1", "MEG-2", "t", "", nil)
	if err != nil {
		t.Fatal(err)
	}
	gitIn(t, clean, "push", "-q", "origin", branch)

	var mu sync.Mutex
	answers := map[string]map[string]any{
		"MEG-1": {"state": "needed"},
		"MEG-2": {"state": "released", "reason": "pr_merged", "released_at": "2026-11-20T10:00:00Z"},
	}
	answer := func(key string, a map[string]any) { mu.Lock(); answers[key] = a; mu.Unlock() }
	srv := testserver.New(t, token)
	serve := func(items []map[string]string) []map[string]any {
		mu.Lock()
		defer mu.Unlock()
		var out []map[string]any
		for _, it := range items {
			a := map[string]any{"agent_id": it["agent_id"], "key": it["key"]}
			for k, v := range answers[it["key"]] {
				a[k] = v
			}
			out = append(out, a)
		}
		return out
	}
	srv.SetWorktrees(serve)

	log := &lockedBuffer{}
	m := New(func(any) error { return nil }, cache)
	m.ServerURL, m.Token, m.Log = srv.URL(), token, log
	m.WorktreeRetention = 0

	m.PassWorktrees(ctx)
	m.PassWorktrees(ctx)
	answer("MEG-1", map[string]any{"state": "released", "reason": "done"})
	m.PassWorktrees(ctx)
	m.PassWorktrees(ctx)
	srv.SetWorktrees(nil) // the server answers 404
	m.PassWorktrees(ctx)
	m.PassWorktrees(ctx)

	lines := strings.Split(strings.TrimSpace(log.String()), "\n")
	var got []string
	for _, l := range lines {
		if strings.HasPrefix(l, "worktrees: ") {
			got = append(got, l)
		}
	}
	day := time.Date(2026, 11, 20, 10, 0, 0, 0, time.UTC).Local().Format("2006-01-02")
	want := []string{
		"worktrees: kept agent-1/MEG-1: still needed",
		"worktrees: removed agent-1/MEG-2 (pull request merged " + day + ")",
		"worktrees: kept agent-1/MEG-1: uncommitted changes",
	}
	if len(got) != len(want)+1 {
		t.Fatalf("log lines =\n%s\nwant %d of them", strings.Join(got, "\n"), len(want)+1)
	}
	for i, w := range want {
		if !strings.HasPrefix(got[i], w) {
			t.Errorf("line %d = %q, want %q", i, got[i], w)
		}
	}
	if !strings.HasPrefix(got[3], "worktrees: could not ask the server") {
		t.Errorf("line 3 = %q, want the server error", got[3])
	}
	if _, err := os.Stat(clean); !os.IsNotExist(err) {
		t.Error("the released worktree is still there")
	}
	if _, err := os.Stat(dirty); err != nil {
		t.Error("the dirty worktree is gone")
	}
}
