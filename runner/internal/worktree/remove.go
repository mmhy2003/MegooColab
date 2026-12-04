package worktree

import (
	"context"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
)

// Remove removes the worktree at path of task key, then deletes each local branch megoo/<key>-* that no worktree
// needs and whose tip is safe (by Prover.Safe, with the server's merged pull request heads). A branch stays while some worktree has it checked out, and every branch stays while
// another worktree of the key is left under Root(cacheRoot). deleted lists the branches it deleted; a branch it kept
// is written to logw with the reason. The error says the folder could not be removed.
func Remove(ctx context.Context, repo, path, key, cacheRoot string, p *Prover, mergedHeads []string, logw io.Writer) (deleted []string, err error) {
	if logw == nil {
		logw = io.Discard
	}
	discard(repo, path, logw)
	if _, err := os.Lstat(path); err == nil {
		return nil, fmt.Errorf("could not remove: %s is still there", path)
	}
	prefix := "megoo/" + key + "-"
	// for-each-ref matches a plain pattern on whole path components only, so megoo/<key>- needs the glob
	out, err := git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/"+prefix+"*")
	if err != nil {
		return nil, err
	}
	checkedOut, sibling, err := worktreeUse(repo, path, key, cacheRoot)
	if err != nil {
		return nil, err
	}
	if sibling {
		return nil, nil
	}
	for _, b := range strings.Fields(out) {
		if !strings.HasPrefix(b, prefix) || checkedOut[b] {
			continue
		}
		tip, err := git(repo, "rev-parse", "refs/heads/"+b)
		if err != nil {
			fmt.Fprintf(logw, "worktree: kept branch %s: %v\n", b, err)
			continue
		}
		if why := p.Safe(ctx, repo, tip, prefix, mergedHeads); why != "" {
			fmt.Fprintf(logw, "worktree: kept branch %s: %s\n", b, why)
			continue
		}
		if _, err := git(repo, "branch", "-D", b); err != nil {
			fmt.Fprintf(logw, "worktree: kept branch %s: %v\n", b, err)
			continue
		}
		deleted = append(deleted, b)
	}
	return deleted, nil
}

// worktreeUse reads `git worktree list --porcelain` of repo: the branches checked out, and whether a worktree other
// than path lies under Root(cacheRoot) with base name key (another agent's worktree of the same task).
func worktreeUse(repo, path, key, cacheRoot string) (checkedOut map[string]bool, sibling bool, err error) {
	out, err := git(repo, "worktree", "list", "--porcelain")
	if err != nil {
		return nil, false, err
	}
	checkedOut = map[string]bool{}
	// git and cacheRoot can spell one folder differently (on Windows: 8.3 short names, drive case, slashes), so the
	// root is matched by file identity rather than by its path
	root, rootErr := os.Stat(Root(cacheRoot)) // no root, no other worktree under it
	self := canon(path)
	for _, block := range strings.Split(strings.ReplaceAll(out, "\r\n", "\n"), "\n\n") {
		lines := strings.Split(strings.TrimSpace(block), "\n")
		p, ok := strings.CutPrefix(lines[0], "worktree ")
		if !ok {
			continue
		}
		for _, l := range lines[1:] {
			if b, ok := strings.CutPrefix(strings.TrimSpace(l), "branch refs/heads/"); ok {
				checkedOut[b] = true
			}
		}
		if p = filepath.Clean(filepath.FromSlash(p)); canon(p) == self || filepath.Base(p) != key {
			continue
		}
		// a worktree of the runner is <root>/<agent>/<key>
		if fi, e := os.Stat(filepath.Dir(filepath.Dir(p))); e == nil && rootErr == nil && os.SameFile(fi, root) {
			sibling = true
		}
	}
	return checkedOut, sibling, nil
}
