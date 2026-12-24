// Package acpclient is the runner's ACP client: it answers an agent's permission
// and file requests according to a policy and reports metadata only (never code)
// about what the agent does.
package acpclient

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"time"
	"unicode"

	"github.com/coder/acp-go-sdk"
	"github.com/mmhy2003/megoocolab/runner/internal/adapters"
	"github.com/mmhy2003/megoocolab/runner/internal/mask"
	"github.com/mmhy2003/megoocolab/runner/internal/policy"
	"github.com/mmhy2003/megoocolab/runner/internal/tools"
)

// DefaultFlushInterval is how often buffered agent message text is sent.
const DefaultFlushInterval = 1500 * time.Millisecond

// EmitFunc receives one run update. kind and data follow the server's
// allow-list. It is called with the client's lock held, in order, so it must
// not call back into the Client.
type EmitFunc func(kind string, data map[string]any)

// Option configures a Client.
type Option func(*Client)

// WithFlushInterval overrides the message coalescing interval (for tests).
func WithFlushInterval(d time.Duration) Option { return func(c *Client) { c.interval = d } }

// WithMasks makes the client replace the run's token and secrets in everything it
// reports, before any cut to a length limit, so a cut can never leave part of one.
func WithMasks(masks mask.Set) Option { return func(c *Client) { c.masks = masks } }

// WithSafeMcpServers allows the tools of these Tool Hub MCP servers in every policy: their owner marked
// them safe in read-only runs (they only read). Any other MCP tool keeps the policy's decision.
func WithSafeMcpServers(names []string) Option {
	return func(c *Client) {
		for _, n := range names {
			c.safeMcp = append(c.safeMcp, tools.MCPToolTitle(n))
		}
	}
}

// The paths through which OMP's model reaches MegooColab's tools when they are not direct tools: the megoocolab
// global in its eval tool, and the mcp-megoocolab command in bash.
const (
	IndirectEval    = "eval"
	IndirectCommand = "mcp-megoocolab"
)

// WithIndirectMcpDenied calls f with the path (IndirectEval or IndirectCommand) each time the policy denies a call
// of MegooColab's tools through one of them. It is called without the client's lock held.
func WithIndirectMcpDenied(f func(path string)) Option {
	return func(c *Client) { c.onIndirectDenied = f }
}

// indirectMcpPath is the indirect path a tool call takes to MegooColab's tools, or "" for any other call.
func indirectMcpPath(kind acp.ToolKind, command string, rawInput any) string {
	if kind != acp.ToolKindExecute {
		return ""
	}
	if rest, ok := strings.CutPrefix(strings.TrimSpace(command), IndirectCommand); ok {
		if rest == "" || unicode.IsSpace(rune(rest[0])) {
			return IndirectCommand
		}
		return ""
	}
	if command == "" {
		if in, ok := rawInput.(map[string]any); ok {
			if code, ok := in["code"].(string); ok && strings.Contains(code, "megoocolab.") {
				return IndirectEval
			}
		}
	}
	return ""
}

type toolInfo struct {
	kind    acp.ToolKind
	command string
	title   string
}

// Client implements acp.Client.
type Client struct {
	pol      policy.Policy
	root     string
	emit     EmitFunc
	interval time.Duration
	masks    mask.Set
	safeMcp  []*regexp.Regexp // titles of Tool Hub MCP tools safe in read-only runs

	onIndirectDenied func(path string)

	mu        sync.Mutex // guards everything below and serializes emit
	msg       strings.Builder
	timer     *time.Timer
	tools     map[acp.ToolCallId]*toolInfo
	replaying bool // a session/load is in flight: updates are replayed history
	active    bool // the agent sent a message, a plan or a tool call (not replayed)
}

var _ acp.Client = (*Client)(nil)

// New returns a client that enforces pol on files under root and reports through emit.
func New(pol policy.Policy, root string, emit func(kind string, data map[string]any), opts ...Option) *Client {
	c := &Client{pol: pol, root: root, emit: emit, interval: DefaultFlushInterval, tools: map[acp.ToolCallId]*toolInfo{}}
	for _, o := range opts {
		o(c)
	}
	return c
}

// Active reports whether the agent sent a message, a plan or a tool call since the client was made. Replayed
// history and blank text don't count.
func (c *Client) Active() bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.active
}

func (c *Client) markActive() {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.active = true
}

// SetReplaying switches the dropping of session/update. It is on while a
// session/load is in flight: the agent replays the old conversation as updates,
// and none of that is a run update.
func (c *Client) SetReplaying(on bool) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.replaying = on
}

// scrub replaces the run's token and secrets in s.
func (c *Client) scrub(s string) string { return c.masks.Replace(s) }

// display is displayTitle of a tool call with the secret removed first. The
// policy decides on the raw text; only what is reported is scrubbed.
func (c *Client) display(kind acp.ToolKind, title, command string) string {
	return displayTitle(kind, c.scrub(title), c.scrub(command))
}

// Flush sends any buffered agent message text. The run manager calls it when a
// prompt turn ends.
func (c *Client) Flush() {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.flushLocked()
}

func (c *Client) flushLocked() {
	if c.timer != nil {
		c.timer.Stop()
		c.timer = nil
	}
	text := c.msg.String()
	c.msg.Reset()
	if strings.TrimSpace(text) == "" {
		return
	}
	runes := []rune(text)
	for len(runes) > 0 {
		n := min(len(runes), maxText)
		c.emit("message", map[string]any{"text": string(runes[:n])})
		runes = runes[n:]
	}
}

// emitLocked sends an update after any pending message text, keeping order.
func (c *Client) emitLocked(kind string, data map[string]any) {
	c.flushLocked()
	c.emit(kind, data)
}

func (c *Client) send(kind string, data map[string]any) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.emitLocked(kind, data)
}

func (c *Client) addMessage(text string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.msg.WriteString(text)
	if c.timer == nil {
		c.timer = time.AfterFunc(c.interval, c.Flush)
	}
}

// megooColabMcpTitle is how Codex's adapter titles a call of one of MegooColab's MCP tools: "mcp.<server>.<tool>".
var megooColabMcpTitle = regexp.MustCompile(`^mcp\.` + regexp.QuoteMeta(adapters.McpServerName) + `\.[A-Za-z0-9_]+$`)

// megooColabMcpCall: Codex asks before every MCP tool call (kind "execute", no command, flagged
// _meta.is_mcp_tool_approval). MegooColab's own tools are scoped by the run token on the server, so they are
// allowed in every policy, as Claude Code's are pre-approved in its session options (adapters.SessionMeta).
// The flag, an empty command and the exact title must all hold, so no shell command can pass for one.
func megooColabMcpCall(p acp.RequestPermissionRequest, title, command string) bool {
	flagged, _ := p.Meta["is_mcp_tool_approval"].(bool)
	return flagged && command == "" && megooColabMcpTitle.MatchString(title)
}

// safeMcpCall: a call of a Tool Hub MCP tool marked safe. Claude Code asks with kind "other" and the tool's
// name as title; Codex with the flag, no command and "mcp.<server>.<tool>". No shell command can pass for one.
func (c *Client) safeMcpCall(p acp.RequestPermissionRequest, kind acp.ToolKind, title, command string) bool {
	if command != "" {
		return false
	}
	flagged, _ := p.Meta["is_mcp_tool_approval"].(bool)
	for _, re := range c.safeMcp {
		if !re.MatchString(title) {
			continue
		}
		if strings.HasPrefix(title, "mcp__") && kind == acp.ToolKindOther || strings.HasPrefix(title, "mcp.") && flagged {
			return true
		}
	}
	return false
}

// RequestPermission answers by policy: allow_once or reject_once, whichever the
// agent offers. A standing approval (allow_always) is never given. With no
// suitable option the outcome is "cancelled", never an approval.
func (c *Client) RequestPermission(_ context.Context, p acp.RequestPermissionRequest) (acp.RequestPermissionResponse, error) {
	kind := acp.ToolKindOther
	if p.ToolCall.Kind != nil {
		kind = *p.ToolCall.Kind
	}
	title := ""
	if p.ToolCall.Title != nil {
		title = *p.ToolCall.Title
	}
	command := commandOf(p.ToolCall.RawInput)
	c.mu.Lock()
	if known := c.tools[p.ToolCall.ToolCallId]; known != nil { // kind and title may be omitted; the command never is borrowed: decide on this request's own
		if p.ToolCall.Kind == nil {
			kind = known.kind
		}
		if title == "" {
			title = known.title
		}
	}
	c.mu.Unlock()
	locations := make([]string, 0, len(p.ToolCall.Locations))
	for _, l := range p.ToolCall.Locations {
		locations = append(locations, l.Path)
	}

	d := c.pol.CheckTool(kind, title, locations, command)
	if megooColabMcpCall(p, title, command) {
		d = policy.Decision{Allow: true, Reason: "MegooColab's own MCP tool, scoped by the run token"}
	} else if c.safeMcpCall(p, kind, title, command) {
		d = policy.Decision{Allow: true, Reason: "Tool Hub MCP marked safe in read-only runs"}
	}
	want := acp.PermissionOptionKindRejectOnce
	if d.Allow {
		want = acp.PermissionOptionKindAllowOnce
	}
	var option *acp.PermissionOption
	for i := range p.Options {
		if p.Options[i].Kind == want {
			option = &p.Options[i]
			break
		}
	}
	reason := d.Reason
	if option == nil && d.Allow {
		d = policy.Decision{Allow: false}
		reason = "no allow-once option offered"
	}

	c.mu.Lock()
	c.emitLocked("permission", permissionData(kind, c.display(kind, title, command), d.Allow, c.scrub(reason)))
	if d.Allow && kind == acp.ToolKindExecute {
		if base := policy.FirstTokenBase(c.scrub(command)); base != "" {
			c.emit("command", map[string]any{"command": truncate(base, 100)})
		}
	}
	c.mu.Unlock()

	if !d.Allow && c.onIndirectDenied != nil {
		if path := indirectMcpPath(kind, command, p.ToolCall.RawInput); path != "" {
			c.onIndirectDenied(path)
		}
	}
	if option == nil {
		return acp.RequestPermissionResponse{Outcome: acp.NewRequestPermissionOutcomeCancelled()}, nil
	}
	return acp.RequestPermissionResponse{Outcome: acp.NewRequestPermissionOutcomeSelected(option.OptionId)}, nil
}

// ReadTextFile serves a read inside the worktree.
func (c *Client) ReadTextFile(_ context.Context, p acp.ReadTextFileRequest) (acp.ReadTextFileResponse, error) {
	if d := c.pol.CheckRead(p.Path); !d.Allow {
		return acp.ReadTextFileResponse{}, errors.New("read denied: " + d.Reason)
	}
	real, ok := c.pol.ResolveRead(p.Path) // the worktree, or a folder the run may read (its images)
	if !ok {
		return acp.ReadTextFileResponse{}, errors.New("read denied: outside the worktree")
	}
	b, err := os.ReadFile(real)
	if err != nil {
		return acp.ReadTextFileResponse{}, err
	}
	content := string(b)
	if p.Line != nil || p.Limit != nil {
		lines := strings.SplitAfter(content, "\n")
		if lines[len(lines)-1] == "" {
			lines = lines[:len(lines)-1]
		}
		start := 0
		if p.Line != nil && *p.Line > 1 {
			start = *p.Line - 1
		}
		start = min(start, len(lines))
		end := len(lines)
		if p.Limit != nil && *p.Limit >= 0 {
			end = min(end, start+*p.Limit)
		}
		content = strings.Join(lines[start:end], "")
	}
	return acp.ReadTextFileResponse{Content: content}, nil
}

// WriteTextFile writes inside the worktree if the policy allows it. A denial is
// reported as a permission update; a write as a file_change with counts only.
func (c *Client) WriteTextFile(_ context.Context, p acp.WriteTextFileRequest) (acp.WriteTextFileResponse, error) {
	rel, inside := policy.Relative(c.root, p.Path)
	shown := c.scrub(rel)
	if !inside {
		shown = "(outside the worktree)"
	}
	d := c.pol.CheckWrite(p.Path)
	real, ok := policy.InsideRoot(c.root, p.Path)
	if d.Allow && !ok { // a policy that allows paths the root check refuses is a bug: fail closed
		d = policy.Decision{Reason: "outside the worktree: write denied"}
	}
	if !d.Allow {
		c.send("permission", permissionData(acp.ToolKindEdit, "Write "+shown, false, d.Reason))
		return acp.WriteTextFileResponse{}, errors.New("write denied: " + d.Reason)
	}

	var old string
	if b, err := os.ReadFile(real); err == nil {
		old = string(b)
	} else if !errors.Is(err, os.ErrNotExist) {
		return acp.WriteTextFileResponse{}, err
	}
	if err := os.MkdirAll(filepath.Dir(real), 0o755); err != nil {
		return acp.WriteTextFileResponse{}, err
	}
	if err := os.WriteFile(real, []byte(p.Content), 0o644); err != nil {
		return acp.WriteTextFileResponse{}, err
	}
	added, removed := lineCounts(old, p.Content)
	c.send("file_change", fileChangeData(rel, added, removed))
	return acp.WriteTextFileResponse{}, nil
}

// SessionUpdate maps what the agent reports to metadata. Message text is
// buffered; plans and tool calls go out as they come. Content blocks, diffs,
// raw input and raw output are never read into any update.
func (c *Client) SessionUpdate(_ context.Context, n acp.SessionNotification) error {
	c.mu.Lock()
	drop := c.replaying
	c.mu.Unlock()
	if drop {
		return nil
	}
	u := n.Update
	switch {
	case u.AgentMessageChunk != nil:
		if t := u.AgentMessageChunk.Content.Text; t != nil {
			if strings.TrimSpace(t.Text) != "" {
				c.markActive()
			}
			c.addMessage(t.Text)
		}
	case u.Plan != nil:
		c.markActive()
		entries := make([]acp.PlanEntry, len(u.Plan.Entries))
		for i, e := range u.Plan.Entries {
			e.Content = c.scrub(e.Content)
			entries[i] = e
		}
		c.send("plan", map[string]any{"entries": planEntries(entries)})
	case u.ToolCall != nil:
		tc := u.ToolCall
		info := &toolInfo{kind: tc.Kind, command: commandOf(tc.RawInput), title: tc.Title}
		c.mu.Lock()
		c.active = true
		c.tools[tc.ToolCallId] = info
		c.emitLocked("tool", toolData(info.kind, c.display(info.kind, info.title, info.command), tc.Status))
		c.mu.Unlock()
	case u.ToolCallUpdate != nil:
		c.toolUpdate(u.ToolCallUpdate)
	}
	return nil
}

func (c *Client) toolUpdate(tu *acp.SessionToolCallUpdate) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.active = true
	info := c.tools[tu.ToolCallId]
	if info == nil {
		info = &toolInfo{kind: acp.ToolKindOther}
		c.tools[tu.ToolCallId] = info
	}
	changed := false
	if tu.Kind != nil {
		info.kind, changed = *tu.Kind, true
	}
	if tu.Title != nil {
		info.title, changed = *tu.Title, true
	}
	if cmd := commandOf(tu.RawInput); cmd != "" {
		info.command = cmd
	}
	var status acp.ToolCallStatus
	if tu.Status != nil {
		status, changed = *tu.Status, true
	}
	if !changed { // content / raw output only: nothing to report
		return
	}
	c.emitLocked("tool", toolData(info.kind, c.display(info.kind, info.title, info.command), status))
}

func (c *Client) CreateTerminal(context.Context, acp.CreateTerminalRequest) (acp.CreateTerminalResponse, error) {
	return acp.CreateTerminalResponse{}, errNotSupported
}

func (c *Client) KillTerminal(context.Context, acp.KillTerminalRequest) (acp.KillTerminalResponse, error) {
	return acp.KillTerminalResponse{}, errNotSupported
}

func (c *Client) TerminalOutput(context.Context, acp.TerminalOutputRequest) (acp.TerminalOutputResponse, error) {
	return acp.TerminalOutputResponse{}, errNotSupported
}

func (c *Client) ReleaseTerminal(context.Context, acp.ReleaseTerminalRequest) (acp.ReleaseTerminalResponse, error) {
	return acp.ReleaseTerminalResponse{}, errNotSupported
}

func (c *Client) WaitForTerminalExit(context.Context, acp.WaitForTerminalExitRequest) (acp.WaitForTerminalExitResponse, error) {
	return acp.WaitForTerminalExitResponse{}, errNotSupported
}
