package jobs

import (
	"encoding/json"
	"path/filepath"
	"slices"
	"sync"
	"testing"
	"time"

	"github.com/mmhy2003/megoocolab/runner/internal/policy"
	"github.com/mmhy2003/megoocolab/runner/internal/protocol"
)

const (
	deniedEval  = `[{"eval":{"code":"await megoocolab.submit_answer({})"}},{"say":"done"}]`
	ompProblem  = "OMP 19.8.9 can't call MegooColab tools in read-only runs"
	ompVersion1 = "omp v19.8.9 (bun)\n"
)

// ompVersion stubs the manager's `omp --version`; set changes what it says from then on.
type ompVersion struct {
	mu  sync.Mutex
	out string
}

func (v *ompVersion) set(out string) {
	v.mu.Lock()
	defer v.mu.Unlock()
	v.out = out
}

func (v *ompVersion) run(string) (string, error) {
	v.mu.Lock()
	defer v.mu.Unlock()
	return v.out, nil
}

// newOmpEnv is an env whose agent-1 is an OMP agent (the fake agent), welcomed with or without the server asking
// for read-only tools reports.
func newOmpEnv(t *testing.T, scenario string, report bool) (*env, *ompVersion) {
	t.Helper()
	v := &ompVersion{out: ompVersion1}
	e := newEnvWithCache(t, scenario, 1, t.TempDir(), func(m *Manager) { m.RunVersion = v.run })
	e.srv.WaitFrame(t, "agent_status") // the first welcome's, as claude_code
	e.welcomeOmp(report)
	return e, v
}

func (e *env) welcomeOmp(report bool) {
	e.t.Helper()
	if err := e.srv.Send(protocol.Welcome{
		Type: protocol.TypeWelcome, UserID: "u1", ReadOnlyToolsReport: report,
		Agents: []protocol.WelcomeAgent{{
			AgentID: "agent-1", Name: "A", Program: "omp", MaxConcurrentRuns: 1,
			Bindings: []protocol.WelcomeBinding{{ProjectKey: "MEG", LocalPath: e.repo}},
		}},
	}); err != nil {
		e.t.Fatal(err)
	}
}

// statuses are the agent_status frames received so far, decoded as maps so a missing field shows.
func (e *env) statuses() []map[string]any {
	e.t.Helper()
	var out []map[string]any
	for _, f := range e.srv.Frames() {
		if f.Type != protocol.TypeAgentStatus {
			continue
		}
		var s map[string]any
		if err := json.Unmarshal(f.Raw, &s); err != nil {
			e.t.Fatal(err)
		}
		out = append(out, s)
	}
	return out
}

// waitStatus waits for an agent_status after the first `after` ones that ok accepts, and returns it.
func (e *env) waitStatus(after int, ok func(map[string]any) bool) map[string]any {
	e.t.Helper()
	deadline := time.Now().Add(10 * time.Second)
	for time.Now().Before(deadline) {
		if all := e.statuses(); len(all) > after {
			for _, s := range all[after:] {
				if ok(s) {
					return s
				}
			}
		}
		time.Sleep(10 * time.Millisecond)
	}
	e.t.Fatalf("no such agent_status; got %v", e.statuses())
	return nil
}

func hasProblem(s map[string]any, problem string) bool {
	list, _ := s["problems"].([]any)
	return slices.Contains(list, any(problem))
}

func marked(s map[string]any) bool {
	return s["agent_id"] == "agent-1" && s["available"] == true && hasProblem(s, ompProblem) &&
		s["read_only_tools"] == false
}

// markOmp runs a read-only answering run whose eval is denied and waits for the agent_status that marks it.
func (e *env) markOmp() {
	e.t.Helper()
	endedWith(e.t, e.runRole("q1", "MEG-Q1", "read_only", "answer"), "completed", "tool_denied:eval")
	e.waitStatus(0, marked)
}

// breakBinding sends a welcome whose binding is not a repository: availability changes, so an agent_status
// follows, and it reflects everything the manager knew before it.
func (e *env) breakBinding(report bool) map[string]any {
	e.t.Helper()
	n := len(e.statuses())
	if err := e.srv.Send(protocol.Welcome{
		Type: protocol.TypeWelcome, UserID: "u1", ReadOnlyToolsReport: report,
		Agents: []protocol.WelcomeAgent{{
			AgentID: "agent-1", Name: "A", Program: "omp", MaxConcurrentRuns: 1,
			Bindings: []protocol.WelcomeBinding{{ProjectKey: "MEG", LocalPath: filepath.Join(e.cache, "nope")}},
		}},
	}); err != nil {
		e.t.Fatal(err)
	}
	return e.waitStatus(n, func(s map[string]any) bool { return s["available"] == false })
}

func TestDeniedIndirectCallMarksOmpAfterAWelcomeThatAsked(t *testing.T) {
	e, _ := newOmpEnv(t, deniedEval, true)
	e.markOmp()
}

func TestNoMarkWithoutTheWelcomeFlag(t *testing.T) {
	e, _ := newOmpEnv(t, deniedEval, false)
	endedWith(t, e.runRole("q1", "MEG-Q1", "read_only", "answer"), "completed", "tool_denied:eval")
	e.breakBinding(false)
	for _, s := range e.statuses() {
		if _, ok := s["read_only_tools"]; ok || hasProblem(s, ompProblem) {
			t.Fatalf("agent_status = %v, want no mark", s)
		}
	}
}

func TestMarkClearedWhenTheVersionChanges(t *testing.T) {
	e, v := newOmpEnv(t, deniedEval, true)
	e.markOmp()
	n := len(e.statuses())
	// another omp: a new file, and a new version
	t.Setenv("MEGOO_ADAPTER_OMP", filepath.Join(t.TempDir(), "omp"))
	v.set("omp v19.9.0 (bun)\n")
	e.welcomeOmp(true)
	s := e.waitStatus(n, func(map[string]any) bool { return true })
	if _, ok := s["read_only_tools"]; ok || s["available"] != true || len(s["problems"].([]any)) != 0 {
		t.Fatalf("agent_status = %v, want the mark cleared", s)
	}
}

func TestHelloNeverCarriesTheMark(t *testing.T) {
	e, _ := newOmpEnv(t, deniedEval, true)
	e.markOmp()
	for _, a := range e.mgr.Probe() {
		if a.ReadOnlyTools != nil || slices.Contains(a.Problems, ompProblem) {
			t.Fatalf("hello availability = %+v", a)
		}
	}
}

func TestWorkspaceRunDoesNotMark(t *testing.T) {
	e, _ := newOmpEnv(t, deniedEval, true)
	endedWith(t, e.runRole("w1", "MEG-1", "workspace", ""), "completed", "<nil>")
	// the workspace policy allows eval; a denial reported for a workspace run must not mark either
	e.mgr.mu.Lock()
	agent := e.mgr.agents["agent-1"]
	e.mgr.mu.Unlock()
	e.mgr.onIndirectDenied(agent, policy.Workspace)
	if s := e.breakBinding(true); hasProblem(s, ompProblem) {
		t.Fatalf("agent_status = %v, want no mark", s)
	}
	for _, s := range e.statuses() {
		if _, ok := s["read_only_tools"]; ok {
			t.Fatalf("agent_status = %v, want no mark", s)
		}
	}
}
