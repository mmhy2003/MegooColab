package worktree

import (
	"context"
	"fmt"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/mmhy2003/megoocolab/runner/internal/gitstate"
)

// objectID is a full commit id, SHA-1 or SHA-256.
var objectID = regexp.MustCompile(`^([0-9a-f]{40}|[0-9a-f]{64})$`)

// Prover tells whether a commit is safe: reachable after the worktree and its
// local task branches are gone. What origin has is asked once per repository,
// so one Prover serves one pass.
type Prover struct {
	FetchTimeout time.Duration

	mu      sync.Mutex
	origins map[string]*origin
}

// origin is what one repository's origin had when the pass first asked.
type origin struct {
	heads map[string]string // branch name → sha, from ls-remote
	ok    bool
}

func NewProver() *Prover {
	return &Prover{FetchTimeout: 2 * time.Minute, origins: map[string]*origin{}}
}

// Safe is "" when commit stays reachable once every local branch named
// ownPrefix+"*" is gone, else the reason: it is in another local branch, in
// or behind a merged pull request's head, or on a branch origin has now.
func (p *Prover) Safe(ctx context.Context, repo, commit, ownPrefix string, mergedHeads []string) string {
	if out, err := gitstate.Run(repo, "for-each-ref", "--contains", commit, "--format=%(refname:short)", "refs/heads/"); err == nil {
		for _, name := range strings.Fields(out) {
			if !strings.HasPrefix(name, ownPrefix) {
				return ""
			}
		}
	}
	for _, h := range mergedHeads {
		if !objectID.MatchString(h) {
			continue
		}
		if h == commit {
			return ""
		}
		if _, err := gitstate.Run(repo, "cat-file", "-e", h+"^{commit}"); err != nil {
			_, _ = gitstate.RunContext(ctx, p.FetchTimeout, repo, "fetch", "--no-tags", "origin", h)
		}
		if _, err := gitstate.Run(repo, "merge-base", "--is-ancestor", commit, h); err == nil {
			return ""
		}
	}
	o := p.origin(ctx, repo)
	if !o.ok {
		return KeepOriginUnreachable
	}
	out, err := gitstate.Run(repo, "for-each-ref", "--contains", commit, "--format=%(refname) %(objectname)", "refs/remotes/origin/")
	if err == nil {
		for _, line := range strings.Split(out, "\n") {
			ref, sha, _ := strings.Cut(strings.TrimSpace(line), " ")
			name, found := strings.CutPrefix(ref, "refs/remotes/origin/")
			if found && sha != "" && o.heads[name] == sha {
				return ""
			}
		}
	}
	out, err = gitstate.Run(repo, "rev-list", "--count", commit, "--not", "--remotes=origin")
	n, _ := strconv.Atoi(strings.TrimSpace(out))
	if err != nil || n == 0 {
		// a remote-tracking branch origin no longer has still holds them
		return "its commits are only on branches origin no longer has"
	}
	return fmt.Sprintf("%d commits are not on origin", n)
}

// origin asks repo's origin for its branches and fetches them, once per
// repository for the Prover's life.
func (p *Prover) origin(ctx context.Context, repo string) *origin {
	key := filepath.Clean(repo)
	p.mu.Lock()
	defer p.mu.Unlock()
	if o := p.origins[key]; o != nil {
		return o
	}
	o := &origin{heads: map[string]string{}}
	p.origins[key] = o
	out, err := gitstate.RunContext(ctx, p.FetchTimeout, repo, "ls-remote", "--heads", "origin")
	if err != nil {
		return o
	}
	for _, line := range strings.Split(out, "\n") {
		sha, ref, _ := strings.Cut(strings.TrimSpace(line), "\t")
		if name, found := strings.CutPrefix(ref, "refs/heads/"); found {
			o.heads[name] = sha
		}
	}
	if _, err := gitstate.RunContext(ctx, p.FetchTimeout, repo, "fetch", "--no-tags", "origin"); err != nil {
		return o
	}
	o.ok = true
	return o
}
