package jobs

import (
	"context"
	"path/filepath"
	"strings"
	"testing"

	"github.com/mmhy2003/megoocolab/runner/internal/protocol"
	"github.com/mmhy2003/megoocolab/runner/internal/worktree"
)

const (
	answerAgent1 = "agent-1aaaaaaa"
	answerAgent2 = "agent-2bbbbbbb"
)

// welcomeTwo replaces the welcome with two claude_code agents bound to the env's repository: two agents of one clone.
func (e *env) welcomeTwo() {
	e.t.Helper()
	agent := func(id string) protocol.WelcomeAgent {
		return protocol.WelcomeAgent{
			AgentID: id, Name: id, Program: "claude_code", MaxConcurrentRuns: 1,
			Bindings: []protocol.WelcomeBinding{{ProjectKey: "MEG", LocalPath: e.repo}},
		}
	}
	if err := e.srv.Send(protocol.Welcome{
		Type: protocol.TypeWelcome, UserID: "u1",
		Agents: []protocol.WelcomeAgent{agent(answerAgent1), agent(answerAgent2)},
	}); err != nil {
		e.t.Fatal(err)
	}
}

func (e *env) runAs(runID, agentID, key, policy, role string) protocol.RunFinished {
	e.t.Helper()
	e.startRunWith(runID, key, func(rs *protocol.RunStart) {
		rs.AgentID, rs.Policy, rs.Role = agentID, policy, role
	})
	return e.finished(runID)
}

func (e *env) worktreeOf(agentID, key string) string {
	return filepath.Join(e.cache, "worktrees", agentID, key)
}

func completed(t *testing.T, rf protocol.RunFinished) {
	t.Helper()
	if rf.Outcome != "completed" || rf.Error != nil {
		t.Fatalf("run %s: outcome %q error %v", rf.RunID, rf.Outcome, deref(rf.Error))
	}
}

func deref(s *string) string {
	if s == nil {
		return "<nil>"
	}
	return *s
}

// The retry of a question on a second agent of the same clone used to be refused with git_state_unreadable: the
// question's branch was checked out by the first agent, so the second got a detached worktree.
func TestTwoAgentsOfOneCloneAnswerTheSameQuestion(t *testing.T) {
	e := newEnvWithCache(t, `[{"say":"ok"}]`, 1, t.TempDir())
	e.welcomeTwo()
	completed(t, e.runAs("q1", answerAgent1, "MEG-Q1", "read_only", "answer"))
	completed(t, e.runAs("q2", answerAgent2, "MEG-Q1", "read_only", "answer"))
	for agent, prefix := range map[string]string{answerAgent1: "megoo/MEG-Q1-agent-1a-", answerAgent2: "megoo/MEG-Q1-agent-2b-"} {
		if got := gitOut(t, e.worktreeOf(agent, "MEG-Q1"), "rev-parse", "--abbrev-ref", "HEAD"); !strings.HasPrefix(got, prefix) {
			t.Errorf("%s's worktree is on %q, want %s…", agent, got, prefix)
		}
	}
}

// A pull request's reviewer is a second agent on the task's branch: its worktree is still detached.
func TestReviewerSecondWorktreeOfATaskBranchIsStillDetached(t *testing.T) {
	e := newEnvWithCache(t, `[{"say":"ok"}]`, 1, t.TempDir())
	e.welcomeTwo()
	completed(t, e.runAs("w1", answerAgent1, "MEG-7", "workspace", ""))
	completed(t, e.runAs("r1", answerAgent2, "MEG-7", "workspace", "pr_review"))
	if got := gitOut(t, e.worktreeOf(answerAgent2, "MEG-7"), "rev-parse", "--abbrev-ref", "HEAD"); got != "HEAD" {
		t.Fatalf("the reviewer's worktree is on %q, want a detached HEAD", got)
	}
}

// An answering worktree made before answering branches had the agent in their name is reused as it is.
func TestAnsweringWorktreeOnTheOldBranchIsReused(t *testing.T) {
	e := newEnvWithCache(t, `[{"say":"ok"}]`, 1, t.TempDir())
	e.welcomeTwo()
	path, old, _, err := worktree.EnsureFrom(context.Background(), nil, e.repo, e.cache, answerAgent1, "MEG-Q2",
		"Do the thing", "", nil)
	if err != nil {
		t.Fatal(err)
	}
	completed(t, e.runAs("q1", answerAgent1, "MEG-Q2", "read_only", "answer"))
	if path != e.worktreeOf(answerAgent1, "MEG-Q2") {
		t.Fatalf("path = %q", path)
	}
	if got := gitOut(t, path, "rev-parse", "--abbrev-ref", "HEAD"); got != old {
		t.Fatalf("the worktree is on %q, want the old branch %q", got, old)
	}
}
