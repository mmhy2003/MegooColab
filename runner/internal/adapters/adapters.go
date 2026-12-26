// Package adapters knows how to launch the Claude Code and Codex ACP adapters
// and OMP (which speaks ACP itself), and how to start their sessions with the
// policy applied.
package adapters

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"

	"github.com/mmhy2003/megoocolab/runner/internal/policy"
)

const (
	ClaudeCode = "claude_code"
	Codex      = "codex"
	Omp        = "omp"
)

// Spec is how to start an adapter process.
type Spec struct {
	Program string
	Command string
	Args    []string
	Env     []string
	Files   []File // written before every start
}

// File is a file the adapter reads, written by the runner before the adapter starts.
type File struct{ Path, Content string }

// WriteFiles writes the spec's files, creating their directories. A file that already holds its content is left
// alone: runs start in parallel, and writing it again would empty it for a moment while another adapter reads it.
func (s Spec) WriteFiles() error {
	for _, f := range s.Files {
		if b, err := os.ReadFile(f.Path); err == nil && string(b) == f.Content {
			continue
		}
		if err := os.MkdirAll(filepath.Dir(f.Path), 0o755); err != nil {
			return err
		}
		if err := os.WriteFile(f.Path, []byte(f.Content), 0o644); err != nil {
			return err
		}
	}
	return nil
}

// OmpOverlay is the runner's config overlay for OMP (omp acp --config). It overrides the person's own and the
// repository's config: every enabled tool, MegooColab's MCP tools included, is a direct tool instead of a command
// in bash or eval (tools.commands), and MCP tools are not grouped under one namespace (mcp.namespaceThreshold).
const OmpOverlay = "tools:\n  commands: false\nmcp:\n  namespaceThreshold: 0\n"

// OmpOverlayPath is where the overlay is written under the runner's cache root.
func OmpOverlayPath(cacheRoot string) string {
	return filepath.Join(cacheRoot, "omp", "overlay.yml")
}

// For returns the launch spec for a program. The environment variable
// MEGOO_ADAPTER_<PROGRAM> (a full command line) replaces the command; tests
// and the end-to-end run use it to start a fake agent.
func For(program string) (Spec, error) {
	dir, err := os.UserCacheDir()
	if err != nil {
		return Spec{}, fmt.Errorf("adapters: cannot find the cache directory: %w", err)
	}
	return forOS(runtime.GOOS, program, os.Getenv, exec.LookPath, filepath.Join(dir, "megoocolab"))
}

// claudeEnv keeps Claude Code's commands in the foreground. A run ends with the agent's turn, and a command left
// running in the background ends with it: its result is never read, and the step is left unfinished. So background
// commands are off (a command that reaches its time limit is stopped, not moved to the background), and a single
// command may run for up to 3 hours (30 minutes when the agent sets no limit), room for a long test suite.
// The adapter passes its own environment on to Claude Code.
var claudeEnv = []string{"CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1", "BASH_DEFAULT_TIMEOUT_MS=1800000", "BASH_MAX_TIMEOUT_MS=10800000"}

func forOS(goos, program string, getenv func(string) string, lookPath func(string) (string, error), cacheRoot string) (Spec, error) {
	var pkg string
	var env []string
	switch program {
	case ClaudeCode:
		pkg = "@agentclientprotocol/claude-agent-acp@0.120.1"
		env = append([]string(nil), claudeEnv...)
	case Codex:
		pkg = "@agentclientprotocol/codex-acp@2.18.0" // replaces the deprecated @zed-industries/codex-acp
	case Omp:
	default:
		return Spec{}, fmt.Errorf("adapters: unknown program %q", program)
	}
	if line := getenv("MEGOO_ADAPTER_" + strings.ToUpper(program)); line != "" {
		words, err := splitCommandLine(line)
		if err != nil {
			return Spec{}, fmt.Errorf("adapters: MEGOO_ADAPTER_%s: %w", strings.ToUpper(program), err)
		}
		if len(words) == 0 {
			return Spec{}, fmt.Errorf("adapters: MEGOO_ADAPTER_%s is empty", strings.ToUpper(program))
		}
		return Spec{Program: program, Command: words[0], Args: words[1:], Env: env}, nil
	}
	if program == Omp {
		// omp serves ACP itself. "write" overrides the person's own approval settings (a global yolo included): every
		// command asks through session/request_permission, deletes and moves ask with their paths, new and edited
		// files are written through the runner's fs/write_text_file, so the runner's policy decides them all, and
		// MCP tools are in the write tier, which "write" approves by itself. The overlay turns the tool commands
		// (mcp-megoocolab in bash, the megoocolab global in eval) and the MCP namespace off, so MegooColab's tools
		// are direct tools (mcp__megoocolab_submit_answer) that a read-only run can call (checked with omp 19.8.9,
		// internal/jobs/omp_live_test.go). always-ask is no good: it asks for writes and MCP calls by ACP
		// elicitation, which the runner does not offer, so OMP denies every file write and MCP call (seen with
		// omp 18.15.0).
		overlay, err := filepath.Abs(OmpOverlayPath(cacheRoot))
		if err != nil {
			return Spec{}, fmt.Errorf("adapters: %w", err)
		}
		return Spec{
			Program: program, Command: "omp", Args: []string{"acp", "--approval-mode", "write", "--config", overlay},
			Files: []File{{Path: overlay, Content: OmpOverlay}},
		}, nil
	}
	npx := "npx"
	if goos == "windows" {
		npx = "npx.cmd"
		// Some Node installs on Windows (nvm-style) ship npx.exe and no npx.cmd.
		if _, err := lookPath(npx); err != nil {
			npx = "npx"
		}
	}
	return Spec{Program: program, Command: npx, Args: []string{"-y", pkg}, Env: env}, nil
}

// splitCommandLine splits on whitespace; double quotes group a segment (so
// Windows paths with spaces work) and are removed. No escapes are interpreted.
func splitCommandLine(s string) ([]string, error) {
	var words []string
	var cur strings.Builder
	inWord, inQuote := false, false
	for _, r := range s {
		switch {
		case r == '"':
			inQuote, inWord = !inQuote, true
		case !inQuote && (r == ' ' || r == '\t'):
			if inWord {
				words = append(words, cur.String())
				cur.Reset()
				inWord = false
			}
		default:
			cur.WriteRune(r)
			inWord = true
		}
	}
	if inQuote {
		return nil, fmt.Errorf("unterminated quote")
	}
	if inWord {
		words = append(words, cur.String())
	}
	return words, nil
}

// McpServerName is how MegooColab's MCP server is named inside the agent.
const McpServerName = "megoocolab"

// SessionMeta is the _meta sent with session/new. For Claude Code it cuts off
// the developer's own settings, pre-approves MegooColab's own MCP tools,
// read-only, removes the edit tools, and with pluginDir hands it the Tool Hub's
// skills as a local plugin (tools.SyncPlugin).
func SessionMeta(program string, p policy.Kind, pluginDir string) map[string]any {
	if program != ClaudeCode {
		return nil
	}
	opts := map[string]any{
		"settingSources":                  []string{},
		"allowDangerouslySkipPermissions": false,
		// MegooColab's own tools (submit_design, submit_answer, ask_human, ...): without this, plan mode asks and
		// the read-only policy declines every tool of kind "other". The server scopes each call by the run token.
		"allowedTools": []string{"mcp__" + McpServerName},
	}
	if p == policy.ReadOnly {
		opts["disallowedTools"] = []string{"Edit", "Write", "MultiEdit", "NotebookEdit"}
	}
	if pluginDir != "" {
		opts["plugins"] = []map[string]any{{"type": "local", "path": pluginDir}}
	}
	return map[string]any{"claudeCode": map[string]any{"options": opts}}
}

// ModeFor picks the session mode to set, or "" when none should be set (the
// wanted mode is not among the modes the adapter advertised).
func ModeFor(program string, p policy.Kind, available []string) string {
	want := ""
	switch program {
	case Codex:
		want = map[policy.Kind]string{policy.ReadOnly: "read-only", policy.Workspace: "workspace-write"}[p]
	case ClaudeCode:
		// never "plan": it blocks MegooColab's MCP tools (submit_design, submit_answer, ...). Read-only is enforced
		// by the runner's permission policy, the removed edit tools (SessionMeta) and the R1 repository check.
		want = "default"
	}
	for _, m := range available {
		if m == want {
			return want
		}
	}
	return ""
}
