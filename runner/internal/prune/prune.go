package prune

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/mmhy2003/megoocolab/runner/internal/services"
	"github.com/mmhy2003/megoocolab/runner/internal/startbranch"
	"github.com/mmhy2003/megoocolab/runner/internal/worktree"
)

// Options configures one pass.
type Options struct {
	CacheRoot        string
	ServerURL, Token string
	HTTPClient       *http.Client // nil: 60 s timeout
	Retention        time.Duration
	DryRun           bool
	Now              func() time.Time // nil: time.Now
	Log              io.Writer        // git and Docker details; nil: io.Discard
	OnResult         func(Result)     // called once per entry, as soon as it is decided
}

// Result is what a pass did with one worktree. Removed with DryRun means it would have been removed. Why is the
// release when removed, else the reason it was kept.
type Result struct {
	Entry   worktree.Entry
	Removed bool
	Why     string
}

// servicesTimeout bounds the removal of a worktree's leftover service sets.
const servicesTimeout = 2 * time.Minute

// KeepUnknown is the Why of a worktree the server does not know, or does not say is this user's.
const KeepUnknown = "unknown to the server"

// whyInterrupted is the Why of a removal that an earlier pass started and this one finished.
const whyInterrupted = "an interrupted removal"

// Pass is one round: list the worktrees, ask the server about them, and remove each released one whose retention
// has passed and that passes the removal check. A removal an earlier pass left half done is finished first,
// without asking. The error wraps ErrServer when the server could not be asked; nothing is removed then but
// those interrupted removals.
func Pass(ctx context.Context, o Options) ([]Result, error) {
	if o.Now == nil {
		o.Now = time.Now
	}
	if o.Log == nil {
		o.Log = io.Discard
	}
	if o.HTTPClient == nil {
		o.HTTPClient = &http.Client{Timeout: 60 * time.Second}
	}
	entries, err := worktree.List(o.CacheRoot)
	if err != nil {
		return nil, err
	}
	p := &pass{o: o, prover: worktree.NewProver()}

	var rest []worktree.Entry
	for _, e := range entries {
		if _, ok := worktree.RemovingMark(e.Path); !ok {
			rest = append(rest, e)
			continue
		}
		if !p.interrupted(ctx, e) {
			rest = append(rest, e) // a run cleared the mark meanwhile: an ordinary worktree
		}
	}
	if len(rest) == 0 {
		return p.results, nil
	}

	items := make([]Item, len(rest))
	for i, e := range rest {
		items[i] = Item{AgentID: e.AgentID, Key: e.Key}
	}
	answers, err := Ask(ctx, o.HTTPClient, o.ServerURL, o.Token, items)
	if err != nil {
		return p.results, err
	}
	for i, e := range rest {
		if err := ctx.Err(); err != nil {
			return p.results, err
		}
		p.judge(ctx, e, answers[i])
	}
	return p.results, nil
}

type pass struct {
	o       Options
	prover  *worktree.Prover
	results []Result
}

func (p *pass) decide(e worktree.Entry, removed bool, why string) {
	r := Result{Entry: e, Removed: removed, Why: why}
	p.results = append(p.results, r)
	if p.o.OnResult != nil {
		p.o.OnResult(r)
	}
}

// interrupted finishes a removal an earlier pass marked and did not finish. It is false when the mark is gone
// once the lock is held, so the worktree is judged like any other.
func (p *pass) interrupted(ctx context.Context, e worktree.Entry) bool {
	u, err := worktree.TryUse(e.Path, time.Now())
	if err != nil {
		p.decide(e, false, keepWhy(err))
		return true
	}
	repo, ok := u.Removing()
	if !ok {
		if u.Created() {
			_ = u.Delete()
		} else {
			u.Release(false)
		}
		return false
	}
	if p.o.DryRun {
		u.Release(false)
		p.decide(e, true, whyInterrupted)
		return true
	}
	if why := p.finish(ctx, u, e, repo, nil); why != "" {
		p.decide(e, false, why)
		return true
	}
	p.decide(e, true, whyInterrupted)
	return true
}

// judge applies the server's answer, the retention and the removal check to one worktree, and removes it.
func (p *pass) judge(ctx context.Context, e worktree.Entry, a Answer) {
	switch a.State {
	case "needed":
		p.decide(e, false, "still needed")
		return
	case "released":
	default:
		p.decide(e, false, KeepUnknown)
		return
	}
	last := worktree.LastRun(e.Path)
	from := last
	if a.ReleasedAt != nil && a.ReleasedAt.After(from) {
		from = *a.ReleasedAt
	}
	if p.o.Retention > 0 && p.o.Now().Sub(from) < p.o.Retention {
		p.decide(e, false, "retention not reached (removable from "+from.Add(p.o.Retention).Local().Format("2006-01-02")+")")
		return
	}

	u, err := worktree.TryUse(e.Path, last)
	if err != nil {
		p.decide(e, false, keepWhy(err))
		return
	}
	repo, why := worktree.Check(ctx, e.Path, e.Key, p.prover, a.MergedHeads)
	if why != "" || p.o.DryRun {
		if p.o.DryRun && u.Created() {
			_ = u.Delete() // a dry run leaves the disk as it found it
		} else {
			u.Release(false)
		}
		if why != "" {
			p.decide(e, false, why)
		} else {
			p.decide(e, true, released(a))
		}
		return
	}
	if why := p.finish(ctx, u, e, repo, a.MergedHeads); why != "" {
		p.decide(e, false, why)
		return
	}
	p.decide(e, true, released(a))
}

// finish removes the worktree whose use lock u holds: its service sets, its folder, its safe branches and their
// branch-starts records, then the lock file and the agent's folder when empty. The worktree is marked first, so a
// removal that stops part-way is finished by the next pass. mergedHeads are the server's merged pull request heads,
// which make a branch tip safe as they made the worktree's HEAD safe. It gives "" when done, else why it was kept.
func (p *pass) finish(ctx context.Context, u *worktree.Use, e worktree.Entry, repo string, mergedHeads []string) string {
	if repo == "" {
		u.Release(false)
		return "could not remove: no repository in its removing mark"
	}
	if err := u.MarkRemoving(repo); err != nil {
		u.Release(false)
		return "could not remove: " + err.Error()
	}
	sctx, cancel := context.WithTimeout(ctx, servicesTimeout)
	err := services.CleanWorktree(sctx, filepath.Join(p.o.CacheRoot, "services"), e.Path)
	cancel()
	if err != nil {
		fmt.Fprintf(p.o.Log, "worktrees: %s/%s: service sets: %v\n", e.AgentID, e.Key, err)
	}
	deleted, err := worktree.Remove(ctx, repo, e.Path, e.Key, p.o.CacheRoot, p.prover, mergedHeads, p.o.Log)
	if err != nil {
		u.Release(false)
		return "could not remove: " + strings.TrimPrefix(err.Error(), "could not remove: ")
	}
	for _, b := range deleted {
		if err := startbranch.Forget(filepath.Join(p.o.CacheRoot, "branch-starts"), repo, b); err != nil {
			fmt.Fprintf(p.o.Log, "worktrees: %s/%s: branch-starts record of %s: %v\n", e.AgentID, e.Key, b, err)
		}
	}
	if err := u.Delete(); err != nil {
		fmt.Fprintf(p.o.Log, "worktrees: %s/%s: lock file: %v\n", e.AgentID, e.Key, err)
	}
	_ = os.Remove(filepath.Dir(e.Path)) // only when empty
	return ""
}

func keepWhy(err error) string {
	if errors.Is(err, worktree.ErrInUse) {
		return worktree.ErrInUse.Error()
	}
	return err.Error()
}

// released words the server's release for a removed worktree.
func released(a Answer) string {
	what := map[string]string{
		"pr_merged": "pull request merged",
		"pr_closed": "pull request closed",
	}[a.Reason]
	if what == "" {
		what = a.Reason
	}
	if what == "" {
		what = "released"
	}
	if a.ReleasedAt == nil {
		return what
	}
	return what + " " + a.ReleasedAt.Local().Format("2006-01-02")
}
