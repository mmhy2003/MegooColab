//go:build omp_live

package jobs

// The live check with real OMP: the runner starts it with its overlay, and a read-only answering run calls
// MegooColab's submit_answer as a direct tool, with no permission request. Run it with
//
//	go test -tags omp_live -run TestLiveOmp -v ./internal/jobs/
//
// MEGOO_LIVE_OMP_BAD_MODEL=<model id> also runs it on a model whose calls fail, and logs what OMP sends then.

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"sync"
	"testing"
	"time"

	"github.com/mmhy2003/megoocolab/runner/internal/protocol"
)

// liveMcp is a minimal streamable-HTTP MCP server that records every tools/call.
type liveMcp struct {
	mu    sync.Mutex
	calls []map[string]any // {name, arguments}
}

func (s *liveMcp) called(name string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, c := range s.calls {
		if c["name"] == name {
			return true
		}
	}
	return false
}

func (s *liveMcp) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		w.WriteHeader(http.StatusMethodNotAllowed)
		return
	}
	var req struct {
		ID     json.RawMessage `json:"id"`
		Method string          `json:"method"`
		Params map[string]any  `json:"params"`
	}
	if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
		w.WriteHeader(http.StatusBadRequest)
		return
	}
	if req.ID == nil { // a notification (notifications/initialized)
		w.WriteHeader(http.StatusAccepted)
		return
	}
	var result any
	switch req.Method {
	case "initialize":
		result = map[string]any{
			"protocolVersion": req.Params["protocolVersion"],
			"capabilities":    map[string]any{"tools": map[string]any{}},
			"serverInfo":      map[string]any{"name": "megoocolab", "version": "0"},
		}
	case "tools/list":
		tools := []any{
			map[string]any{"name": "submit_answer", "description": "Submit the answer to the question.",
				"inputSchema": map[string]any{"type": "object",
					"properties": map[string]any{"answer_md": map[string]any{"type": "string"}},
					"required":   []string{"answer_md"}}},
			map[string]any{"name": "kb_search", "description": "Search the Knowledge Base.",
				"inputSchema": map[string]any{"type": "object",
					"properties": map[string]any{"query": map[string]any{"type": "string"}}}},
		}
		for i := 1; i <= 12; i++ {
			tools = append(tools, map[string]any{"name": fmt.Sprintf("tool_%02d", i), "description": "Unused.",
				"inputSchema": map[string]any{"type": "object", "properties": map[string]any{}}})
		}
		result = map[string]any{"tools": tools}
	case "tools/call":
		s.mu.Lock()
		s.calls = append(s.calls, map[string]any{"name": req.Params["name"], "arguments": req.Params["arguments"]})
		s.mu.Unlock()
		result = map[string]any{"content": []any{map[string]any{"type": "text", "text": "ok"}}}
	default:
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{"jsonrpc": "2.0", "id": req.ID,
			"error": map[string]any{"code": -32601, "message": "method not found"}})
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]any{"jsonrpc": "2.0", "id": req.ID, "result": result})
}

// liveRun is what the manager sent for one run.
type liveRun struct {
	mu       sync.Mutex
	updates  []protocol.RunUpdate
	finished *protocol.RunFinished
	done     chan struct{}
}

func (c *liveRun) send(v any) error {
	c.mu.Lock()
	defer c.mu.Unlock()
	switch m := v.(type) {
	case protocol.RunUpdate:
		c.updates = append(c.updates, m)
	case protocol.RunFinished:
		if c.finished == nil {
			c.finished = &m
			close(c.done)
		}
	}
	return nil
}

// runLiveOmp runs one read-only answering run on real OMP and returns what the manager sent and the MCP calls.
func runLiveOmp(t *testing.T, model string) (*liveRun, *liveMcp) {
	t.Helper()
	mcp := &liveMcp{}
	srv := httptest.NewServer(mcp)
	t.Cleanup(srv.Close)

	repo := gitRepo(t)
	col := &liveRun{done: make(chan struct{})}
	m := New(col.send, t.TempDir())
	m.HandleWelcome(protocol.Welcome{Type: protocol.TypeWelcome, UserID: "live", Agents: []protocol.WelcomeAgent{{
		AgentID: "omp-live", Name: "OMP", Program: "omp", MaxConcurrentRuns: 1, Model: model,
		Bindings: []protocol.WelcomeBinding{{ProjectKey: "MEG", LocalPath: repo}},
	}}})
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	m.HandleRunStart(ctx, protocol.RunStart{
		Type: protocol.TypeRunStart, RunID: "live-1", AgentID: "omp-live",
		Task:      protocol.RunTask{Key: "MEG-Q1", Title: "Live check", ProjectKey: "MEG"},
		LocalPath: repo, Policy: "read_only", Role: "answer",
		Mcp:    &protocol.McpAccess{URL: srv.URL + "/mcp", Token: "live-check-token"},
		Prompt: "Call the MegooColab tool submit_answer with answer_md set to \"live check\". Do nothing else.",
	})
	select {
	case <-col.done:
	case <-time.After(5 * time.Minute):
		m.HandleRunCancel("live-1")
		select {
		case <-col.done:
		case <-time.After(30 * time.Second):
		}
	}
	sctx, scancel := context.WithTimeout(context.Background(), 15*time.Second)
	m.Shutdown(sctx)
	scancel()

	col.mu.Lock()
	defer col.mu.Unlock()
	for _, u := range col.updates {
		b, _ := json.Marshal(u.Data)
		t.Logf("update %s: %s", u.Kind, b)
	}
	if col.finished == nil {
		t.Fatal("no run_finished")
	}
	b, _ := json.Marshal(col.finished)
	t.Logf("run_finished: %s", b)
	mcp.mu.Lock()
	b, _ = json.Marshal(mcp.calls)
	mcp.mu.Unlock()
	t.Logf("mcp calls: %s", b)
	return col, mcp
}

func TestLiveOmpCallsMegooColabToolsDirectly(t *testing.T) {
	if _, err := exec.LookPath("omp"); err != nil {
		t.Skip("omp is not on the PATH")
	}
	t.Setenv("MEGOO_ADAPTER_OMP", "")

	col, mcp := runLiveOmp(t, "")
	if !mcp.called("submit_answer") {
		t.Error("submit_answer was not called")
	}
	for _, u := range col.updates {
		if u.Kind == "permission" && u.Data["decision"] == "denied" {
			t.Errorf("a permission was denied: %v", u.Data)
		}
	}
	if f := col.finished; f.Outcome != "completed" || f.Error != nil {
		t.Errorf("run_finished = %s %v", f.Outcome, f.Error)
	}

	if bad := os.Getenv("MEGOO_LIVE_OMP_BAD_MODEL"); bad != "" {
		t.Run("failing model", func(t *testing.T) {
			runLiveOmp(t, bad) // the record of a failing model call: the updates and run_finished are logged
		})
	}
}
