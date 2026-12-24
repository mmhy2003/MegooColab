package prune

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/mmhy2003/megoocolab/runner/internal/services"
	"github.com/mmhy2003/megoocolab/runner/internal/startbranch"
	"github.com/mmhy2003/megoocolab/runner/internal/testserver"
	"github.com/mmhy2003/megoocolab/runner/internal/testutil"
	"github.com/mmhy2003/megoocolab/runner/internal/worktree"
)

const (
	agent  = "a1"
	key    = "MC-1"
	branch = "megoo/MC-1-t"
	day    = 24 * time.Hour
)

func runGit(t *testing.T, dir string, args ...string) string {
	t.Helper()
	out, err := exec.Command("git", append([]string{"-C", dir}, args...)...).CombinedOutput()
	if err != nil {
		t.Fatalf("git %v: %v\n%s", args, err, out)
	}
	return strings.TrimSpace(string(out))
}

func exists(path string) bool {
	_, err := os.Lstat(path)
	return err == nil
}

func hasBranch(repo, b string) bool {
	return exec.Command("git", "-C", repo, "rev-parse", "--verify", "-q", "refs/heads/"+b).Run() == nil
}

// fakeDocker puts the fake docker first on PATH and returns the file it logs each call to.
func fakeDocker(t *testing.T) string {
	t.Helper()
	t.Setenv("PATH", testutil.BuildFakeDocker(t)+string(os.PathListSeparator)+os.Getenv("PATH"))
	log := filepath.Join(t.TempDir(), "docker.log")
	t.Setenv("FAKEDOCKER_LOG", log)
	for _, name := range []string{"FAKEDOCKER_FAIL", "FAKEDOCKER_LEFTOVER", "FAKEDOCKER_SHOW",
		"FAKEDOCKER_PORT_TAKEN", "FAKEDOCKER_CONFIG", "FAKEDOCKER_UP_SLEEP_MS"} {
		t.Setenv(name, "")
	}
	return log
}

// dockerCalls returns the arguments of each docker call logged so far.
func dockerCalls(t *testing.T, log string) [][]string {
	t.Helper()
	f, err := os.Open(log)
	if errors.Is(err, fs.ErrNotExist) {
		return nil
	}
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	var out [][]string
	sc := bufio.NewScanner(f)
	for sc.Scan() {
		var line struct{ Args []string }
		if err := json.Unmarshal(sc.Bytes(), &line); err != nil {
			t.Fatalf("log line %q: %v", sc.Text(), err)
		}
		out = append(out, line.Args)
	}
	return out
}

// fixture is an origin, a clone with main pushed, and the worktree a1/MC-1 on megoo/MC-1-t in cache, with one
// commit of its own pushed to origin. The server answers each worktree from answers (by key).
type fixture struct {
	origin, repo, cache, path string
	server                    *testserver.Server
	now                       time.Time

	mu      sync.Mutex
	answers map[string]map[string]any
	asked   [][]map[string]string
}

func newFixture(t *testing.T) *fixture {
	t.Helper()
	f := &fixture{repo: t.TempDir(), cache: t.TempDir(), answers: map[string]map[string]any{}}
	f.origin = filepath.Join(t.TempDir(), "origin.git")
	runGit(t, f.repo, "init", "-q")
	runGit(t, f.repo, "config", "user.name", "T")
	runGit(t, f.repo, "config", "user.email", "t@example.com")
	runGit(t, f.repo, "config", "commit.gpgsign", "false")
	if err := os.WriteFile(filepath.Join(f.repo, "a.txt"), []byte("a"), 0o644); err != nil {
		t.Fatal(err)
	}
	runGit(t, f.repo, "add", ".")
	runGit(t, f.repo, "commit", "-q", "-m", "init")
	runGit(t, f.repo, "init", "-q", "--bare", f.origin)
	runGit(t, f.repo, "remote", "add", "origin", f.origin)
	runGit(t, f.repo, "push", "-q", "origin", "HEAD:refs/heads/main")

	path, b, _, err := worktree.EnsureFrom(context.Background(), nil, f.repo, f.cache, agent, key, "t", "", nil)
	if err != nil {
		t.Fatal(err)
	}
	if b != branch {
		t.Fatalf("branch = %q, want %q", b, branch)
	}
	f.path = path
	if err := os.WriteFile(filepath.Join(path, "b.txt"), []byte("b"), 0o644); err != nil {
		t.Fatal(err)
	}
	runGit(t, path, "add", "b.txt")
	runGit(t, path, "commit", "-q", "-m", "work")
	runGit(t, path, "push", "-q", "origin", branch)

	f.now = time.Now().Add(30 * day).Truncate(time.Second)
	f.server = testserver.New(t, "tok")
	f.server.SetWorktrees(func(items []map[string]string) []map[string]any {
		f.mu.Lock()
		defer f.mu.Unlock()
		f.asked = append(f.asked, items)
		out := make([]map[string]any, 0, len(items))
		for _, it := range items {
			a := map[string]any{"state": "unknown"}
			if got, ok := f.answers[it["key"]]; ok {
				a = got
			}
			a = merged(a, map[string]any{"agent_id": it["agent_id"], "key": it["key"]})
			out = append(out, a)
		}
		return out
	})
	return f
}

func merged(a, b map[string]any) map[string]any {
	out := map[string]any{}
	for k, v := range a {
		out[k] = v
	}
	for k, v := range b {
		out[k] = v
	}
	return out
}

func (f *fixture) answer(k string, a map[string]any) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.answers[k] = a
}

// released answers MC-1 released for reason at at (none when at is zero).
func (f *fixture) released(reason string, at time.Time, mergedHeads ...string) {
	a := map[string]any{"state": "released", "reason": reason}
	if !at.IsZero() {
		a["released_at"] = at.UTC().Format(time.RFC3339)
	}
	if len(mergedHeads) > 0 {
		a["merged_heads"] = mergedHeads
	}
	f.answer(key, a)
}

// lastRun gives the worktree a lock file whose modification time, its last run, is at.
func (f *fixture) lastRun(t *testing.T, at time.Time) {
	t.Helper()
	u, err := worktree.TryUse(f.path, at)
	if err != nil {
		t.Fatal(err)
	}
	u.Release(false)
	if err := os.Chtimes(worktree.LockPath(f.path), at, at); err != nil {
		t.Fatal(err)
	}
}

// serviceSet records a service set started in the worktree, as a check leaves it, and gives the records' folder.
func (f *fixture) serviceSet(t *testing.T) string {
	t.Helper()
	dir := filepath.Join(f.cache, "services")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		t.Fatal(err)
	}
	rec := services.Record{Project: services.ProjectName(f.path, "test"), Worktree: services.Canonical(f.path),
		Set: "test", PID: os.Getpid(), Started: time.Now()}
	if err := services.Save(dir, rec); err != nil {
		t.Fatal(err)
	}
	return dir
}

func (f *fixture) options(retention time.Duration) Options {
	return Options{
		CacheRoot: f.cache, ServerURL: f.server.URL(), Token: "tok",
		Retention: retention, Now: func() time.Time { return f.now },
	}
}

func (f *fixture) pass(t *testing.T, o Options) []Result {
	t.Helper()
	var seen []Result
	o.OnResult = func(r Result) { seen = append(seen, r) }
	got, err := Pass(context.Background(), o)
	if err != nil {
		t.Fatalf("Pass: %v", err)
	}
	if !slices.Equal(got, seen) {
		t.Errorf("OnResult saw %+v, Pass returned %+v", seen, got)
	}
	return got
}

// only checks the pass decided exactly one worktree, a1/MC-1, and gives its result.
func only(t *testing.T, f *fixture, rs []Result) Result {
	t.Helper()
	if len(rs) != 1 {
		t.Fatalf("results = %+v, want one", rs)
	}
	if rs[0].Entry.AgentID != agent || rs[0].Entry.Key != key || rs[0].Entry.Path != f.path {
		t.Fatalf("entry = %+v", rs[0].Entry)
	}
	return rs[0]
}

func kept(t *testing.T, f *fixture, rs []Result, why string) {
	t.Helper()
	r := only(t, f, rs)
	if r.Removed || !strings.HasPrefix(r.Why, why) {
		t.Errorf("result = %+v, want kept with %q", r, why)
	}
	if !exists(f.path) || !hasBranch(f.repo, branch) {
		t.Error("a kept worktree lost its folder or its branch")
	}
}

func TestPassRemovesAReleasedPushedWorktreeWithAllItLeft(t *testing.T) {
	f := newFixture(t)
	log := fakeDocker(t)
	starts := filepath.Join(f.cache, "branch-starts")
	if err := startbranch.Remember(starts, f.repo, branch, startbranch.Result{StartBranch: "main"}); err != nil {
		t.Fatal(err)
	}
	sdir := f.serviceSet(t)
	merged := f.now.Add(-10 * day)
	f.released("pr_merged", merged)

	r := only(t, f, f.pass(t, f.options(7*day)))
	if want := "pull request merged " + merged.Format("2006-01-02"); !r.Removed || r.Why != want {
		t.Errorf("result = %+v, want removed with %q", r, want)
	}
	if exists(f.path) {
		t.Error("the folder is still there")
	}
	if hasBranch(f.repo, branch) {
		t.Error("the branch is still there")
	}
	if _, ok := startbranch.Recall(starts, f.repo, branch); ok {
		t.Error("the branch-starts record is still there")
	}
	if exists(worktree.LockPath(f.path)) {
		t.Error("the lock file is still there")
	}
	if exists(filepath.Dir(f.path)) {
		t.Error("the empty agent folder is still there")
	}
	down := false
	for _, c := range dockerCalls(t, log) {
		down = down || slices.Contains(c, "down")
	}
	if !down {
		t.Error("the service set was not brought down")
	}
	if recs, err := services.List(sdir); err != nil || len(recs) != 0 {
		t.Errorf("service records = %+v, %v; want none", recs, err)
	}
}

func TestPassNamesEachKindOfRelease(t *testing.T) {
	at := time.Date(2026, 11, 20, 10, 0, 0, 0, time.UTC)
	date := at.Local().Format("2006-01-02") // the date as the person's clock has it
	for reason, want := range map[string]string{
		"pr_closed": "pull request closed " + date,
		"done":      "done " + date,
		"answered":  "answered " + date,
		"withdrawn": "withdrawn " + date,
		"deleted":   "deleted",
	} {
		t.Run(reason, func(t *testing.T) {
			f := newFixture(t)
			if reason == "deleted" {
				f.released(reason, time.Time{})
				f.lastRun(t, at)
			} else {
				f.released(reason, at)
			}
			r := only(t, f, f.pass(t, f.options(7*day)))
			if !r.Removed || r.Why != want {
				t.Errorf("result = %+v, want removed with %q", r, want)
			}
		})
	}
}

func TestPassKeepsUncommittedWork(t *testing.T) {
	f := newFixture(t)
	f.released("done", f.now.Add(-10*day))
	if err := os.WriteFile(filepath.Join(f.path, "new.txt"), []byte("x"), 0o644); err != nil {
		t.Fatal(err)
	}
	kept(t, f, f.pass(t, f.options(7*day)), "uncommitted changes")
}

func TestPassKeepsAWorktreeInUse(t *testing.T) {
	f := newFixture(t)
	f.released("done", f.now.Add(-10*day))
	f.lastRun(t, f.now.Add(-10*day))
	u, err := worktree.TryUse(f.path, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	defer u.Release(false)
	kept(t, f, f.pass(t, f.options(7*day)), "in use by a run")
}

func TestPassWaitsForTheRetention(t *testing.T) {
	t.Run("released recently", func(t *testing.T) {
		f := newFixture(t)
		at := f.now.Add(-3 * day)
		f.released("done", at)
		f.lastRun(t, f.now.Add(-20*day))
		kept(t, f, f.pass(t, f.options(7*day)),
			"retention not reached (removable from "+at.Add(7*day).Local().Format("2006-01-02")+")")
	})
	t.Run("run recently, released long ago", func(t *testing.T) {
		f := newFixture(t)
		f.released("done", f.now.Add(-20*day))
		f.lastRun(t, f.now.Add(-2*day))
		kept(t, f, f.pass(t, f.options(7*day)), "retention not reached")
	})
	t.Run("deleted counts from the last run", func(t *testing.T) {
		f := newFixture(t)
		f.released("deleted", time.Time{})
		f.lastRun(t, f.now.Add(-3*day))
		kept(t, f, f.pass(t, f.options(7*day)), "retention not reached")
		f.lastRun(t, f.now.Add(-8*day))
		if r := only(t, f, f.pass(t, f.options(7*day))); !r.Removed || r.Why != "deleted" {
			t.Errorf("after the retention: %+v", r)
		}
	})
	t.Run("retention 0 removes at once", func(t *testing.T) {
		f := newFixture(t)
		f.released("done", f.now)
		f.lastRun(t, f.now)
		if r := only(t, f, f.pass(t, f.options(0))); !r.Removed {
			t.Errorf("retention 0: %+v", r)
		}
	})
}

func TestPassRemovesNothingTheServerDoesNotRelease(t *testing.T) {
	for state, why := range map[string]string{"needed": "still needed", "unknown": "unknown to the server"} {
		t.Run(state, func(t *testing.T) {
			f := newFixture(t)
			f.answer(key, map[string]any{"state": state})
			kept(t, f, f.pass(t, f.options(0)), why)
		})
	}
	t.Run("404", func(t *testing.T) {
		f := newFixture(t)
		f.server.SetWorktrees(nil)
		_, err := Pass(context.Background(), f.options(0))
		if !errors.Is(err, ErrServer) {
			t.Fatalf("err = %v, want ErrServer", err)
		}
		if !exists(f.path) || !hasBranch(f.repo, branch) {
			t.Error("a 404 removed something")
		}
	})
}

func TestPassKeepsAReopenedTask(t *testing.T) {
	f := newFixture(t)
	f.released("done", f.now.Add(-1*day))
	kept(t, f, f.pass(t, f.options(7*day)), "retention not reached")
	f.answer(key, map[string]any{"state": "needed"})
	f.now = f.now.Add(10 * day)
	kept(t, f, f.pass(t, f.options(7*day)), "still needed")
}

func TestPassRemovesAMergedHeadWhoseBranchIsGone(t *testing.T) {
	f := newFixture(t)
	head := runGit(t, f.path, "rev-parse", "HEAD")
	runGit(t, f.repo, "fetch", "-q", "origin")
	runGit(t, f.origin, "branch", "-D", branch)
	starts := filepath.Join(f.cache, "branch-starts")
	if err := startbranch.Remember(starts, f.repo, branch, startbranch.Result{StartBranch: "main"}); err != nil {
		t.Fatal(err)
	}
	f.released("pr_merged", f.now.Add(-10*day), head)
	if r := only(t, f, f.pass(t, f.options(7*day))); !r.Removed {
		t.Fatalf("result = %+v, want removed", r)
	}
	if exists(f.path) {
		t.Error("the folder is still there")
	}
	if hasBranch(f.repo, branch) {
		t.Error("the local branch of the merged head is still there")
	}
	if _, ok := startbranch.Recall(starts, f.repo, branch); ok {
		t.Error("the branch-starts record is still there")
	}
}

func TestPassKeepsWhenOriginIsUnreachableUntilItAnswers(t *testing.T) {
	f := newFixture(t)
	f.released("done", f.now.Add(-10*day))
	runGit(t, f.repo, "remote", "set-url", "origin", filepath.Join(t.TempDir(), "missing.git"))
	kept(t, f, f.pass(t, f.options(7*day)), "origin unreachable")
	runGit(t, f.repo, "remote", "set-url", "origin", f.origin)
	if r := only(t, f, f.pass(t, f.options(7*day))); !r.Removed {
		t.Errorf("origin back: %+v", r)
	}
}

func TestPassFinishesAnInterruptedRemovalWithoutAsking(t *testing.T) {
	f := newFixture(t)
	f.server.SetWorktrees(nil) // asking would fail the pass
	u, err := worktree.TryUse(f.path, time.Now())
	if err != nil {
		t.Fatal(err)
	}
	if err := u.MarkRemoving(f.repo); err != nil {
		t.Fatal(err)
	}
	worktree.Discard(f.repo, f.path, nil)
	u.Release(false)
	if !hasBranch(f.repo, branch) {
		t.Fatal("set-up: the branch went with the folder")
	}

	r := only(t, f, f.pass(t, f.options(7*day)))
	if !r.Removed {
		t.Errorf("result = %+v, want removed", r)
	}
	if n := f.server.WorktreeChecks(); n != 0 {
		t.Errorf("asked the server %d times", n)
	}
	if hasBranch(f.repo, branch) {
		t.Error("the branch is still there")
	}
	if exists(worktree.LockPath(f.path)) {
		t.Error("the lock file is still there")
	}
}

func TestPassDryRunChangesNothing(t *testing.T) {
	f := newFixture(t)
	fakeDocker(t)
	sdir := f.serviceSet(t)
	f.released("pr_merged", f.now.Add(-10*day))
	o := f.options(7 * day)
	o.DryRun = true

	r := only(t, f, f.pass(t, o))
	if !r.Removed || !strings.HasPrefix(r.Why, "pull request merged") {
		t.Errorf("result = %+v, want would remove", r)
	}
	if !exists(f.path) || !hasBranch(f.repo, branch) {
		t.Error("a dry run removed the folder or the branch")
	}
	if exists(worktree.LockPath(f.path)) {
		t.Error("a dry run left a lock file")
	}
	if recs, _ := services.List(sdir); len(recs) != 1 {
		t.Errorf("service records = %+v, want the one", recs)
	}
}

func TestPassNeverSendsUnsafeNames(t *testing.T) {
	f := newFixture(t)
	for _, d := range []string{filepath.Join(agent, ".x"), filepath.Join(".bad", "MC-2")} {
		if err := os.MkdirAll(filepath.Join(worktree.Root(f.cache), d), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	f.answer(key, map[string]any{"state": "needed"})
	only(t, f, f.pass(t, f.options(7*day)))
	f.mu.Lock()
	defer f.mu.Unlock()
	want := [][]map[string]string{{{"agent_id": agent, "key": key}}}
	if len(f.asked) != 1 || len(f.asked[0]) != 1 || f.asked[0][0]["agent_id"] != agent || f.asked[0][0]["key"] != key {
		t.Errorf("asked %v, want %v", f.asked, want)
	}
}
