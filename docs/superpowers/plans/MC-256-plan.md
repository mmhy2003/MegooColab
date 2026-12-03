# MC-256 plan: parallel tasks on one repository no longer flag each other's read-only runs

## Goal

A read-only run is flagged "the repository changed" only for what it changed itself, and setting up a task branch writes nothing to `<repo>/.git/config`.

## Architecture

Only the runner changes (`runner/`). `gitstate` gets one rule for "this task's branches": a branch under the snapshot's prefix, or the branch HEAD is on at capture. Two checks use it: the shared config is compared as parsed keys in file order, without other branches' `branch.<name>.*` keys, and the stash check counts only stash entries made on this task's branches. `startbranch` keeps its start-branch bookkeeping in one JSON file per repository and branch under `<cacheRoot>/branch-starts`, and reads the old git-config keys as a fallback. `worktree.EnsureFrom` creates new task branches with `--no-track`.

## File map

| File | Change |
|---|---|
| `runner/internal/gitstate/pin.go` | `ownBranch`, `branchKeyName`, `sharedConfig`. `hiddenGitFiles(dir, own)` hashes the parsed config in place of the raw bytes. |
| `runner/internal/gitstate/gitstate.go` | `CapturePrefixed` reads `branchRef` first and builds `own`. `ownStash` replaces `stashRef`. Comments on `Snapshot` and `After` updated. |
| `runner/internal/gitstate/shared_test.go` (new) | Tests for parallel worktrees: config and stash. |
| `runner/internal/gitstate/snapshot_test.go` | The `stashRef` test becomes the `ownStash` test. |
| `runner/internal/worktree/worktree.go` | `--no-track` on `worktree add -b`. |
| `runner/internal/worktree/worktree_test.go` | No-upstream test. |
| `runner/internal/startbranch/store.go` (new) | `Remember`, `Recall` (the store plus the old-key fallback), `repoKey`, `storePath`. |
| `runner/internal/startbranch/startbranch.go` | Old `Remember` and `Recall` removed (moved to `store.go`). |
| `runner/internal/startbranch/startbranch_test.go` | `TestRememberAndRecall` replaced by store tests. |
| `runner/internal/jobs/manager.go` | Passes `filepath.Join(m.cacheRoot, "branch-starts")` to `Remember` and `Recall`. |
| `runner/internal/jobs/manager_test.go` | `TestMain` gets a `JOBS_TEST_WAIT_FOR` mode. |
| `runner/internal/jobs/parallel_test.go` (new) | End-to-end test with two runs at once. |

Every command below runs from `runner/`.

## Steps

### Step 1. gitstate: compare the shared config without other branches' keys

**Test first.** Create `runner/internal/gitstate/shared_test.go` (package `gitstate`; it uses the existing helpers `repo`, `run`, `Pin`, `CapturePrefixed`, `CaptureAfter`). Add a helper:

```go
// pair is a bound repo with two linked worktrees of it, A on megoo/MEG-5-a and
// B on megoo/MEG-6-b, both pinned.
func pair(t *testing.T) (main, a, b string) {
	t.Helper()
	main = repo(t)
	a, b = filepath.Join(t.TempDir(), "a"), filepath.Join(t.TempDir(), "b")
	run(t, main, "worktree", "add", "-q", "-b", "megoo/MEG-5-a", a)
	run(t, main, "worktree", "add", "-q", "-b", "megoo/MEG-6-b", b)
	for _, wt := range []string{a, b} {
		if err := Pin(wt, main); err != nil {
			t.Fatal(err)
		}
	}
	return
}
const prefixA = "megoo/MEG-5-"
```

Tests:
- `TestAnotherWorktreesBranchSetupIsNotDirty`: `before := CapturePrefixed(a, prefixA)`. In `main`, set `branch.megoo/MEG-6-b.remote origin`, `branch.megoo/MEG-6-b.merge refs/heads/megoo/MEG-6-b`, `branch.megoo/MEG-6-b.megoocolab-start develop`, `…megoocolab-default develop`, `…megoocolab-repository https://example.com/x`, plus `branch.megoo/MEG-7-c.megoocolab-start develop` (a branch that has no worktree yet). `CaptureAfter(a, &before)` returns no error and `Dirty` false.
- `TestSharedSettingsThatMatterStayDirty`: a table run with `t.Run`. Each case takes a fresh `pair` and `before := CapturePrefixed(a, prefixA)`, applies one change in `a`, then expects `Dirty` true from `CaptureAfter`. The cases: `core.hooksPath /tmp/h`, `filter.x.clean cat`, `core.fsmonitor true`, `include.path /tmp/inc`, `branch.megoo/MEG-5-a.remote origin` (its own branch under the prefix).
- `TestOwnBranchKeyWithoutPrefixIsDirty`: `before := Capture(a)` (no prefix). Set `branch.megoo/MEG-5-a.megoocolab-start x`: dirty. The branch HEAD is on counts as its own.
- `TestSwappedValuesOfOneKeyAreDirty`: before the capture, `config --add x.y 1` then `config --add x.y 2`. After the capture, `config --unset-all x.y`, `--add x.y 2`, `--add x.y 1`: dirty.

Run `go test ./internal/gitstate/ -run 'TestAnotherWorktreesBranchSetupIsNotDirty|TestSharedSettingsThatMatterStayDirty|TestOwnBranchKeyWithoutPrefixIsDirty|TestSwappedValuesOfOneKeyAreDirty' -v`. Expected: `TestAnotherWorktreesBranchSetupIsNotDirty` fails because it is reported dirty. The others pass already; they are guards.

**Implement** in `pin.go` (code in Appendix A): `ownBranch(prefix, headRef string) func(string) bool`, `branchKeyName(key string) (string, bool)`, and `sharedConfig(common string, own func(string) bool) ([]byte, error)`. `sharedConfig` runs `git(common, "config", "--file", <common>/config, "-z", "--list")`, which is the hardened git with the runner's own environment, never `wgit`. `hiddenGitFiles(dir string, own func(string) bool)` uses `sharedConfig` for the `config` entry. The other three files are read as today, and each entry is still written as `fmt.Fprintf(h, "%s:%d:", base, len(b))` followed by `b`. In `gitstate.go`, `CapturePrefixed` calls `branchRef(dir)` before the stash and the hidden files, builds `own := ownBranch(prefix, ref)` and passes it to `hiddenGitFiles`. Rewrite the `hiddenGitFiles` comment to say that the shared config is compared as its keys and values in file order, without `branch.<name>.*` keys of other branches. Update the comments on `Snapshot.hidden` and `After` to match.

Run the tests again, then `go test ./internal/gitstate/` and `go vet ./...`. All pass (`TestEachHiddenGitFileChangeIsDirty` keeps passing).

Commit: `fix(runner): the read-only snapshot ignores other branches' keys in the shared git config (MC-256)`.

### Step 2. gitstate: count only this task's stash entries

**Test first.** Add these to `shared_test.go`:
- `TestAnotherWorktreesStashIsNotDirty`: `pair`, `before := CapturePrefixed(a, prefixA)`. Write `b/a.txt` = `"b\n"` and run `stash` in `b`. Write `main/a.txt` = `"m\n"` and run `stash` in `main` (the developer's stash on another branch). `CaptureAfter(a, &before)`: not dirty.
- `TestOwnStashIsDirty`: write `a/a.txt`, then `stash` in `a`: dirty.
- `TestDroppingOwnStashIsDirty`: an own stash made before the capture, then `stash drop` in `a`: dirty.

In `snapshot_test.go`, rename `TestStashRefAbsentIsNotAnErrorButFailuresAre` to `TestOwnStashAbsentIsNotAnErrorButFailuresAre`. It calls `ownStash(dir, ownBranch("", run(t, dir, "symbolic-ref", "HEAD")))` in place of `stashRef(dir)`, with the same four checks: empty with no error; non-empty after a stash; an error on the hanging fake git; an error on a missing dir.

Run `go test ./internal/gitstate/ -run 'Stash' -v`. Expected: a build failure (`ownStash` is undefined).

**Implement** `ownStash(dir string, own func(string) bool) (string, error)` in `gitstate.go` (Appendix B) and delete `stashRef`. `CapturePrefixed` calls `ownStash(dir, own)` after `branchRef`. Update the comments on `Snapshot.stash` and `After` ("the run's own stash entries"). The existing `"stash"` case of `TestHiddenChangesStillCountAsDirty` stays as it is (HEAD's branch is its own).

Run `go test ./internal/gitstate/` and `go vet ./...`: pass.

Commit: `fix(runner): a read-only run counts only stash entries made on its task's branches (MC-256)`.

### Step 3. worktree: create new task branches without an upstream

**Test first.** Add `TestEnsureNewBranchHasNoUpstream` to `runner/internal/worktree/worktree_test.go`:
- `repo, cache := newRepo(t), t.TempDir()`. Make a bare origin: `runGit(t, t.TempDir(), "init", "-q", "--bare", origin)` with `origin := filepath.Join(t.TempDir(), "o.git")`. Then `remote add origin <origin>`, `push -q origin HEAD:develop` and `fetch -q origin` in `repo`.
- `cfg := os.ReadFile(repo/.git/config)`.
- `EnsureFrom(ctx, io.Discard, repo, cache, "a", "MEG-14", "x", func() (string, error) { return "origin/develop", nil })`: created, no error.
- `exec.Command("git", "-C", repo, "config", "--get", "branch.megoo/MEG-14-x.remote").Run()` returns an error (no upstream), and `.git/config` is byte-for-byte equal to `cfg`.

Run `go test ./internal/worktree/ -run TestEnsureNewBranchHasNoUpstream -v`. Expected failure: `.git/config` changed, because git set up tracking for `origin/develop`.

**Implement:** in `EnsureFrom`, `args := []string{"worktree", "add", "--no-track", "-b", branch, path}`. The two forms for an existing branch are unchanged. Update `EnsureFrom`'s comment: a new branch is created without an upstream, and the finish stage's `push -u` sets it.

Run `go test ./internal/worktree/` and `go vet ./...`: pass.

Commit: `fix(runner): a new task branch is created with --no-track, so branch setup does not write the shared config (MC-256)`.

### Step 4. startbranch: keep the start-branch bookkeeping in the runner's cache dir

**Test first.** In `runner/internal/startbranch/startbranch_test.go`, replace `TestRememberAndRecall` with the following tests (`dir := filepath.Join(t.TempDir(), "branch-starts")`, `want := Result{StartBranch: "main", DefaultBranch: "develop", RepositoryURL: "https://example.com/x", Report: true}`, `b := "megoo/MEG-1-x"`):
- `TestRememberAndRecallUseTheStore`: `Recall(dir, clone, b)` gives false. Read the bytes of `clone/.git/config`. `Remember(dir, clone, b, want)`. Then `Recall` equals `want`, the config bytes are unchanged, and `dir` holds exactly one `*.json` file. Its JSON has `"branch": b` and a non-empty `"repo"`. On non-Windows, the file mode is `0o600`.
- `TestRecallFallsBackToTheOldConfigKeys`: with `git config branch.<b>.megoocolab-start/default/repository` set by hand and an empty store, `Recall` returns those values with `Report: true`. For another branch with neither, `ok` is false.
- `TestRecallFromAWorktreeOfTheClone`: `Remember(dir, clone, b, want)`, then `runGit(t, clone, "worktree", "add", "-q", "-b", "other", wt)`. `Recall(dir, wt, b)` equals `want`.
- `TestDamagedStoreFileFallsBack`: `Remember`, then overwrite the one store file with `{`, and set the old config keys with start `legacy`. `Recall` returns `legacy`.

Run `go test ./internal/startbranch/`. Expected: a build failure (too many arguments in the calls to `Remember` and `Recall`).

**Implement** `runner/internal/startbranch/store.go` (Appendix C) and delete the old `Remember` and `Recall` from `startbranch.go`. In `runner/internal/jobs/manager.go`, at the two call sites (about lines 800 and 804), pass `filepath.Join(m.cacheRoot, "branch-starts")` as the first argument. A store that can't be written stays a logged `runner: remembering the start branch: …`.

Run `go test ./internal/startbranch/`, then `go test ./internal/jobs/ -run 'TestRunStartsFromBranchAndReports|TestRunFailsWithStartBranchMissing|TestStashMadeBeforeTheRunIsNotTheRunsDoing'`, then `go vet ./...`: pass.

Commit: `fix(runner): start-branch bookkeeping lives in the runner's cache, not in the repository's git config (MC-256)`.

### Step 5. jobs: end-to-end test with two tasks of one repository at once

**Test first** (it is expected to pass at once, because steps 1 to 4 made the fix; it guards the whole path).

In `runner/internal/jobs/manager_test.go`, at the top of `TestMain`, add:

```go
	if f := os.Getenv("JOBS_TEST_WAIT_FOR"); f != "" {
		// a fake agent's "run" step that holds its run open until the test creates f
		for end := time.Now().Add(30 * time.Second); time.Now().Before(end); time.Sleep(20 * time.Millisecond) {
			if _, err := os.Stat(f); err == nil {
				os.Exit(0)
			}
		}
		os.Exit(1)
	}
```

Create `runner/internal/jobs/parallel_test.go` with `withOrigin` and `TestReadOnlyRunIsNotFlaggedByAnotherTaskOfTheSameRepository` (Appendix D).

Run `go test ./internal/jobs/ -run 'TestReadOnlyRunIsNotFlaggedByAnotherTaskOfTheSameRepository|TestRunStartsFromBranchAndReports' -v`, then `go vet ./...`: pass. To check that the test catches the bug, temporarily put `startbranch.Remember`'s old `git config` write back: the test fails with A reported dirty. Undo that before committing.

Commit: `test(runner): two runs on one repository at once leave the read-only run clean (MC-256)`.

## Final verification

1. From `runner/`: `go vet ./... && go test ./...`. `go test` runs packages in parallel by default; this is the project's documented runner check.
2. Requirement map:

| Requirement (design) | Step |
|---|---|
| Shared config compared as parsed keys, other branches' `branch.*` keys dropped, file order, length-prefixed | 1 |
| `--file` with hardened args and the runner's environment, `<absent>` for a missing file, other hidden files unchanged | 1 |
| Still dirty: `core.hooksPath`, `filter.*`, `core.fsmonitor`, `include.path`, own branch keys, order swap | 1 |
| Stash: own entries only, `WIP on`/`On <branch>:` subjects, added, dropped or popped is dirty | 2 |
| No stash is not an error, a failing git is | 2 |
| `--no-track` on a new branch, `.git/config` unchanged | 3 |
| Store file per repository and branch, sha256 key, atomic write, `0700`/`0600`, repo key from the common dir | 4 |
| Fallback to the old keys, never copied or deleted; damaged file treated as absent | 4 |
| Manager passes `<cacheRoot>/branch-starts` | 4 |
| End-to-end: parallel runs, no violation, config unchanged; lost report re-sent | 5 (and 4 for `TestRunStartsFromBranchAndReports`) |
| Own worktree rules unchanged | existing tests in `gitstate` stay green, 1 and 2 |

3. The runner version moves at release time, not on this branch.

## Appendix A: `pin.go` additions (step 1)

```go
// ownBranch is the rule for "this task's branches", which the config and the
// stash checks share: a branch whose name starts with prefix (the snapshot's
// "megoo/<KEY>-"), or the branch HEAD is on (headRef, "refs/heads/<name>",
// "" when detached).
func ownBranch(prefix, headRef string) func(name string) bool {
	return func(name string) bool {
		return (prefix != "" && strings.HasPrefix(name, prefix)) || (headRef != "" && headRef == "refs/heads/"+name)
	}
}

// branchKeyName returns <name> of a branch.<name>.<variable> key: the text
// between "branch." and the last dot.
func branchKeyName(key string) (string, bool) {
	rest, ok := strings.CutPrefix(key, "branch.")
	i := strings.LastIndex(rest, ".")
	if !ok || i <= 0 {
		return "", false
	}
	return rest[:i], true
}

// sharedConfig is the shared config as `config --file -z --list` reads it
// (includes are not followed, so include.path is a plain key), without the
// branch.<name>.* keys of branches that are not this task's: another task
// setting up its branch writes those. The entries stay in file order, since a
// later value of a key wins, and each is written with its length.
func sharedConfig(common string, own func(string) bool) ([]byte, error) {
	path := filepath.Join(common, "config")
	if _, err := os.Stat(path); errors.Is(err, os.ErrNotExist) {
		return []byte("<absent>"), nil
	} else if err != nil {
		return nil, err
	}
	out, err := git(common, "config", "--file", path, "-z", "--list")
	if err != nil {
		return nil, err
	}
	var b bytes.Buffer
	for _, ent := range strings.Split(out, "\x00") {
		if ent == "" {
			continue
		}
		key, _, _ := strings.Cut(ent, "\n")
		if name, ok := branchKeyName(key); ok && !own(name) {
			continue
		}
		fmt.Fprintf(&b, "%d:%s", len(ent), ent)
	}
	return b.Bytes(), nil
}
```

In `hiddenGitFiles(dir string, own func(string) bool)`, inside the loop: when `f` is `<common>/config`, `b, err := sharedConfig(p.common, own)` (return the error); otherwise read the file as today. Add `"bytes"` to the imports.

## Appendix B: `ownStash` (step 2)

```go
// ownStash lists the stash entries made on one of this task's branches (see
// ownBranch): the commit ids of the entries whose reflog subject is git's
// "WIP on <branch>: " or "On <branch>: ", newest first. The stash stack is
// shared by every worktree of the repository, so another task's entries, or
// the developer's, are left out. No stash is not an error; a timeout or any
// other failure is.
func ownStash(dir string, own func(string) bool) (string, error) {
	out, err := wgit(dir, "stash", "list", "--format=%H %gs")
	if err != nil {
		return "", err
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
		if branch, _, found := strings.Cut(rest, ":"); ok && found && own(branch) {
			ids = append(ids, id)
		}
	}
	return strings.Join(ids, "\n"), nil
}
```

## Appendix C: `startbranch/store.go` (step 4)

```go
package startbranch

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"runtime"
	"strings"
)

// entry is what Remember stores for one task branch. repo and branch say what
// the file belongs to (for a person, or a later cleanup).
type entry struct {
	Repo       string `json:"repo"`
	Branch     string `json:"branch"`
	Start      string `json:"start"`
	Default    string `json:"default"`
	Repository string `json:"repository"`
}

// repoKey is the repository's common git dir, absolute, with symlinks resolved
// (lower-cased on Windows): the same for every path into one clone.
func repoKey(repo string) (string, error) {
	d, err := git(repo, "rev-parse", "--git-common-dir")
	if err != nil {
		return "", err
	}
	if !filepath.IsAbs(d) {
		d = filepath.Join(repo, d)
	}
	if r, err := filepath.EvalSymlinks(d); err == nil {
		d = r
	}
	if d, err = filepath.Abs(d); err != nil {
		return "", err
	}
	if runtime.GOOS == "windows" {
		d = strings.ToLower(d)
	}
	return d, nil
}

func storePath(dir, key, branch string) string {
	sum := sha256.Sum256([]byte(key + "\x00" + branch))
	return filepath.Join(dir, hex.EncodeToString(sum[:])+".json")
}

// Remember stores where the task branch started in dir (the runner's
// <cache>/branch-starts), one file per repository and branch, so a later run
// can report it again if the first report never reached the server. It never
// writes to the repository: its config is shared by every task's worktree.
func Remember(dir, repo, branch string, res Result) error {
	key, err := repoKey(repo)
	if err != nil {
		return err
	}
	b, err := json.Marshal(entry{Repo: key, Branch: branch, Start: res.StartBranch, Default: res.DefaultBranch, Repository: res.RepositoryURL})
	if err != nil {
		return err
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	f, err := os.CreateTemp(dir, ".branch-start-*")
	if err != nil {
		return err
	}
	tmp := f.Name()
	_, werr := f.Write(b)
	if cerr := f.Close(); werr == nil {
		werr = cerr
	}
	if werr == nil {
		werr = os.Chmod(tmp, 0o600)
	}
	if werr == nil {
		werr = os.Rename(tmp, storePath(dir, key, branch))
	}
	if werr != nil {
		_ = os.Remove(tmp)
	}
	return werr
}

// Recall reads what Remember stored for branch. With no usable entry it reads
// the branch.<name>.megoocolab-* keys older runners wrote into the repository's
// config, so tasks already in flight keep their start branch. Those keys are
// never copied nor removed: removing them would write the shared config.
func Recall(dir, repo, branch string) (Result, bool) {
	if key, err := repoKey(repo); err == nil {
		if b, err := os.ReadFile(storePath(dir, key, branch)); err == nil {
			var e entry
			if json.Unmarshal(b, &e) == nil && e.Repo == key && e.Branch == branch && e.Start != "" {
				return Result{StartBranch: e.Start, DefaultBranch: e.Default, RepositoryURL: e.Repository, Report: true}, true
			}
		}
	}
	get := func(k string) string {
		v, _ := git(repo, "config", "--get", "branch."+branch+".megoocolab-"+k)
		return v
	}
	start := get("start")
	if start == "" {
		return Result{}, false
	}
	return Result{StartBranch: start, DefaultBranch: get("default"), RepositoryURL: get("repository"), Report: true}, true
}
```

## Appendix D: `jobs/parallel_test.go` (step 5)

```go
package jobs

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"testing"

	"github.com/mmhy2003/megoocolab/runner/internal/protocol"
)

// withOrigin gives repo a bare origin with a develop branch, fetched.
func withOrigin(t *testing.T, repo string) string {
	t.Helper()
	origin := filepath.Join(t.TempDir(), "origin.git")
	for _, args := range [][]string{
		{"init", "-q", "--bare", origin},
		{"-C", repo, "remote", "add", "origin", origin},
		{"-C", repo, "push", "-q", "origin", "HEAD:develop"},
		{"-C", repo, "fetch", "-q", "origin"},
	} {
		if out, err := exec.Command("git", args...).CombinedOutput(); err != nil {
			t.Fatalf("git %v: %v\n%s", args, err, out)
		}
	}
	return origin
}

// MC-256: every worktree of a repository shares its git dir. Task B creating its
// branch from origin, reporting its start branch and stashing must not make
// task A's read-only run, open at the same time, look like it changed the
// repository.
func TestReadOnlyRunIsNotFlaggedByAnotherTaskOfTheSameRepository(t *testing.T) {
	release := filepath.Join(t.TempDir(), "release")
	t.Setenv("JOBS_TEST_WAIT_FOR", release)
	cache := t.TempDir()
	edited := filepath.Join(cache, "worktrees", "agent-1", "MEG-31", "README.md")
	scenario := `[
	 {"if_prompt_contains":"review","then":[{"plan":[["reviewing","in_progress"]]},{"run":{"args":[` + jsonStr(os.Args[0]) + `]}},{"say":"reviewed"}]},
	 {"if_prompt_contains":"build","then":[{"direct_write":{"path":` + jsonStr(edited) + `,"content":"edited\n"}},
	   {"run":{"args":["git","-c","user.name=t","-c","user.email=t@t","stash"]}},{"say":"built"}]}
	]`
	e := newEnvWithCache(t, scenario, 2, cache)
	origin := withOrigin(t, e.repo)
	config := filepath.Join(e.repo, ".git", "config")

	e.startRunWith("run-ro", "MEG-30", func(rs *protocol.RunStart) { rs.Policy = "read_only"; rs.Prompt = "review" })
	e.waitUpdate("run-ro") // A's git_before is taken and its agent is running
	before, err := os.ReadFile(config)
	if err != nil {
		t.Fatal(err)
	}
	branch := &protocol.RunBranch{Repositories: []protocol.RunBranchRepo{{URL: origin, DefaultBranch: "develop"}}}
	e.startRunWith("run-ws", "MEG-31", func(rs *protocol.RunStart) { rs.Prompt = "build"; rs.Branch = branch })
	if rf := e.finished("run-ws"); rf.Outcome != "completed" {
		t.Fatalf("B finished = %+v", rf)
	}
	ups := e.updates("run-ws")
	if len(ups) == 0 || ups[0].Kind != "branch" || ups[0].Data["start_branch"] != "develop" {
		t.Fatalf("B updates = %+v", ups)
	}
	if out, _ := exec.Command("git", "-C", e.repo, "stash", "list").Output(); len(bytes.TrimSpace(out)) == 0 {
		t.Fatal("B's stash did not happen; the test proves nothing")
	}
	if after, _ := os.ReadFile(config); !bytes.Equal(before, after) {
		t.Fatalf("setting up B's branch wrote the shared config:\n%s\n---\n%s", before, after)
	}
	if err := os.WriteFile(release, nil, 0o644); err != nil {
		t.Fatal(err)
	}
	rf := e.finished("run-ro")
	if rf.Outcome != "completed" || rf.GitAfter == nil || rf.GitAfter.Dirty {
		t.Fatalf("A finished = %+v, git_after = %+v", rf, rf.GitAfter)
	}
}
```
