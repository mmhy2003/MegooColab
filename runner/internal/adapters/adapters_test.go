package adapters

import (
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"testing"

	"github.com/mmhy2003/megoocolab/runner/internal/policy"
)

func noEnv(string) string { return "" }

func TestClaudeReadOnlyMetaDisallowsEdits(t *testing.T) {
	m := SessionMeta("claude_code", policy.ReadOnly, "")
	opts := m["claudeCode"].(map[string]any)["options"].(map[string]any)
	if got := opts["disallowedTools"]; !reflect.DeepEqual(got, []string{"Edit", "Write", "MultiEdit", "NotebookEdit"}) {
		t.Fatalf("disallowedTools = %#v", got)
	}
	if got := opts["settingSources"]; !reflect.DeepEqual(got, []string{}) {
		t.Fatalf("settingSources = %#v", got)
	}
	if opts["allowDangerouslySkipPermissions"] != false {
		t.Fatalf("allowDangerouslySkipPermissions = %#v", opts["allowDangerouslySkipPermissions"])
	}
	w := SessionMeta("claude_code", policy.Workspace, "")["claudeCode"].(map[string]any)["options"].(map[string]any)
	if _, ok := w["disallowedTools"]; ok {
		t.Fatal("workspace must not set disallowedTools")
	}
	// MegooColab's own MCP server is pre-approved in both policies: Claude's plan mode (read-only) would
	// otherwise ask, and the read-only policy declines tools of kind "other", so submit_design,
	// submit_answer, ask_human and submit_review could never be called by a real agent
	for _, o := range []map[string]any{opts, w} {
		if got := o["allowedTools"]; !reflect.DeepEqual(got, []string{"mcp__megoocolab"}) {
			t.Fatalf("allowedTools = %#v", got)
		}
	}
	if SessionMeta("codex", policy.ReadOnly, "/x") != nil {
		t.Fatal("codex meta must be nil")
	}
}

func TestModeFor(t *testing.T) {
	cases := []struct {
		program   string
		kind      policy.Kind
		available []string
		want      string
	}{
		// @agentclientprotocol/codex-acp: read-only, workspace-write, agent (auto review), agent-full-access
		{"codex", policy.ReadOnly, []string{"read-only", "workspace-write", "agent", "agent-full-access"}, "read-only"},
		{"codex", policy.Workspace, []string{"read-only", "workspace-write", "agent", "agent-full-access"}, "workspace-write"},
		// not plan mode: it blocks MegooColab's MCP tools (submit_design, submit_answer, ...); read-only is enforced by
		// the runner's permission policy, the removed edit tools and the R1 repository check
		{"claude_code", policy.ReadOnly, []string{"default", "plan"}, "default"},
		{"claude_code", policy.ReadOnly, []string{"plan"}, ""},
		{"claude_code", policy.Workspace, []string{"default", "plan"}, "default"},
		{"codex", policy.ReadOnly, []string{"auto"}, ""},
		{"nope", policy.ReadOnly, []string{"plan"}, ""},
	}
	for _, c := range cases {
		if got := ModeFor(c.program, c.kind, c.available); got != c.want {
			t.Errorf("ModeFor(%s,%s,%v) = %q, want %q", c.program, c.kind, c.available, got, c.want)
		}
	}
}

func TestDefaultSpecs(t *testing.T) {
	s, err := forOS("linux", "claude_code", noEnv, lookAll, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	if s.Command != "npx" || !reflect.DeepEqual(s.Args, []string{"-y", "@agentclientprotocol/claude-agent-acp@0.120.1"}) {
		t.Fatalf("claude spec = %+v", s)
	}
	s, _ = forOS("linux", "codex", noEnv, lookAll, t.TempDir())
	if s.Command != "npx" || !reflect.DeepEqual(s.Args, []string{"-y", "@agentclientprotocol/codex-acp@2.18.0"}) {
		t.Fatalf("codex spec = %+v", s)
	}
	for _, program := range []string{ClaudeCode, Codex} {
		s, _ := forOS("linux", program, noEnv, lookAll, t.TempDir())
		if len(s.Files) != 0 {
			t.Fatalf("%s files = %+v, want none", program, s.Files)
		}
	}
	if _, err := forOS("linux", "other", noEnv, lookAll, t.TempDir()); err == nil {
		t.Fatal("unknown program must fail")
	}
}

// A run ends with the agent's turn, and a background command ends with it, unread: Claude Code keeps every command
// in the foreground, with room for an hour-long test suite.
func TestClaudeCodeKeepsLongCommandsInTheForeground(t *testing.T) {
	want := []string{"CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1", "BASH_DEFAULT_TIMEOUT_MS=1800000", "BASH_MAX_TIMEOUT_MS=10800000"}
	for _, goos := range []string{"linux", "windows"} {
		s, err := forOS(goos, "claude_code", noEnv, lookAll, t.TempDir())
		if err != nil {
			t.Fatal(err)
		}
		if !reflect.DeepEqual(s.Env, want) {
			t.Fatalf("%s: claude env = %v, want %v", goos, s.Env, want)
		}
	}
	s, _ := forOS("linux", "codex", noEnv, lookAll, t.TempDir())
	if len(s.Env) != 0 {
		t.Fatalf("codex env = %v, want none", s.Env)
	}
}

func TestWindowsUsesNpxCmd(t *testing.T) {
	s, err := forOS("windows", "codex", noEnv, lookAll, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	if s.Command != "npx.cmd" {
		t.Fatalf("command = %q", s.Command)
	}
}

func TestOverrideEnv(t *testing.T) {
	env := func(k string) string {
		switch k {
		case "MEGOO_ADAPTER_CLAUDE_CODE":
			return `"C:\Program Files\fake agent.exe" --scenario  "a b" plain`
		case "MEGOO_ADAPTER_CODEX":
			return "/bin/fake"
		}
		return ""
	}
	s, err := forOS("windows", "claude_code", env, lookAll, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	if s.Command != `C:\Program Files\fake agent.exe` || !reflect.DeepEqual(s.Args, []string{"--scenario", "a b", "plain"}) {
		t.Fatalf("spec = %+v", s)
	}
	s, _ = forOS("linux", "codex", env, lookAll, t.TempDir())
	if s.Command != "/bin/fake" || len(s.Args) != 0 {
		t.Fatalf("spec = %+v", s)
	}
}

func TestOverrideEnvUnterminatedQuote(t *testing.T) {
	env := func(string) string { return `"oops` }
	if _, err := forOS("linux", "codex", env, lookAll, t.TempDir()); err == nil {
		t.Fatal("expected error")
	}
}

func lookAll(string) (string, error) { return "", nil }

func lookOnly(name string) func(string) (string, error) {
	return func(s string) (string, error) {
		if s == name {
			return s, nil
		}
		return "", exec.ErrNotFound
	}
}

func TestWindowsNpxFallback(t *testing.T) {
	s, err := forOS("windows", "codex", noEnv, lookOnly("npx.cmd"), t.TempDir())
	if err != nil || s.Command != "npx.cmd" {
		t.Fatalf("only npx.cmd present: %+v %v", s, err)
	}
	s, err = forOS("windows", "codex", noEnv, lookOnly("npx.exe"), t.TempDir())
	if err != nil || s.Command != "npx" {
		t.Fatalf("only npx.exe present: %+v %v", s, err)
	}
}

func TestSessionMetaPlugins(t *testing.T) {
	opts := SessionMeta("claude_code", policy.ReadOnly, "/cache/hub-plugin")["claudeCode"].(map[string]any)["options"].(map[string]any)
	want := []map[string]any{{"type": "local", "path": "/cache/hub-plugin"}}
	if !reflect.DeepEqual(opts["plugins"], want) {
		t.Fatalf("plugins = %#v", opts["plugins"])
	}
	if src, _ := opts["settingSources"].([]string); src == nil || len(src) != 0 {
		t.Fatalf("settingSources = %#v", opts["settingSources"])
	}
	none := SessionMeta("claude_code", policy.ReadOnly, "")["claudeCode"].(map[string]any)["options"].(map[string]any)
	if _, ok := none["plugins"]; ok {
		t.Fatal("plugins without a plugin dir")
	}
}

func TestSpecWriteFiles(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "omp")
	path := filepath.Join(dir, "overlay.yml")
	if err := (Spec{Files: []File{{Path: path, Content: "old"}}}).WriteFiles(); err != nil {
		t.Fatal(err)
	}
	if err := (Spec{Files: []File{{Path: path, Content: "new"}}}).WriteFiles(); err != nil {
		t.Fatal(err)
	}
	b, err := os.ReadFile(path)
	if err != nil || string(b) != "new" {
		t.Fatalf("content = %q, %v", b, err)
	}
}

// OMP runs start in parallel: a file that already holds its content is left alone, never emptied while one is read.
func TestSpecWriteFilesLeavesAnEqualFileAlone(t *testing.T) {
	path := filepath.Join(t.TempDir(), "overlay.yml")
	if err := os.WriteFile(path, []byte("same"), 0o444); err != nil {
		t.Fatal(err)
	}
	if err := (Spec{Files: []File{{Path: path, Content: "same"}}}).WriteFiles(); err != nil {
		t.Fatalf("the equal file was written again: %v", err)
	}
}
