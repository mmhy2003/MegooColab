package jobs

import (
	"testing"

	"github.com/mmhy2003/megoocolab/runner/internal/protocol"
)

func (e *env) runRole(runID, key, policy, role string) protocol.RunFinished {
	e.t.Helper()
	return e.runAs(runID, "agent-1", key, policy, role)
}

func endedWith(t *testing.T, rf protocol.RunFinished, outcome, errCode string) {
	t.Helper()
	if rf.Outcome != outcome || deref(rf.Error) != errCode {
		t.Fatalf("run %s: outcome %q error %s, want %q error %s", rf.RunID, rf.Outcome, deref(rf.Error), outcome, errCode)
	}
}

func TestDeniedMcpCommandGivesToolDenied(t *testing.T) {
	e := newEnvWithCache(t, `[{"exec":{"command":"mcp-megoocolab submit_answer"}},{"say":"done"}]`, 1, t.TempDir())
	endedWith(t, e.runRole("q1", "MEG-Q1", "read_only", "answer"), "completed", "tool_denied:mcp-megoocolab")
}

func TestDeniedEvalGivesToolDenied(t *testing.T) {
	e := newEnvWithCache(t, `[{"eval":{"code":"await megoocolab.submit_answer({})"}},{"say":"done"}]`, 1, t.TempDir())
	endedWith(t, e.runRole("q1", "MEG-Q1", "read_only", "answer"), "completed", "tool_denied:eval")
}

func TestOtherDeniedCommandGivesNoReason(t *testing.T) {
	e := newEnvWithCache(t, `[{"exec":{"command":"rm -rf x"}},{"say":"done"}]`, 1, t.TempDir())
	endedWith(t, e.runRole("q1", "MEG-Q1", "read_only", "answer"), "completed", "<nil>")
}

// An answering turn with no message, no tool call and no plan: the model returned nothing.
func TestEmptyAnsweringTurnIsModelError(t *testing.T) {
	e := newEnvWithCache(t, `[]`, 1, t.TempDir())
	endedWith(t, e.runRole("q1", "MEG-Q1", "read_only", "answer"), "failed", "model_error")
}

func TestEmptyTurnOfAnotherRoleCompletes(t *testing.T) {
	e := newEnvWithCache(t, `[]`, 1, t.TempDir())
	endedWith(t, e.runRole("b1", "MEG-1", "read_only", "brainstorm"), "completed", "<nil>")
}

// OMP sends a failing model call's error as a message, then fails the prompt (the live check, HTTP 402).
func TestFailedAnsweringPromptIsModelError(t *testing.T) {
	e := newEnvWithCache(t, `[{"say":"402 Insufficient balance"},{"prompt_error":"402 Insufficient balance"}]`, 1, t.TempDir())
	endedWith(t, e.runRole("q1", "MEG-Q1", "read_only", "answer"), "failed", "model_error")
}

func TestFailedPromptOfAnotherRoleStaysPromptFailed(t *testing.T) {
	e := newEnvWithCache(t, `[{"prompt_error":"402 Insufficient balance"}]`, 1, t.TempDir())
	endedWith(t, e.runRole("b1", "MEG-1", "read_only", "brainstorm"), "failed", "prompt_failed")
}

// An agent that dies mid-turn dropped the connection: that is not its model's error.
func TestDroppedAnsweringAgentStaysPromptFailed(t *testing.T) {
	e := newEnvWithCache(t, `[{"say":"working"},{"exit":3}]`, 1, t.TempDir())
	endedWith(t, e.runRole("q1", "MEG-Q1", "read_only", "answer"), "failed", "prompt_failed")
}
