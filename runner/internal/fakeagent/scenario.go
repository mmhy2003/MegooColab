package main

import (
	"encoding/json"
	"fmt"
	"os"
	"strings"
)

// Step is one scripted action. Exactly one field is set.
type Step struct {
	Say         *string     `json:"say,omitempty"`
	SayEnv      *string     `json:"say_env,omitempty"` // says the value of this environment variable (tests)
	Plan        [][]string  `json:"plan,omitempty"`
	Tool        *ToolStep   `json:"tool,omitempty"`
	Write       *FileStep   `json:"write,omitempty"`
	Read        *FileStep   `json:"read,omitempty"`
	Exec        *ExecStep   `json:"exec,omitempty"`
	Eval        *EvalStep   `json:"eval,omitempty"`
	DirectWrite *FileStep   `json:"direct_write,omitempty"`
	SleepMS     *int        `json:"sleep_ms,omitempty"`
	Stop        *string     `json:"stop,omitempty"`
	Commit      *CommitStep `json:"commit,omitempty"`
	ReportFile  *PathStep   `json:"report_file,omitempty"`
	McpCall     *McpStep    `json:"mcp_call,omitempty"`
	Run         *RunStep    `json:"run,omitempty"`
	// AwaitSteerMS waits up to this long for a steer (_session/steering), then
	// says "steered: " and the steer's last line (without its "> "). It goes on
	// when none arrives.
	AwaitSteerMS *int `json:"await_steer_ms,omitempty"`
	// PromptError fails the prompt with a JSON-RPC error carrying this message, as an agent whose model call
	// failed does (OMP with a provider's HTTP 402).
	PromptError *string `json:"prompt_error,omitempty"`
	// Exit ends the agent's process with this code in the middle of the prompt: the connection drops.
	Exit *int `json:"exit,omitempty"`

	// IfPromptContains makes the step a conditional block: Then runs only when
	// the current turn's prompt contains the text. One scenario can so drive
	// several turns.
	IfPromptContains *string `json:"if_prompt_contains,omitempty"`
	Then             []Step  `json:"then,omitempty"`
}

// McpStep calls a tool on the session's HTTP MCP server.
type McpStep struct {
	Tool string         `json:"tool"`
	Args map[string]any `json:"args"`
}

// expand flattens conditional blocks against the turn's prompt text.
func expand(steps []Step, prompt string) []Step {
	var out []Step
	for _, st := range steps {
		if st.IfPromptContains != nil {
			if strings.Contains(prompt, *st.IfPromptContains) {
				out = append(out, expand(st.Then, prompt)...)
			}
			continue
		}
		out = append(out, st)
	}
	return out
}

// CommitStep runs `git commit --allow-empty -m Message` in the agent's cwd;
// with All, `git add -A` first, so every change is committed.
type CommitStep struct {
	Message string `json:"message"`
	All     bool   `json:"all,omitempty"`
}

// RunStep runs Args[0] with the rest as its arguments in the agent's cwd, with
// the agent's environment and no permission request (like a commit).
type RunStep struct {
	Args []string `json:"args"`
}

// PathStep names a file (relative to the agent's cwd) to look at.
type PathStep struct {
	Path string `json:"path"`
}

type ToolStep struct {
	Kind  string `json:"kind"`
	Title string `json:"title"`
	Path  string `json:"path"`
}

type FileStep struct {
	Path    string `json:"path"`
	Content string `json:"content"`
}

type ExecStep struct {
	Command string `json:"command"`
}

// EvalStep asks to run Code like OMP's eval tool: kind execute, title "eval",
// the code as raw input and no command.
type EvalStep struct {
	Code string `json:"code"`
}

// typeName is the step's report label.
func (s Step) typeName() string {
	switch {
	case s.Say != nil:
		return "say"
	case s.SayEnv != nil:
		return "say_env"
	case s.Plan != nil:
		return "plan"
	case s.Tool != nil:
		return "tool"
	case s.Write != nil:
		return "write"
	case s.Read != nil:
		return "read"
	case s.Exec != nil:
		return "exec"
	case s.Eval != nil:
		return "eval"
	case s.DirectWrite != nil:
		return "direct_write"
	case s.SleepMS != nil:
		return "sleep"
	case s.Stop != nil:
		return "stop"
	case s.Commit != nil:
		return "commit"
	case s.ReportFile != nil:
		return "report_file"
	case s.McpCall != nil:
		return "mcp_call"
	case s.Run != nil:
		return "run"
	case s.AwaitSteerMS != nil:
		return "await_steer"
	case s.PromptError != nil:
		return "prompt_error"
	case s.Exit != nil:
		return "exit"
	}
	return "unknown"
}

// loadScenario reads the variable name (FAKEAGENT_SCENARIO when empty): a JSON
// array of steps.
func loadScenario(name string) ([]Step, error) {
	if name == "" {
		name = "FAKEAGENT_SCENARIO"
	}
	raw := os.Getenv(name)
	if raw == "" {
		return nil, nil
	}
	var steps []Step
	if err := json.Unmarshal([]byte(raw), &steps); err != nil {
		return nil, fmt.Errorf("%s: %w", name, err)
	}
	return steps, nil
}

// StepResult is one entry of the report's "steps" array.
type StepResult struct {
	Type    string `json:"type"`
	Outcome string `json:"outcome,omitempty"` // tool/exec: allowed | rejected | cancelled; mcp_call also blocked (plan mode); run: exit:<code>
	OK      *bool  `json:"ok,omitempty"`      // write
	Error   string `json:"error,omitempty"`
	Length  *int   `json:"length,omitempty"`  // read: characters read, not the content
	Exists  *bool  `json:"exists,omitempty"`  // report_file
	Content string `json:"content,omitempty"` // report_file: the file's text, if it exists; run: the output, cut to 4,000 bytes
	Tool    string `json:"tool,omitempty"`    // mcp_call
	Result  string `json:"result,omitempty"`  // mcp_call: the tool result as JSON
}

// Report is written to FAKEAGENT_REPORT on exit.
type Report struct {
	Initialize InitSummary     `json:"initialize"`
	Cwd        string          `json:"cwd"`
	Meta       json.RawMessage `json:"meta"`
	ModesSet   []string        `json:"modes_set"`
	ModelsSet  []string        `json:"models_set"`
	EffortsSet []string        `json:"efforts_set"`
	// the model and effort the first turn was prompted on
	PromptModel  string       `json:"prompt_model,omitempty"`
	PromptEffort string       `json:"prompt_effort,omitempty"`
	Steps        []StepResult `json:"steps"`
	Cancelled    bool         `json:"cancelled"`

	Prompts       []string        `json:"prompts"`        // the text of every turn
	SessionEvents []string        `json:"session_events"` // new:<id> | load:<id> | resume:<id>
	Replayed      int             `json:"replayed"`       // history updates sent while loading
	McpServers    json.RawMessage `json:"mcp_servers"`    // what the last session request carried
	Steers        []string        `json:"steers"`         // the text of every steer injected into a turn
	Images        []ImageSeen     `json:"images"`         // image blocks received in prompts and steers
}

// ImageSeen is one image block the agent was given.
type ImageSeen struct {
	Mime  string `json:"mime"`
	Bytes int    `json:"bytes"`
	Where string `json:"where"` // "prompt" | "steer"
}

type InitSummary struct {
	ProtocolVersion int    `json:"protocol_version"`
	ClientName      string `json:"client_name,omitempty"`
	ClientVersion   string `json:"client_version,omitempty"`
	FSRead          bool   `json:"fs_read"`
	FSWrite         bool   `json:"fs_write"`
	Terminal        bool   `json:"terminal"`
}
