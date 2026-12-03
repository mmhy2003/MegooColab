// Package gitstate reads a worktree's git state for run_start/run_finished and
// writes MegooColab's files into it: the read-only .megoocolab/ context files
// and the design/plan documents that are committed before the agent starts.
//
// Every path the server sends is validated here again with the same rules as
// backend/app/runner/protocol.py (check_relative_path), so a compromised server
// cannot make the runner write outside the two allowed directories.
package gitstate

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/mmhy2003/megoocolab/runner/internal/protocol"
)

const (
	// FilesPrefix is where MegooColab's read-only context files live.
	FilesPrefix = ".megoocolab/"
	// RepoFilesPrefix is where committed design and plan documents live.
	RepoFilesPrefix = "docs/superpowers/"
	// MaxFilesBytes bounds the total content of one file set.
	MaxFilesBytes = 2 * 1024 * 1024
	// MaxBranchRunes is the longest branch name sent to the server.
	MaxBranchRunes = 200

	excludeLine = "/.megoocolab/"
)

var (
	component = regexp.MustCompile(`^[A-Za-z0-9._-]+$`)
	headRe    = regexp.MustCompile(`^(?:[0-9a-f]{40}|[0-9a-f]{64})$`)
	reserved  = map[string]bool{"CON": true, "PRN": true, "AUX": true, "NUL": true}
)

func init() {
	for i := 1; i <= 9; i++ {
		reserved[fmt.Sprintf("COM%d", i)] = true
		reserved[fmt.Sprintf("LPT%d", i)] = true
	}
}

func safeComponent(c string) bool {
	if c == "." || c == ".." || strings.HasSuffix(c, ".") {
		return false
	}
	return !reserved[strings.ToUpper(strings.SplitN(c, ".", 2)[0])]
}

// CheckPath reports whether p is a normalised relative path strictly below
// prefix whose components are all safe on every platform.
func CheckPath(p, prefix string) error {
	if strings.ContainsAny(p, "\\\x00:") || strings.HasPrefix(p, "/") || !strings.HasPrefix(p, prefix) ||
		len(p) == len(prefix) || path.Clean(p) != p {
		return fmt.Errorf("path not allowed: %q", p)
	}
	for _, c := range strings.Split(p, "/") {
		if !component.MatchString(c) || !safeComponent(c) {
			return fmt.Errorf("path not allowed: %q", p)
		}
	}
	return nil
}

func checkFiles(files []protocol.File, prefix string) error {
	total := 0
	for _, f := range files {
		if err := CheckPath(f.Path, prefix); err != nil {
			return err
		}
		total += len(f.Content)
	}
	if total > MaxFilesBytes {
		return fmt.Errorf("files exceed %d bytes", MaxFilesBytes)
	}
	return nil
}

var (
	gitBin  = "git"
	timeout = 30 * time.Second // per git call; a var so tests can shorten it

	hooksMu  sync.Mutex
	hooksDir string
)

// SetHooksDir sets the empty directory every runner git call uses as
// core.hooksPath (e.g. <cacheRoot>/empty-hooks); it is created on demand.
func SetHooksDir(dir string) {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return
	}
	hooksMu.Lock()
	hooksDir = dir
	hooksMu.Unlock()
}

func emptyHooksDir() string {
	hooksMu.Lock()
	defer hooksMu.Unlock()
	if hooksDir == "" || !isDir(hooksDir) {
		if d, err := os.MkdirTemp("", "megoocolab-empty-hooks-"); err == nil {
			hooksDir = d
		}
	}
	return hooksDir
}

func isDir(p string) bool { fi, err := os.Stat(p); return err == nil && fi.IsDir() }

// HardenedArgs are the git options every runner git call starts with. A
// worktree's config is writable by the agent, and these keep it from making
// git run code (hooks, fsmonitor) or from changing what we read.
func HardenedArgs() []string {
	return []string{
		"-c", "core.quotepath=off",
		"-c", "core.hooksPath=" + emptyHooksDir(),
		"-c", "core.fsmonitor=false",
		"-c", "core.untrackedCache=false",
		// the worktree's config is the agent's: keep it from loosening the stat
		// comparison that decides whether git re-reads a file
		"-c", "core.checkStat=default",
		"-c", "core.trustctime=true",
	}
}

// OverrideForTest swaps the git binary and the per-call timeout; the returned
// function restores them. For tests of callers that need a hanging git.
func OverrideForTest(bin string, d time.Duration) (restore func()) {
	oldBin, oldTimeout := gitBin, timeout
	gitBin, timeout = bin, d
	return func() { gitBin, timeout = oldBin, oldTimeout }
}

// Run runs git in dir with the hardened options and the default timeout,
// returning its stdout. Every runner git call goes through it or RunContext.
func Run(dir string, args ...string) (string, error) { return git(dir, args...) }

// RunContext is Run for a call that may legitimately outlast the default
// timeout (git worktree add): it gives up after d, or as soon as ctx is
// cancelled.
func RunContext(ctx context.Context, d time.Duration, dir string, args ...string) (string, error) {
	return gitCtx(ctx, d, dir, args...)
}

// git runs git in dir with the default timeout.
func git(dir string, args ...string) (string, error) {
	return gitCtx(context.Background(), timeout, dir, args...)
}

func gitCtx(parent context.Context, d time.Duration, dir string, args ...string) (string, error) {
	return gitIn(parent, d, dir, "", nil, args...)
}

// gitIn is gitCtx with stdin and extra environment.
func gitIn(parent context.Context, d time.Duration, dir, stdin string, env []string, args ...string) (string, error) {
	ctx, cancel := context.WithTimeout(parent, d)
	defer cancel()
	full := append(append([]string{"-C", dir}, HardenedArgs()...), args...)
	cmd := exec.CommandContext(ctx, gitBin, full...)
	cmd.Env = append(append(os.Environ(), env...), "GIT_OPTIONAL_LOCKS=0", "GIT_TERMINAL_PROMPT=0",
		"GIT_NO_REPLACE_OBJECTS=1", // git replace could make an old HEAD read as new content
		"LC_ALL=C")                 // untranslated messages; worktree add writes its "initializing" lock in English
	killTreeOnCancel(cmd)
	cmd.WaitDelay = time.Second // a grandchild holding a pipe cannot block forever
	var out, errb bytes.Buffer
	cmd.Stdout, cmd.Stderr = &out, &errb
	if stdin != "" {
		cmd.Stdin = strings.NewReader(stdin)
	}
	if err := cmd.Run(); err != nil {
		switch {
		case parent.Err() != nil:
			return out.String(), fmt.Errorf("git %s: cancelled: %w", verb(args), parent.Err())
		case ctx.Err() != nil:
			return out.String(), fmt.Errorf("git %s: timed out after %v", verb(args), d)
		}
		return out.String(), fmt.Errorf("git %s: %w: %s", verb(args), err, strings.TrimSpace(errb.String()))
	}
	return out.String(), nil
}

// verb is the git subcommand in args, for error messages: the first argument
// that is not an option.
func verb(args []string) string {
	for i := 0; i < len(args); i++ {
		switch a := args[i]; {
		case a == "-c" || a == "-C":
			i++ // its value
		case !strings.HasPrefix(a, "-"):
			return a
		}
	}
	return ""
}

// Read returns the worktree's HEAD, branch and whether it has changes outside
// .megoocolab/. Head is nil when the repository has no commits. An error means
// the state is unknown; callers must not send a guess. Capture adds the checks
// that need a baseline.
func Read(dir string) (protocol.GitState, error) {
	st, _, err := read(dir)
	return st, err
}

// read is Read that also returns the raw `status --porcelain -z` output.
func read(dir string) (protocol.GitState, string, error) {
	var st protocol.GitState
	if _, err := wgit(dir, "rev-parse", "--git-dir"); err != nil {
		return st, "", err
	}
	if out, err := wgit(dir, "rev-parse", "--verify", "-q", "HEAD"); err == nil {
		h := strings.TrimSpace(out)
		if !headRe.MatchString(h) {
			return st, "", fmt.Errorf("unexpected HEAD %q", h)
		}
		st.Head = &h
		br, err := wgit(dir, "rev-parse", "--abbrev-ref", "HEAD")
		if err != nil {
			return st, "", err
		}
		b := truncateRunes(strings.TrimSpace(br), MaxBranchRunes)
		st.Branch = &b
	} else if br, err := wgit(dir, "symbolic-ref", "--short", "-q", "HEAD"); err == nil && strings.TrimSpace(br) != "" {
		b := truncateRunes(strings.TrimSpace(br), MaxBranchRunes) // unborn branch
		st.Branch = &b
	}
	out, err := wgitNoFilters(dir, "status", "--porcelain", "-z", "--untracked-files=all")
	if err != nil {
		return st, "", err
	}
	st.Dirty = len(statusEntries(out)) > 0
	return st, out, nil
}

// flaggedSet lists the tracked files tagged S (skip-worktree) or with a
// lowercase tag (assume-unchanged) in `ls-files -v -z` output, tag included,
// sorted. Those flags hide edits from status, so a run that changes the set is
// dirty; flags that were already there (a sparse checkout) are not.
func flaggedSet(out string) string {
	var set []string
	for _, e := range strings.Split(out, "\x00") {
		if len(e) >= 2 && (e[0] == 'S' || (e[0] >= 'a' && e[0] <= 'z')) {
			set = append(set, e)
		}
	}
	sort.Strings(set)
	return strings.Join(set, "\x00")
}

// Snapshot is a Read plus what Read alone cannot tell: the working state's
// fingerprint, so that edits an earlier run left behind are not taken for this
// run's, and the untracked-but-ignored files, the flagged files and the run's
// own stash entries, which a run can use to hide its changes from status. The
// stash stack is shared by every worktree, so only the entries made on this
// task's branches count (see ownStash).
type Snapshot struct {
	State   protocol.GitState
	working string
	ignored string
	flagged string
	stash   string
	// branchRef is the ref HEAD points at ("" when detached): a run can commit
	// and then detach HEAD or switch branch. hidden hashes the git files that
	// decide what status shows, the shared config without other branches'
	// branch.<name>.* keys (see hiddenGitFiles).
	branchRef string
	hidden    string
	// prefix and tips: the branches under refs/heads/<prefix> and their tips.
	prefix string
	tips   map[string]string
}

// Capture reads a Snapshot.
func Capture(dir string) (Snapshot, error) { return CapturePrefixed(dir, "") }

// CapturePrefixed is Capture that also records the tips of the local branches
// whose names start with prefix (e.g. "megoo/MEG-5-"), so that After can tell
// when one of them was created, deleted or moved.
func CapturePrefixed(dir, prefix string) (Snapshot, error) {
	st, status, err := read(dir)
	if err != nil {
		return Snapshot{}, err
	}
	working, err := fingerprint(dir, statusEntries(status))
	if err != nil {
		return Snapshot{}, err
	}
	// --directory: the ignored set is compared at directory granularity on
	// purpose, so huge ignored trees (node_modules, build output) stay cheap. A
	// new file inside an already-ignored directory is therefore not noticed.
	out, err := wgit(dir, "ls-files", "-o", "-i", "--exclude-standard", "--directory", "-z")
	if err != nil {
		return Snapshot{}, err
	}
	var ign []string
	for _, p := range strings.Split(out, "\x00") {
		if p != "" && !strings.HasPrefix(p, FilesPrefix) {
			ign = append(ign, p)
		}
	}
	sort.Strings(ign)
	lv, err := wgit(dir, "ls-files", "-v", "-z")
	if err != nil {
		return Snapshot{}, err
	}
	ref, err := branchRef(dir)
	if err != nil {
		return Snapshot{}, err
	}
	own := ownBranch(prefix, ref)
	stash, err := ownStash(dir, own)
	if err != nil {
		return Snapshot{}, err
	}
	hidden, err := hiddenGitFiles(dir, own)
	if err != nil {
		return Snapshot{}, err
	}
	tips, err := branchTips(dir, prefix)
	if err != nil {
		return Snapshot{}, err
	}
	return Snapshot{State: st, working: working, ignored: strings.Join(ign, "\x00"), flagged: flaggedSet(lv), stash: stash,
		branchRef: ref, hidden: hidden, prefix: prefix, tips: tips}, nil
}

// CaptureAfter is the git_after for a run that ended, and the one place that
// fails closed: when the after snapshot cannot be taken (git timeout or error)
// but a before snapshot exists, the returned state is still usable and has
// Dirty true, with head and branch from Read when that works and nil otherwise;
// the error is returned as well, for the run log. Without a before snapshot
// nothing is claimed: the error comes back with a zero state and the caller
// omits git_after.
func CaptureAfter(dir string, before *Snapshot) (protocol.GitState, error) {
	prefix := ""
	if before != nil {
		prefix = before.prefix
	}
	snap, err := CapturePrefixed(dir, prefix)
	if err == nil {
		return After(before, snap), nil
	}
	if before == nil {
		return protocol.GitState{}, err
	}
	st := protocol.GitState{Dirty: true}
	if plain, rerr := Read(dir); rerr == nil {
		st.Head, st.Branch = plain.Head, plain.Branch
	}
	return st, err
}

// ownStash lists the stash entries made on one of this task's branches (see
// ownBranch): the commit ids of the entries whose reflog subject is git's
// "WIP on <name>: " or "On <name>: ", newest first. git 2.34 writes only the
// part of the branch name after its last "/" there, and newer git may write the
// full name, so an entry counts when <name> is one of this task's branches or
// when a local branch with that last part is. The stash stack is shared
// by every worktree of the repository, so another task's entries, or the
// developer's, are left out. No stash is not an error; a timeout or any other
// failure is.
func ownStash(dir string, own func(string) bool) (string, error) {
	out, err := wgit(dir, "stash", "list", "--format=%H %gs")
	if err != nil || strings.TrimSpace(out) == "" {
		return "", err
	}
	refs, err := wgit(dir, "for-each-ref", "--format=%(refname)", "refs/heads/")
	if err != nil {
		return "", err
	}
	owned := map[string]bool{} // last part of a branch name -> one of this task's branches has it
	for _, l := range strings.Split(refs, "\n") {
		if name, ok := strings.CutPrefix(strings.TrimSpace(l), "refs/heads/"); ok && own(name) {
			owned[name[strings.LastIndex(name, "/")+1:]] = true
		}
	}
	var ids []string
	for _, l := range strings.Split(out, "\n") {
		id, subject, ok := strings.Cut(strings.TrimSpace(l), " ")
		if !ok {
			continue
		}
		rest, ok := strings.CutPrefix(subject, "WIP on ")
		if !ok {
			rest, ok = strings.CutPrefix(subject, "On ")
		}
		// a branch name cannot hold ":"
		if name, _, found := strings.Cut(rest, ":"); ok && found && (own(name) || owned[name]) {
			ids = append(ids, id)
		}
	}
	return strings.Join(ids, "\n"), nil
}

func exitIsOne(err error) bool {
	var ee *exec.ExitError
	return errors.As(err, &ee) && ee.ExitCode() == 1
}

// After is the state to report once a run ended. With a baseline, dirty means
// the run changed something since before: the working state (an edit, or a
// new, deleted or staged file), the set of ignored files, of skip-worktree or
// assume-unchanged files, the run's own stash entries (the stack is shared, so
// other branches' entries aside), the branch HEAD is on, or the git config
// (other branches' branch.<name>.* keys aside, which other tasks write),
// attributes and exclude files. Edits that were already there, left by
// an earlier run, do not count. With no baseline only after's own state is
// known. Uncommitted is after's own state either way: what status shows.
func After(before *Snapshot, after Snapshot) protocol.GitState {
	st := after.State
	uncommitted := after.State.Dirty // Read's own: status shows changes, .megoocolab/ aside
	st.Uncommitted = &uncommitted
	if before != nil {
		st.Dirty = before.working != after.working || before.ignored != after.ignored ||
			before.flagged != after.flagged || before.stash != after.stash ||
			// A read-only run starts on its task branch (the manager checks), so a
			// commit followed by a detach or a switch changes the ref. A tip moved
			// under an unchanged ref is a head change, which the server sees.
			before.branchRef != after.branchRef || before.hidden != after.hidden || otherTipsMoved(before, after)
	}
	return st
}

// otherTipsMoved reports whether a branch of the task, other than the one HEAD
// is on now (its move is a head change the server sees), was created, deleted
// or moved.
func otherTipsMoved(before *Snapshot, after Snapshot) bool {
	for ref, tip := range before.tips {
		if ref != after.branchRef && after.tips[ref] != tip {
			return true
		}
	}
	for ref := range after.tips {
		if _, ok := before.tips[ref]; !ok && ref != after.branchRef {
			return true
		}
	}
	return false
}

func truncateRunes(s string, n int) string {
	if r := []rune(s); len(r) > n {
		return string(r[:n])
	}
	return s
}

// statusEntry is one `status --porcelain -z` entry: raw is the whole entry
// (with a rename's or copy's original path appended), path its current path.
type statusEntry struct {
	raw, path string
}

// statusEntries parses `status --porcelain -z`: "XY path" entries, where a
// rename or copy is followed by one more entry holding the original path.
// Entries only about .megoocolab/ are left out.
func statusEntries(out string) []statusEntry {
	var res []statusEntry
	entries := strings.Split(out, "\x00")
	for i := 0; i < len(entries); i++ {
		e := entries[i]
		if len(e) < 4 {
			continue
		}
		raw, paths := e, []string{e[3:]}
		if e[0] == 'R' || e[0] == 'C' || e[1] == 'R' || e[1] == 'C' {
			if i+1 < len(entries) {
				paths = append(paths, entries[i+1])
				raw += "\x00" + entries[i+1]
			}
			i++
		}
		for _, p := range paths {
			if !strings.HasPrefix(p, FilesPrefix) {
				res = append(res, statusEntry{raw: raw, path: e[3:]})
				break
			}
		}
	}
	return res
}

// isLink reports a symlink or a Windows junction/mount point.
func isLink(fi os.FileInfo) bool { return fi.Mode()&(os.ModeSymlink|os.ModeIrregular) != 0 }

// resolve joins a validated relative path onto root, refusing to pass through
// a symlink or junction (an agent could have replaced a directory with a link).
func resolve(root, rel string, create bool) (string, error) {
	cur := root
	parts := strings.Split(rel, "/")
	for i, c := range parts {
		cur = filepath.Join(cur, c)
		fi, err := os.Lstat(cur)
		switch {
		case err == nil:
			if isLink(fi) {
				return "", fmt.Errorf("%q is a link", rel)
			}
			if i < len(parts)-1 && !fi.IsDir() {
				return "", fmt.Errorf("%q: parent is not a directory", rel)
			}
			if i == len(parts)-1 && fi.IsDir() {
				return "", fmt.Errorf("%q is a directory", rel)
			}
		case errors.Is(err, os.ErrNotExist):
			if create && i < len(parts)-1 {
				if err := os.Mkdir(cur, 0o755); err != nil {
					return "", err
				}
			}
		default:
			return "", err
		}
	}
	return cur, nil
}

// writeFile replaces any previous (possibly read-only) copy of the file.
func writeFile(root string, f protocol.File, mode os.FileMode) error {
	p, err := resolve(root, f.Path, true)
	if err != nil {
		return err
	}
	if _, err := os.Lstat(p); err == nil {
		if err := os.Chmod(p, 0o644); err != nil {
			return err
		}
	}
	if err := os.WriteFile(p, []byte(f.Content), 0o644); err != nil {
		return err
	}
	return os.Chmod(p, mode)
}

// removeEntry deletes a file, link or empty directory itself, never what a
// link points to. Only a regular file is made writable first (chmod would
// follow a link).
func removeEntry(p string, fi os.FileInfo) error {
	if fi.Mode().IsRegular() {
		_ = os.Chmod(p, 0o644) // Windows cannot delete a read-only file
	}
	return os.Remove(p)
}

// Materialize makes .megoocolab/ in the worktree hold exactly files, read-only,
// and keeps it out of git status via the repository info/exclude. With no
// files it only removes what an earlier run left behind.
func Materialize(worktree string, files []protocol.File) error {
	if err := checkFiles(files, FilesPrefix); err != nil {
		return err
	}
	if len(files) > 0 {
		if err := ensureExcluded(worktree); err != nil {
			return err
		}
	}
	keep := map[string]bool{}
	for _, f := range files {
		keep[f.Path] = true
	}
	if err := pruneStale(worktree, keep); err != nil {
		return err
	}
	for _, f := range files {
		if err := writeFile(worktree, f, 0o444); err != nil {
			return err
		}
	}
	return nil
}

// pruneStale removes files under .megoocolab/ that are not in keep, then any
// directories left empty. A .megoocolab that is not a real directory (a file,
// a link) is removed itself, never followed.
func pruneStale(worktree string, keep map[string]bool) error {
	root := filepath.Join(worktree, strings.TrimSuffix(FilesPrefix, "/"))
	fi, err := os.Lstat(root)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	if isLink(fi) || !fi.IsDir() {
		return removeEntry(root, fi)
	}
	var dirs []string
	err = filepath.WalkDir(root, func(p string, d os.DirEntry, err error) error {
		if err != nil {
			return err
		}
		rel, _ := filepath.Rel(worktree, p)
		rel = filepath.ToSlash(rel)
		fi, err := d.Info()
		if err != nil {
			return err
		}
		if fi.IsDir() && !isLink(fi) {
			if p != root {
				dirs = append(dirs, p)
			}
			return nil
		}
		if keep[rel] && fi.Mode().IsRegular() {
			return nil
		}
		return removeEntry(p, fi)
	})
	if err != nil {
		return err
	}
	for i := len(dirs) - 1; i >= 0; i-- {
		_ = os.Remove(dirs[i]) // fails (and stays) when not empty
	}
	return nil
}

func sameFile(a, b string) bool {
	fa, err := os.Stat(a)
	if err != nil {
		return false
	}
	fb, err := os.Stat(b)
	return err == nil && os.SameFile(fa, fb)
}

// gitCommonDir returns the repository common git dir after checking that it
// really belongs to this worktree: either <worktree>/.git itself, or a linked
// worktree whose admin dir points back at <worktree>/.git. An agent can edit
// the .git file, and the exclude file must not be written into another repo.
func gitCommonDir(worktree string) (string, error) {
	p, err := pinFor(worktree)
	return p.common, err
}

// ownedGitDirs reads the worktree's git dir and common dir and checks that they
// belong to it. It is the one place that trusts the worktree's .git.
func ownedGitDirs(worktree string) (gitdir, common string, err error) {
	abs := func(args ...string) (string, error) {
		out, err := git(worktree, args...)
		if err != nil {
			return "", err
		}
		d := strings.TrimSpace(out)
		if !filepath.IsAbs(d) {
			d = filepath.Join(worktree, d)
		}
		return filepath.Clean(d), nil
	}
	if gitdir, err = abs("rev-parse", "--git-dir"); err != nil {
		return "", "", err
	}
	if common, err = abs("rev-parse", "--git-common-dir"); err != nil {
		return "", "", err
	}
	dotgit := filepath.Join(worktree, ".git")
	if sameFile(gitdir, common) {
		if !sameFile(common, dotgit) {
			return "", "", errors.New("git dir does not belong to this worktree")
		}
		return gitdir, common, nil
	}
	back, err := os.ReadFile(filepath.Join(gitdir, "gitdir"))
	if err != nil || !sameFile(strings.TrimSpace(string(back)), dotgit) ||
		filepath.Base(filepath.Dir(gitdir)) != "worktrees" || !sameFile(filepath.Dir(filepath.Dir(gitdir)), common) {
		return "", "", errors.New("git dir does not belong to this worktree")
	}
	return gitdir, common, nil
}

// ensureExcluded adds /.megoocolab/ to <git-common-dir>/info/exclude once.
func ensureExcluded(worktree string) error {
	dir, err := gitCommonDir(worktree)
	if err != nil {
		return err
	}
	info := filepath.Join(dir, "info")
	p := filepath.Join(info, "exclude")
	if fi, err := os.Lstat(info); err == nil {
		if isLink(fi) || !fi.IsDir() {
			return errors.New("info is not a plain directory")
		}
	} else if errors.Is(err, os.ErrNotExist) {
		if err := os.Mkdir(info, 0o755); err != nil {
			return err
		}
	} else {
		return err
	}
	if fi, err := os.Lstat(p); err == nil {
		if isLink(fi) || !fi.Mode().IsRegular() {
			return errors.New("info/exclude is not a plain file")
		}
	} else if !errors.Is(err, os.ErrNotExist) {
		return err
	}
	cur, err := os.ReadFile(p)
	if err != nil && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	for _, l := range strings.Split(string(cur), "\n") {
		if strings.TrimSpace(l) == excludeLine {
			return nil
		}
	}
	add := excludeLine + "\n"
	if len(cur) > 0 && !bytes.HasSuffix(cur, []byte("\n")) {
		add = "\n" + add
	}
	f, err := os.OpenFile(p, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o644)
	if err != nil {
		return err
	}
	_, werr := f.WriteString(add)
	if cerr := f.Close(); werr == nil {
		werr = cerr
	}
	return werr
}

// CommitRepoFiles writes files (design and plan documents) into the worktree
// and commits them. It does nothing when they are already committed unchanged.
func CommitRepoFiles(worktree string, files []protocol.File, message string) error {
	if err := checkFiles(files, RepoFilesPrefix); err != nil {
		return err
	}
	if len(files) == 0 {
		return nil
	}
	if strings.TrimSpace(message) == "" {
		return errors.New("empty commit message")
	}
	paths := make([]string, 0, len(files))
	for _, f := range files {
		if err := writeFile(worktree, f, 0o644); err != nil {
			return err
		}
		paths = append(paths, f.Path)
	}
	// -f: the paths are validated and ours; a .gitignore must not stop them.
	if _, err := wgit(worktree, append([]string{"--literal-pathspecs", "add", "-f", "--"}, paths...)...); err != nil {
		return err
	}
	if _, err := wgit(worktree, append([]string{"--literal-pathspecs", "diff", "--cached", "--quiet", "--"}, paths...)...); err == nil {
		return nil // nothing changed
	}
	// --no-verify skips pre-commit and commit-msg; every runner git call also
	// runs with core.hooksPath pointing at an empty directory (HardenedArgs), so
	// no repo hook (prepare-commit-msg, post-commit, ...) runs as part of our
	// own commit.
	args := []string{"--literal-pathspecs"}
	if out, _ := wgit(worktree, "config", "user.email"); strings.TrimSpace(out) == "" {
		args = append(args, "-c", "user.name=MegooColab", "-c", "user.email=megoocolab@localhost")
	}
	args = append(args, "-c", "commit.gpgsign=false", "commit", "--no-verify", "-m", message, "--")
	args = append(args, paths...)
	_, err := wgit(worktree, args...)
	return err
}
