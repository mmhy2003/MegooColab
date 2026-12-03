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
