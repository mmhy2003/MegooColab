package jobs

import (
	"context"
	"fmt"
	"time"

	"github.com/mmhy2003/megoocolab/runner/internal/prune"
)

// worktreesEvery is how often the runner makes a pass over its worktrees with no word from the server.
const worktreesEvery = 24 * time.Hour

// kickWorktrees asks for a pass. A pass already asked for and not yet begun covers this one.
func (m *Manager) kickWorktrees() {
	select {
	case m.wtKick <- struct{}{}:
	default:
	}
}

// sweepWorktrees makes a pass on each kick and every worktreesEvery until ctx ends. It is one goroutine, so passes
// never overlap.
func (m *Manager) sweepWorktrees(ctx context.Context) {
	ticker := time.NewTicker(worktreesEvery)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-m.wtKick:
		case <-ticker.C:
		}
		m.PassWorktrees(ctx)
	}
}

// passWorktrees removes the released worktrees past their retention, and logs each removal, each kept reason that
// changed since the last pass and each new server error.
func (m *Manager) passWorktrees(ctx context.Context) {
	_, err := prune.Pass(ctx, prune.Options{
		CacheRoot: m.cacheRoot, ServerURL: m.ServerURL, Token: m.Token, HTTPClient: m.HTTPClient,
		Retention: m.WorktreeRetention, Log: m.Log,
		OnResult: func(r prune.Result) {
			name := r.Entry.AgentID + "/" + r.Entry.Key
			m.mu.Lock()
			same := !r.Removed && m.keptWhy[r.Entry.Path] == r.Why
			if r.Removed {
				delete(m.keptWhy, r.Entry.Path)
			} else {
				m.keptWhy[r.Entry.Path] = r.Why
			}
			m.mu.Unlock()
			switch {
			case r.Removed:
				fmt.Fprintf(m.Log, "worktrees: removed %s (%s)\n", name, r.Why)
			case !same:
				fmt.Fprintf(m.Log, "worktrees: kept %s: %s\n", name, r.Why)
			}
		},
	})
	text := ""
	if err != nil && ctx.Err() == nil {
		text = err.Error()
	}
	m.mu.Lock()
	same := m.wtErr == text
	m.wtErr = text
	m.mu.Unlock()
	if text != "" && !same {
		fmt.Fprintf(m.Log, "worktrees: %s\n", text)
	}
}
