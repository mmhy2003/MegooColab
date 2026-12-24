// Package jobs runs agent runs end to end: it creates the task worktree,
// launches the agent adapter over ACP with the run's policy, streams
// metadata-only updates to the server and reports how the run ended.
package jobs

import (
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/coder/acp-go-sdk"

	"github.com/mmhy2003/megoocolab/runner/internal/acpclient"
	"github.com/mmhy2003/megoocolab/runner/internal/adapters"
	"github.com/mmhy2003/megoocolab/runner/internal/conn"
	"github.com/mmhy2003/megoocolab/runner/internal/drafts"
	"github.com/mmhy2003/megoocolab/runner/internal/gitstate"
	"github.com/mmhy2003/megoocolab/runner/internal/mask"
	"github.com/mmhy2003/megoocolab/runner/internal/policy"
	"github.com/mmhy2003/megoocolab/runner/internal/protocol"
	"github.com/mmhy2003/megoocolab/runner/internal/startbranch"
	"github.com/mmhy2003/megoocolab/runner/internal/tools"
	"github.com/mmhy2003/megoocolab/runner/internal/worktree"
)

const (
	// earlyCancelLimit bounds the set of run ids cancelled before their run_start arrived.
	earlyCancelLimit = 256
	summaryLimit     = 2000
	errorLimit       = 300
	sessionIDLimit   = 200
	logCap           = 5 << 20
	shutdownWait     = 10 * time.Second
	// reapWait is how long a killed adapter gets to exit before its run moves on.
	reapWait = 5 * time.Second
)

var safeRunID = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]*$`)

// Manager owns the runs of one runner connection.
type Manager struct {
	// Tuning and test hooks; set before Serve.
	LookPath      func(string) (string, error)      // default exec.LookPath
	RunVersion    func(path string) (string, error) // runs `<path> --version`; default exec
	Kill          func(*exec.Cmd)                   // kills the adapter's process tree; default killTree
	CancelGrace   time.Duration                     // wait after session/cancel before killing; default 10 s
	ExitGrace     time.Duration                     // wait for the adapter to exit after a finished turn; default 2 s
	FlushInterval time.Duration                     // message coalescing interval; 0 keeps the default
	LogCap        int                               // bytes of adapter output kept per run log; default 5 MiB
	Executable    func() (string, error)            // this runner's own executable, put first on the agent's PATH; default os.Executable
	Log           io.Writer                         // the runner's own log (failed service removals); default io.Discard
	GraceUnit     time.Duration                     // one second of welcome.grace_seconds; default 1 s
	// Where a run's images are downloaded from (the server's base URL and this runner's token), and with what.
	ServerURL  string
	Token      string
	HTTPClient *http.Client // default: one with a 60 s timeout per image
	// Automatic passes over the worktrees (after each connection's first welcome, on worktrees_check, daily).
	WorktreesAuto     bool
	WorktreeRetention time.Duration
	PassWorktrees     func(context.Context) // default m.passWorktrees

	send      func(any) error
	out       *outbox // a run's messages that wait for the next connection
	cacheRoot string
	toolsMu   sync.Mutex    // one Tool Hub job (push, scan, drift check) at a time
	wtKick    chan struct{} // a pass asked for; capacity 1

	mu       sync.Mutex
	agents   map[string]protocol.WelcomeAgent
	order    []string // agent ids in welcome order
	runs     map[string]*run
	early    []string // run ids cancelled before they started, oldest first
	reported map[string]string
	efforts  efforts           // each program's models' effort levels, learned on its first run
	starts   *starts           // each program's starting model, kept in the cache
	versions map[string]string // `--version` output by program path, size and time: run once per file

	// roReport: the last welcome asked for agent_status.read_only_tools. ompBlocked is the `omp --version` output
	// of an OMP seen asking for MegooColab's tools through an indirect path in a read-only run ("" for none).
	roReport   bool
	ompBlocked string

	closed   bool
	gen      int           // connection generation; bumped by StopAll
	ended    int           // highest connection number known to be lost
	grace    time.Duration // the server's grace period from the last welcome; 0 means none
	heldSent int           // the connection runs_held was last sent on
	// holdTimer stops the held runs when no welcome comes within the grace period; holdID tells a stale one apart.
	holdTimer *time.Timer
	holdID    int
	// wtWelcomed is the connection whose welcome last asked for a pass; keptWhy is each kept worktree's last
	// logged reason, by path; wtErr is the last pass's server error, logged once.
	wtWelcomed int
	keptWhy    map[string]string
	wtErr      string
	wg         sync.WaitGroup
}

// New builds a manager. send writes a message to the server (conn.Client.Send).
func New(send func(any) error, cacheRoot string) *Manager {
	gitstate.SetHooksDir(filepath.Join(cacheRoot, "empty-hooks"))
	m := &Manager{
		LookPath:    exec.LookPath,
		RunVersion:  runVersion,
		Kill:        killTree,
		CancelGrace: 10 * time.Second,
		ExitGrace:   2 * time.Second,
		LogCap:      logCap,
		Executable:  os.Executable,
		Log:         io.Discard,
		GraceUnit:   time.Second,
		send:        send,
		out:         newOutbox(outboxLimit),
		cacheRoot:   cacheRoot,
		agents:      map[string]protocol.WelcomeAgent{},
		runs:        map[string]*run{},
		reported:    map[string]string{},
		versions:    map[string]string{},
		starts:      loadStarts(filepath.Join(cacheRoot, "model-starts.json")),
		wtKick:      make(chan struct{}, 1),
		keptWhy:     map[string]string{},
	}
	m.PassWorktrees = m.passWorktrees
	return m
}

func runVersion(path string) (string, error) {
	return tools.CommandOutput(tools.OmpTimeout, path, "--version")
}

// version is RunVersion's output for path, remembered while the file stays the same: probes run often and omp
// starts slowly, and an omp upgraded in place is asked again.
func (m *Manager) version(path string) (string, error) {
	key := path
	if info, err := os.Stat(path); err == nil {
		key = fmt.Sprintf("%s|%d|%d", path, info.Size(), info.ModTime().UnixNano())
	}
	m.mu.Lock()
	out, ok := m.versions[key]
	m.mu.Unlock()
	if ok {
		return out, nil
	}
	out, err := m.RunVersion(path)
	if err != nil {
		return "", err
	}
	m.mu.Lock()
	m.versions[key] = out
	m.mu.Unlock()
	return out, nil
}

// run is one run in flight.
type run struct {
	m      *Manager
	id     string
	agent  string
	task   string
	prev   []*run // stopped runs of the same agent and task, still winding down
	ctx    context.Context
	abort  context.CancelFunc
	done   chan struct{}
	gen    int // the manager's generation when the run started
	client *acpclient.Client
	emitMu sync.Mutex // serializes seq assignment and sending
	seq    int
	closed bool // no more updates once run_finished is due

	// abandoned: the server gave this run up (a new run_start for its task): it is cancelled and sends nothing more.
	// Guarded by m.mu.
	abandoned bool

	mu              sync.Mutex
	cancelRequested bool
	conn            *acp.ClientSideConnection
	session         acp.SessionId
	cmd             *exec.Cmd
	summary         string
	sessionID       string
	gitBefore       *protocol.GitState
	gitAfter        *protocol.GitState
	snapBefore      *gitstate.Snapshot
	deniedPath      string // the first indirect path to MegooColab's tools the policy denied (acpclient.Indirect*)

	// masks are the run's MCP token and secrets: none of them leaves in an update, the summary or the log.
	// held is the end of the message text so far that may be the start of one.
	masks mask.Set
	held  string // guarded by emitMu

	steer steering // people's messages for the running turn

	images runImages // guarded by mu
}

// denied is the first indirect path to MegooColab's tools the policy denied in this run, or "".
func (r *run) denied() string {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.deniedPath
}

// onIndirectDenied: the policy denied agent a call of MegooColab's tools through an indirect path in a run of kind.
// An OMP that does that in a read-only run can't answer there: its version is marked until it changes.
func (m *Manager) onIndirectDenied(agent protocol.WelcomeAgent, kind policy.Kind) {
	if agent.Program != adapters.Omp || kind != policy.ReadOnly {
		return
	}
	out, ok := m.ompVersionOut()
	if !ok {
		return
	}
	m.mu.Lock()
	changed := m.ompBlocked != out
	m.ompBlocked = out
	m.mu.Unlock()
	if changed {
		go m.reportAvailability()
	}
}

// ompVersionOut is the `--version` output of the omp the runner starts, and whether it could be read.
func (m *Manager) ompVersionOut() (string, bool) {
	spec, err := adapters.For(adapters.Omp)
	if err != nil {
		return "", false
	}
	path := spec.Command
	if !filepath.IsAbs(path) {
		if path, err = m.LookPath(path); err != nil {
			return "", false
		}
	}
	out, err := m.version(path)
	return out, err == nil
}

// emit sends one metadata update with the next seq. The acpclient calls it in order.
func (r *run) emit(kind string, data map[string]any) {
	r.turnAlive() // the agent's first update of its turn: it is in its turn, held steers can go in
	r.emitMu.Lock()
	defer r.emitMu.Unlock()
	if r.closed || r.stale() {
		return
	}
	if !r.masks.Empty() {
		if kind == "message" {
			data = r.redactMessage(data)
			if data == nil {
				return
			}
		} else {
			data = redactMap(data, r.masks)
		}
	}
	r.sendLocked(kind, data)
}

// sendLocked sends one update; emitMu is held.
func (r *run) sendLocked(kind string, data map[string]any) {
	r.seq++
	if kind == "message" {
		if text, ok := data["text"].(string); ok {
			r.mu.Lock()
			r.summary = truncate(text, summaryLimit)
			r.mu.Unlock()
		}
	}
	r.m.sendRun(protocol.NewRunUpdate(r.id, r.seq, kind, data))
}

// redactMessage replaces the token in message text, also when it is split
// across two flushes: the end of the text that could still become the token is
// held back until more text arrives. nil means there is nothing to send yet.
func (r *run) redactMessage(data map[string]any) map[string]any {
	text, _ := data["text"].(string)
	s := r.masks.Replace(r.held + text)
	keep := r.masks.HeldBack(s)
	r.held = s[len(s)-keep:]
	if s = s[:len(s)-keep]; s == "" {
		return nil
	}
	out := make(map[string]any, len(data))
	for k, v := range data {
		out[k] = v
	}
	out["text"] = s
	return out
}

// closeEmit makes every later emit a no-op; run_finished is the last message.
func (r *run) closeEmit() {
	r.emitMu.Lock()
	if held := r.held; held != "" && !r.closed && !r.stale() {
		// The text ended on something that looks like the start of the token: a
		// few characters pass, a longer start is withheld.
		r.held = ""
		r.mu.Lock()
		prev := r.summary
		r.mu.Unlock()
		held = releaseTail(held)
		r.sendLocked("message", map[string]any{"text": held})
		r.mu.Lock() // the tail belongs to the last message; it is not a message of its own
		r.summary = truncate(prev+held, summaryLimit)
		r.mu.Unlock()
	}
	r.closed = true
	r.emitMu.Unlock()
}

// stale reports that the connection this run belongs to is gone, or that the
// server gave the run up. The server has already failed or replaced the run,
// so nothing more is sent for it.
func (r *run) stale() bool {
	r.m.mu.Lock()
	defer r.m.mu.Unlock()
	return r.gen != r.m.gen || r.abandoned
}

func (r *run) cancelled() bool {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.cancelRequested
}

func truncate(s string, n int) string {
	if r := []rune(s); len(r) > n {
		return string(r[:n])
	}
	return s
}

// Serve connects through c and drives the manager until the connection ends.
// Whatever ends it (cancellation, 4401, replaced), every run is stopped before
// it returns, and the connection's error is returned.
func (m *Manager) Serve(ctx context.Context, c *conn.Client) error {
	// Without a grace period the server fails a run when its runner disconnects,
	// so a loss of the connection stops the in-flight runs. With one (the last
	// welcome's grace_seconds) they keep going, their messages wait for the next
	// connection and reconnects come at least every 5 s; the next welcome lists
	// them in runs_held, or the grace timer stops them.
	c.OnDisconnect = func(error) { m.disconnected(c.Session()) }
	c.ReconnectCap = m.ReconnectCap
	done := make(chan error, 1)
	go func() { done <- c.Run(ctx) }()
	go m.sweepDrafts(ctx)
	go m.sweepServices(ctx)
	if m.WorktreesAuto {
		go m.sweepWorktrees(ctx)
	}
	for env := range c.Messages() {
		m.Dispatch(ctx, env)
	}
	err := <-done
	sctx, cancel := context.WithTimeout(context.Background(), shutdownWait)
	defer cancel()
	m.Shutdown(sctx)
	return err
}

// Dispatch handles one server message.
func (m *Manager) Dispatch(ctx context.Context, env protocol.Envelope) {
	switch env.Type {
	case protocol.TypeWelcome:
		var w protocol.Welcome
		if env.Into(&w) == nil {
			m.HandleWelcome(w)
			m.resume(env.Conn, w)
			m.toolsJob(m.sendDrift)
			m.mu.Lock()
			first := env.Conn != m.wtWelcomed
			m.wtWelcomed = env.Conn
			m.mu.Unlock()
			if first {
				m.kickWorktrees()
			}
		}
	case protocol.TypeWorktreesCheck:
		m.kickWorktrees()
	case protocol.TypeToolsPush:
		var p protocol.ToolsPush
		if env.Into(&p) == nil {
			m.toolsJob(func() { m.applyPush(p) })
		}
	case protocol.TypeToolsScan:
		var sc protocol.ToolsScan
		if env.Into(&sc) == nil {
			m.toolsJob(func() { m.scanTools(sc.ScanID) })
		}
	case protocol.TypeDraftDone:
		var d protocol.DraftDone
		if env.Into(&d) == nil {
			m.handleDraftDone(d)
		}
	case protocol.TypeRunStart:
		var rs protocol.RunStart
		if env.Into(&rs) == nil {
			m.handleRunStart(ctx, rs, env.Conn)
		}
	case protocol.TypeRunCancel:
		var rc protocol.RunCancel
		if env.Into(&rc) == nil {
			m.HandleRunCancel(rc.RunID)
		}
	case protocol.TypeRunSteer:
		var rs protocol.RunSteer
		if env.Into(&rs) == nil {
			m.HandleRunSteer(rs)
		}
	}
	// config_changed needs no action: the server follows it with a welcome.
}

// HandleWelcome stores the agents and bindings, then reports any availability
// that differs from what the runner last told the server.
func (m *Manager) HandleWelcome(w protocol.Welcome) {
	m.mu.Lock()
	m.agents = map[string]protocol.WelcomeAgent{}
	m.order = m.order[:0]
	for _, a := range w.Agents {
		m.agents[a.AgentID] = a
		m.order = append(m.order, a.AgentID)
	}
	m.roReport = w.ReadOnlyToolsReport
	m.mu.Unlock()
	m.reportAvailability()
}

// reportAvailability sends an agent_status for every agent whose availability differs from what the runner last
// told the server.
func (m *Manager) reportAvailability() {
	for _, a := range m.probe(true) {
		key := availabilityKey(a)
		m.mu.Lock()
		same := m.reported[a.AgentID] == key
		m.reported[a.AgentID] = key
		m.mu.Unlock()
		if !same {
			st := protocol.NewAgentStatus(a.AgentID, a.Available, a.Problems)
			st.ReadOnlyTools = a.ReadOnlyTools
			_ = m.send(st)
		}
	}
}

func availabilityKey(a protocol.AgentAvailability) string {
	ro := ""
	if a.ReadOnlyTools != nil {
		ro = fmt.Sprint(*a.ReadOnlyTools)
	}
	return fmt.Sprintf("%t|%s|%s", a.Available, ro, strings.Join(a.Problems, "\n"))
}

// Probe reports every known agent's availability and records it as what the
// server has been told (it fills hello).
func (m *Manager) Probe() []protocol.AgentAvailability {
	out := m.probe(false)
	m.mu.Lock()
	for _, a := range out {
		m.reported[a.AgentID] = availabilityKey(a)
	}
	m.mu.Unlock()
	return out
}

// probe checks every agent. With mark (an agent_status, not a hello) and a welcome that asked, OMP agents of a
// marked OMP version get its problem and ReadOnlyTools false; they stay available, the server skips them for
// questions only. A mark whose omp now says another version is cleared.
func (m *Manager) probe(mark bool) []protocol.AgentAvailability {
	// what each program needs on the machine, checked once per probe: Node for the npx adapters, omp itself for OMP
	needs := map[string][]string{}
	program := func(p string) []string {
		if got, ok := needs[p]; ok {
			return got
		}
		var problems []string
		if p == adapters.Omp {
			if pr := adapters.OmpProblem(runtime.GOOS, os.Getenv, m.LookPath, m.version); pr != "" {
				problems = append(problems, pr)
			}
		} else {
			for _, tool := range []string{"node", "npx"} {
				if _, err := m.LookPath(tool); err != nil {
					problems = append(problems, tool+" not found")
				}
			}
		}
		needs[p] = problems
		return problems
	}
	m.mu.Lock()
	agents := make([]protocol.WelcomeAgent, 0, len(m.order))
	for _, id := range m.order {
		agents = append(agents, m.agents[id])
	}
	blocked := ""
	if mark && m.roReport {
		blocked = m.ompBlocked
	}
	m.mu.Unlock()
	ompMark := "" // the problem of marked OMP agents, checked once per probe
	if blocked != "" && slices.ContainsFunc(agents, func(a protocol.WelcomeAgent) bool { return a.Program == adapters.Omp }) {
		if out, ok := m.ompVersionOut(); ok && out == blocked {
			ompMark = adapters.OmpReadOnlyProblem(adapters.OmpVersionOf(out))
		} else {
			m.mu.Lock()
			if m.ompBlocked == blocked {
				m.ompBlocked = ""
			}
			m.mu.Unlock()
		}
	}

	out := make([]protocol.AgentAvailability, 0, len(agents))
	for _, a := range agents {
		problems := append([]string{}, program(a.Program)...)
		for _, b := range a.Bindings {
			if b.LocalPath == "" || !filepath.IsAbs(b.LocalPath) {
				problems = append(problems, fmt.Sprintf("binding path %q is not an absolute path", b.LocalPath))
			} else if !isGitWorkTree(b.LocalPath) {
				problems = append(problems, b.LocalPath+" is not a git repository")
			}
		}
		av := protocol.AgentAvailability{AgentID: a.AgentID, Available: len(problems) == 0}
		if a.Program == adapters.Omp && ompMark != "" {
			problems = append(problems, ompMark)
			no := false
			av.ReadOnlyTools = &no
		}
		av.Problems = problems
		out = append(out, av)
	}
	return out
}

func isGitWorkTree(path string) bool {
	out, err := gitstate.Run(path, "rev-parse", "--is-inside-work-tree")
	return err == nil && strings.TrimSpace(string(out)) == "true"
}

// Active is the number of runs in flight.
func (m *Manager) Active() int {
	m.mu.Lock()
	defer m.mu.Unlock()
	return len(m.runs)
}

func (m *Manager) finish(runID, outcome, summary, errMsg string) {
	m.finishRun(runID, outcome, summary, errMsg, "", nil, nil)
}

// finishRun is finish for a run that got far enough to have a session and git states.
func (m *Manager) finishRun(runID, outcome, summary, errMsg, sessionID string, before, after *protocol.GitState) {
	rf := protocol.RunFinished{Type: protocol.TypeRunFinished, RunID: runID, Outcome: outcome, Summary: truncate(summary, summaryLimit), GitBefore: before, GitAfter: after}
	if sessionID != "" {
		s := truncate(sessionID, sessionIDLimit)
		rf.SessionID = &s
	}
	if errMsg != "" {
		e := truncate(errMsg, errorLimit)
		rf.Error = &e
	}
	m.sendRun(rf)
}

// graceOn reports whether the server gave a grace period, so a run's messages that cannot be sent are kept.
func (m *Manager) graceOn() bool {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.grace > 0
}

// sendRun sends a run's message, through the outbox when the server gave a grace period. m.mu must not be held.
func (m *Manager) sendRun(msg any) { m.out.send(m.send, msg, m.graceOn()) }

// HandleRunStart starts a run in the background, or answers right away when it
// cannot or must not start.
func (m *Manager) HandleRunStart(ctx context.Context, rs protocol.RunStart) {
	m.handleRunStart(ctx, rs, 0)
}

// handleRunStart is HandleRunStart for a run_start that arrived on connection
// number conn (0 if unknown). One from a connection already known to be lost
// is dropped: the server failed that run when the connection went away.
func (m *Manager) handleRunStart(ctx context.Context, rs protocol.RunStart, conn int) {
	m.mu.Lock()
	if conn > 0 && conn <= m.ended {
		m.mu.Unlock()
		return
	}
	if m.closed {
		m.mu.Unlock()
		m.finish(rs.RunID, "failed", "", "shutting_down")
		return
	}
	if m.takeEarlyCancelLocked(rs.RunID) {
		m.mu.Unlock()
		m.finish(rs.RunID, "cancelled", "", "")
		return
	}
	if old, dup := m.runs[rs.RunID]; dup {
		stale := old.gen != m.gen
		m.mu.Unlock()
		if stale { // the predecessor from the lost connection is still winding down
			m.finish(rs.RunID, "failed", "", "busy")
		}
		return
	}
	agent, ok := m.agents[rs.AgentID]
	if !ok {
		m.mu.Unlock()
		m.finish(rs.RunID, "failed", "", "unknown_agent")
		return
	}
	limit := max(agent.MaxConcurrentRuns, 1)
	n := 0
	var prev, replaced []*run
	for _, r := range m.runs {
		if r.agent != rs.AgentID {
			continue
		}
		if r.gen == m.gen && !r.abandoned && r.task == rs.Task.Key {
			// the server gave this run up and started a new one for the task: it stops, and the new run waits for it
			r.abandoned = true
			prev = append(prev, r)
			replaced = append(replaced, r)
		} else if r.gen == m.gen && !r.abandoned {
			n++
		} else if r.task == rs.Task.Key {
			prev = append(prev, r) // stopped with a lost connection: the new run waits for it, never busy
		}
	}
	if n >= limit {
		m.mu.Unlock()
		m.cancelAll(replaced)
		m.finish(rs.RunID, "failed", "", "busy")
		return
	}
	// The run outlives the message that started it; Shutdown is what stops it.
	rctx, abort := context.WithCancel(context.WithoutCancel(ctx))
	r := &run{masks: mask.Build(tokenOf(rs.Mcp), rs.Secrets), m: m, id: rs.RunID, agent: rs.AgentID, task: rs.Task.Key, prev: prev,
		gen: m.gen, ctx: rctx, abort: abort, done: make(chan struct{})}
	m.runs[rs.RunID] = r
	m.wg.Add(1)
	m.mu.Unlock()
	m.cancelAll(replaced)

	go m.execute(r, rs, agent)
}

func (m *Manager) cancelAll(runs []*run) {
	for _, r := range runs {
		m.requestCancel(r)
	}
}

// HandleRunCancel stops a run: ACP session/cancel, then a kill after CancelGrace.
// A cancel for a run that has not started yet is remembered.
func (m *Manager) HandleRunCancel(runID string) {
	m.mu.Lock()
	r := m.runs[runID]
	if r == nil {
		m.early = append(m.early, runID)
		if len(m.early) > earlyCancelLimit {
			m.early = m.early[len(m.early)-earlyCancelLimit:]
		}
	}
	m.mu.Unlock()
	if r != nil {
		m.requestCancel(r)
	}
}

func (m *Manager) takeEarlyCancelLocked(runID string) bool {
	for i, id := range m.early {
		if id == runID {
			m.early = append(m.early[:i], m.early[i+1:]...)
			return true
		}
	}
	return false
}

func (m *Manager) requestCancel(r *run) {
	r.mu.Lock()
	if r.cancelRequested {
		r.mu.Unlock()
		return
	}
	r.cancelRequested = true
	ac, sid := r.conn, r.session
	r.mu.Unlock()

	if ac == nil { // still starting up: abandon the handshake; execute kills the process
		r.abort()
		return
	}
	go func() { _ = ac.Cancel(context.Background(), acp.CancelNotification{SessionId: sid}) }()
	go func() {
		select {
		case <-r.done:
		case <-time.After(m.CancelGrace):
			r.mu.Lock()
			cmd := r.cmd
			r.mu.Unlock()
			m.Kill(cmd)
		}
	}()
}

// StopAll cancels every run in flight (ACP cancel, then a kill after
// CancelGrace) and detaches them from the connection: they stop counting toward
// the concurrency limit and send nothing more. New runs are still accepted.
func (m *Manager) StopAll() []*run { return m.StopAllUpTo(0) }

// StopAllUpTo is StopAll for the loss of connection number lost (and every
// earlier one): run_starts that arrived on it, even if still queued, are dropped.
func (m *Manager) StopAllUpTo(lost int) []*run {
	m.mu.Lock()
	m.ended = max(m.ended, lost)
	m.gen++
	runs := make([]*run, 0, len(m.runs))
	for _, r := range m.runs {
		runs = append(runs, r)
	}
	m.mu.Unlock()
	for _, r := range runs {
		m.requestCancel(r)
	}
	return runs
}

// Shutdown cancels every run and waits for them to end. Runs still alive when
// ctx expires have their process trees killed.
func (m *Manager) Shutdown(ctx context.Context) {
	m.mu.Lock()
	m.closed = true
	m.stopHoldLocked()
	m.mu.Unlock()
	runs := m.StopAll()
	finished := make(chan struct{})
	go func() { m.wg.Wait(); close(finished) }()
	select {
	case <-finished:
		return
	case <-ctx.Done():
	}
	for _, r := range runs {
		r.abort()
		r.mu.Lock()
		cmd := r.cmd
		r.mu.Unlock()
		m.Kill(cmd)
	}
	select {
	case <-finished:
	case <-time.After(2 * time.Second):
	}
}

func (m *Manager) execute(r *run, rs protocol.RunStart, agent protocol.WelcomeAgent) {
	defer m.wg.Done()
	outcome, errMsg := m.drive(r, rs, agent)
	r.endTurn()          // a run that never reached its turn: held steers go back to the server
	if r.client != nil { // the process is gone; send what the agent said last
		r.client.Flush()
	}
	r.closeEmit()
	r.mu.Lock()
	summary, sessionID, before, after := r.summary, r.sessionID, r.gitBefore, r.gitAfter
	r.mu.Unlock()
	r.abort()
	close(r.done)

	m.mu.Lock()
	delete(m.runs, r.id)
	m.mu.Unlock()
	if !r.stale() {
		m.finishRun(r.id, outcome, summary, errMsg, sessionID, before, after)
	}
}

// bindingPath is the repository for the run's project. An agent with bindings
// but none for this project is not bound to it; only an agent with no bindings
// at all falls back to the path in run_start.
func (m *Manager) bindingPath(agent protocol.WelcomeAgent, rs protocol.RunStart) string {
	for _, b := range agent.Bindings {
		if b.ProjectKey == rs.Task.ProjectKey {
			return b.LocalPath
		}
	}
	if len(agent.Bindings) > 0 {
		return ""
	}
	return rs.LocalPath
}

func (m *Manager) openLog(runID string) (*os.File, error) {
	dir := filepath.Join(m.cacheRoot, "logs")
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return nil, err
	}
	return os.OpenFile(filepath.Join(dir, runID+".log"), os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0o600)
}

// stopReasonCode keeps agent-supplied text out of run_finished.
func stopReasonCode(r acp.StopReason) string {
	switch r {
	case acp.StopReasonMaxTokens, acp.StopReasonMaxTurnRequests, acp.StopReasonRefusal:
		return "stopped:" + string(r)
	}
	return "stopped:other"
}

// connClosed tells whether the agent's connection has dropped.
func connClosed(ac *acp.ClientSideConnection) bool {
	select {
	case <-ac.Done():
		return true
	default:
		return false
	}
}

// drive performs the run and returns its outcome and, for failures, a stable
// error code. The details of a failure go to the run's log file, never to the
// server.
func (m *Manager) drive(r *run, rs protocol.RunStart, agent protocol.WelcomeAgent) (outcome, errMsg string) {
	if !safeRunID.MatchString(rs.RunID) {
		return "failed", "log_failed"
	}
	file, err := m.openLog(rs.RunID)
	if err != nil {
		return "failed", "log_failed"
	}
	defer file.Close()
	logf, stderrLog, closeLogs := logWriters(file, m.LogCap, r.masks)
	defer closeLogs() // runs before file.Close
	fail := func(code string, cause error) (string, string) {
		if cause != nil {
			fmt.Fprintf(logf, "runner: %s: %v\n", code, cause)
		} else {
			fmt.Fprintf(logf, "runner: %s\n", code)
		}
		if r.cancelled() {
			return "cancelled", ""
		}
		return "failed", code
	}

	// Cheap checks first, so a bad run leaves no worktree or branch behind.
	kind := policy.Kind(rs.Policy)
	if kind != policy.ReadOnly && kind != policy.Workspace {
		return fail("unknown_policy", nil)
	}
	spec, err := adapters.For(agent.Program)
	if err != nil {
		return fail("unsupported_program", err)
	}
	// A draft outside a project has no repository: its agent works in an empty folder.
	repo := ""
	if rs.Draft == nil || rs.Task.ProjectKey != "" {
		if repo = m.bindingPath(agent, rs); repo == "" {
			return fail("not_bound", nil)
		}
	}
	// The task's worktree is shared: a run stopped with a lost connection must be gone first.
	if err := m.awaitPrevious(r, logf); err != nil {
		return fail("worktree_failed", err)
	}
	var wt string
	if rs.Cron != nil {
		// a cron's own worktree, reset to the project's default branch (fetched first) and reset again afterwards
		if wt, err = drafts.EnsureAt(r.ctx, drafts.Crons, m.cacheRoot, rs.AgentID, rs.Cron.ID, repo); err != nil {
			return fail("cron_folder_failed", err)
		}
		point, err := refreshCron(r.ctx, logf, repo, wt, rs.Cron.Branch)
		if err != nil {
			return fail("cron_refresh_failed", err)
		}
		// registered before the git capture's own defer, so it runs after git_after was read
		defer resetCron(logf, wt, point)
	} else if rs.Draft != nil {
		// a draft's folder: no branch, no git state, nothing the agent may change
		if wt, err = drafts.Ensure(r.ctx, m.cacheRoot, rs.AgentID, rs.Draft.ID, repo); err != nil {
			return fail("draft_folder_failed", err)
		}
	} else {
		// A new task branch starts from the start branch (Branch from), fetched first; a reused one is left alone.
		var start startbranch.Result
		var taskBranch string
		var created bool
		wtPath, err := worktree.PathFor(m.cacheRoot, rs.AgentID, rs.Task.Key)
		if err != nil {
			return fail("worktree_failed", err)
		}
		// held until drive returns, after the services and the git capture: a pass never removes a worktree a run is using
		use, err := worktree.AwaitUse(r.ctx, wtPath)
		if err != nil {
			return fail("worktree_failed", err)
		}
		defer use.Release(true)
		if marked, ok := use.Removing(); ok { // a removal stopped part-way: finish it, the run gets a fresh worktree
			worktree.Discard(marked, wtPath, logf)
			_ = use.ClearMark()
		}
		// Each agent answers a question on a branch of its own: a branch checked out by another agent of this clone
		// gives a detached worktree, which a read-only run refuses. A reviewer still gets the task's branch, detached.
		tag := ""
		if rs.Role == "answer" {
			tag = worktree.AgentTag(rs.AgentID)
		}
		wt, taskBranch, created, err = worktree.EnsureFrom(r.ctx, logf, repo, m.cacheRoot, rs.AgentID, rs.Task.Key,
			rs.Task.Title, tag, func() (string, error) {
				res, err := startbranch.Resolve(r.ctx, logf, repo, rs.Branch)
				start = res
				return res.StartPoint, err
			})
		switch {
		case errors.Is(err, startbranch.ErrStartBranchMissing):
			return fail("start_branch_missing", err)
		case errors.Is(err, startbranch.ErrRepositoryNotMatched):
			return fail("repository_not_matched", err)
		case errors.Is(err, startbranch.ErrStartBranchFetchFailed):
			return fail("start_branch_fetch_failed", err)
		case err != nil:
			return fail("worktree_failed", err)
		}
		// Reported until the server has it: a report lost with a dropped connection is sent again by the next run.
		report := created && start.Report
		if created && start.Report {
			if err := startbranch.Remember(filepath.Join(m.cacheRoot, "branch-starts"), repo, taskBranch, start); err != nil {
				fmt.Fprintf(logf, "runner: remembering the start branch: %v\n", err)
			}
		} else if !created && rs.Branch != nil && rs.Branch.StartBranch == "" {
			start, report = startbranch.Recall(filepath.Join(m.cacheRoot, "branch-starts"), repo, taskBranch)
		}
		if report {
			r.emit("branch", map[string]any{
				"start_branch": start.StartBranch, "default_branch": start.DefaultBranch, "repository_url": start.RepositoryURL,
			})
		}
	}
	// The services its checks left (one killed outright, say) go when the run ends, whatever its outcome.
	// Registered before the adapter's reap and the git capture, so it runs once the agent is gone.
	if rs.Draft == nil {
		defer m.removeServices(wt, logf)
	}
	taskBranchPrefix := "megoo/" + rs.Task.Key + "-"
	pol, err := policy.New(kind, wt)
	if err != nil {
		return fail("policy_failed", err)
	}
	// before the agent starts: a run never goes out without the images it was sent with
	imageData, err := m.fetchImages(r.ctx, rs.Images)
	if err != nil {
		return fail("image_download_failed", err)
	}
	r.mu.Lock()
	r.images.pol = pol
	r.mu.Unlock()
	defer r.removeImages()

	// A task's worktree: its git state is read before and after the run (R1). A draft's folder has none.
	if rs.Draft == nil {
		// Pinned before any agent runs: the git dir the runner reads is the one the
		// worktree had now, whatever the agent later does to its .git file.
		if err := gitstate.Pin(wt, repo); err != nil {
			return fail("git_state_unreadable", err)
		}

		// The states are read even when the run fails or is cancelled. A before
		// state that cannot be read is left out, and then so is the after state
		// unless the capture fails: the server never gets a guessed state. (An
		// after capture that fails with a before state present is sent as dirty,
		// see gitstate.CaptureAfter.)
		readBefore := func() {
			snap, err := gitstate.CapturePrefixed(wt, taskBranchPrefix)
			if err != nil {
				fmt.Fprintf(logf, "runner: git_before: %v\n", err)
				return
			}
			r.mu.Lock()
			r.gitBefore, r.snapBefore = &snap.State, &snap
			r.mu.Unlock()
		}
		// Registered before the adapter's reap, so it runs once the adapter is gone.
		defer func() {
			r.mu.Lock()
			before := r.snapBefore
			r.mu.Unlock()
			// Fails closed (see gitstate.CaptureAfter): with a baseline, a failed
			// capture still yields a dirty git_after.
			st, err := gitstate.CaptureAfter(wt, before)
			if err != nil {
				fmt.Fprintf(logf, "runner: git_after: %v\n", err)
				if before == nil {
					return
				}
			}
			if !rs.ReportUncommitted { // a server that didn't ask would refuse the field
				st.Uncommitted = nil
			}
			r.mu.Lock()
			r.gitAfter = &st
			r.mu.Unlock()
		}()
		// Also with no files: it removes what an earlier run left in .megoocolab/.
		if err := gitstate.Materialize(wt, rs.Files); err != nil {
			readBefore()
			return fail("files_failed", err)
		}
		// git_before is read after the documents' commit, so that commit is the
		// run's starting point and not mistaken for the agent's change (R1).
		if len(rs.RepoFiles) > 0 {
			if err := gitstate.CommitRepoFiles(wt, rs.RepoFiles, rs.CommitMessage); err != nil {
				readBefore()
				return fail("commit_failed", err)
			}
		}
		readBefore()
		// R1 compares the before and after states. A read-only run without a before
		// state could not be checked at all, and an agent could cause that itself,
		// so it does not start.
		r.mu.Lock()
		// It must also start on the task's branch: with HEAD detached (or on another
		// branch) a commit on the task branch followed by a detach would go unseen.
		// The prefix, not Ensure's exact name: a worktree is reused when the task's
		// title, and so the slug, changed.
		unchecked := kind == policy.ReadOnly && (r.snapBefore == nil || !r.snapBefore.OnBranchPrefix(taskBranchPrefix))
		var cause error
		if unchecked && r.snapBefore == nil {
			cause = errors.New("the repository's state could not be read before the run")
		} else if unchecked {
			on := strings.TrimPrefix(r.snapBefore.Branch(), "refs/heads/")
			if on == "" {
				on = "detached"
			}
			cause = fmt.Errorf("HEAD is on %s, not on a %s* branch, so a read-only run cannot be checked", on, taskBranchPrefix)
		}
		r.mu.Unlock()
		if unchecked {
			return fail("git_state_unreadable", cause)
		}
	}

	spec.Env = append(spec.Env, m.servicesEnv(logf)...)
	spec.Env = append(spec.Env, secretEnv(rs.Secrets)...) // after the runner's own: never a name it relies on
	proc, err := startAdapter(spec, wt, stderrLog)
	if err != nil {
		return fail("adapter_start_failed", err)
	}
	cmd, stdin, stdout := proc.cmd, proc.stdin, proc.stdout
	r.mu.Lock()
	r.cmd = cmd
	r.mu.Unlock()
	graceful := false
	defer func() { m.reap(cmd, stdin, graceful) }()

	var opts []acpclient.Option
	if m.FlushInterval > 0 {
		opts = append(opts, acpclient.WithFlushInterval(m.FlushInterval))
	}
	opts = append(opts, acpclient.WithMasks(r.masks))
	opts = append(opts, acpclient.WithIndirectMcpDenied(func(p string) {
		r.mu.Lock()
		if r.deniedPath == "" {
			r.deniedPath = p
		}
		r.mu.Unlock()
		m.onIndirectDenied(agent, kind)
	}))
	servers := mcpServers(rs.Mcp)
	if man, err := tools.LoadManifest(); err == nil {
		opts = append(opts, acpclient.WithSafeMcpServers(tools.SafeServers(man, agent.Program)))
		// Claude Code (settingSources: []) and OMP (ACP mode) load no MCP config of their own: their hub servers come
		// with the session. Codex loads config.toml itself, so RunServers gives it none.
		if home, err := tools.Home(); err == nil {
			servers = append(servers, withSecrets(tools.RunServers(man, agent.Program, home, kind == policy.ReadOnly), rs.Secrets)...)
		}
	}
	client := acpclient.New(pol, wt, r.emit, opts...)
	r.client = client
	ac := acp.NewClientSideConnection(client, stdin, stdout)
	ac.SetLogger(slog.New(slog.NewTextHandler(io.Discard, nil)))

	initResp, err := ac.Initialize(r.ctx, initRequest())
	if err != nil {
		return fail("initialize_failed", err)
	}
	if rs.Mcp != nil && !initResp.AgentCapabilities.McpCapabilities.Http {
		return fail("mcp_http_unsupported", nil)
	}
	r.mu.Lock()
	r.images.blocks = initResp.AgentCapabilities.PromptCapabilities.Image
	r.mu.Unlock()
	want := choice{
		model: agent.Model, effort: agent.Effort, program: agent.Program, efforts: &m.efforts, starts: m.starts, log: logf,
	}
	if mc := rs.ModelChoice; mc != nil {
		want.model, want.effort, want.explicit = mc.Model, mc.Effort, true
	}
	// back to the program's own model on a continued session needs that model: not known yet, start a new session
	_, knownStart := m.starts.get(agent.Program)
	fresh := want.explicit && want.model == "" && rs.ResumeSessionID != "" && !knownStart
	sess, err := openSession(r.ctx, sessionRequest{
		ac: ac, client: client, caps: initResp.AgentCapabilities, rs: rs, cwd: wt,
		meta: adapters.SessionMeta(agent.Program, kind, tools.PluginDir(m.cacheRoot)), servers: servers, log: logf,
		fresh: fresh, program: agent.Program,
	})
	if err != nil {
		return fail("session_failed", err)
	}
	r.mu.Lock()
	r.sessionID = string(sess.id)
	r.mu.Unlock()
	if code, err := startModel(r.ctx, ac, sess, want, r.emit); err != nil {
		return fail(code, err)
	}
	var available []string
	if sess.modes != nil {
		for _, md := range sess.modes.AvailableModes {
			available = append(available, string(md.Id))
		}
	}
	// The policy is enforced by the client whatever the mode; a refused mode is only logged.
	if mode := adapters.ModeFor(agent.Program, kind, available); mode != "" {
		if _, err := ac.SetSessionMode(r.ctx, acp.SetSessionModeRequest{SessionId: sess.id, ModeId: acp.SessionModeId(mode)}); err != nil {
			fmt.Fprintf(logf, "runner: set_mode %q failed: %v\n", mode, err)
		}
	}

	r.mu.Lock()
	r.conn, r.session = ac, sess.id
	cancelled := r.cancelRequested
	r.mu.Unlock()
	if cancelled {
		return "cancelled", ""
	}

	text := sess.prompt + servicesPrompt(rs, kind, wt, logf)
	prompt, err := r.content(text, rs.Images, imageData)
	if err != nil {
		return fail("images_failed", err)
	}
	r.beginTurn(ac, sess.id, steeringSupported(initResp.Meta))
	resp, err := ac.Prompt(r.ctx, acp.PromptRequest{SessionId: sess.id, Prompt: prompt})
	if r.endTurn() {
		// a steer arrived as the turn ended and the adapter (Codex) started a turn for it: stop that turn, the
		// server gives the message to the next run
		_ = ac.Cancel(context.WithoutCancel(r.ctx), acp.CancelNotification{SessionId: sess.id})
	}
	client.Flush()
	if err != nil {
		// OMP sends a failing model call's error as a message and then fails the prompt (the live check, HTTP
		// 402). For an answering run that is the model's error, unless the run was stopped or the connection
		// dropped.
		if rs.Role == "answer" && r.ctx.Err() == nil && !connClosed(ac) {
			return fail("model_error", err)
		}
		return fail("prompt_failed", err)
	}
	graceful = true
	// A read-only run that ends after a denied call of MegooColab's tools says so: it is why no answer came.
	completed := func() (string, string) {
		if kind == policy.ReadOnly {
			if p := r.denied(); p != "" {
				return "completed", "tool_denied:" + p
			}
		}
		return "completed", ""
	}
	switch resp.StopReason {
	case acp.StopReasonEndTurn:
		if rs.Role == "answer" && !client.Active() {
			return fail("model_error", errors.New("the agent's turn ended with no message, tool call or plan"))
		}
		return completed()
	case acp.StopReasonCancelled:
		// Read-only Claude runs in plan mode: the denied switch_mode ("Approve
		// Plan") ends the turn as cancelled. Only a cancel we asked for counts.
		if kind == policy.ReadOnly && !r.cancelled() {
			return completed()
		}
		return "cancelled", ""
	}
	return fail(stopReasonCode(resp.StopReason), fmt.Errorf("agent stop reason %q", resp.StopReason))
}

// awaitPrevious waits until the stopped runs of the same agent and task (a lost
// connection's, still winding down) have fully ended, so two runs never share a
// worktree. They were already cancelled, which kills them after CancelGrace;
// past CancelGrace plus the reap time they are killed here, and then awaited:
// every step of a run's ending is bounded. An error means r itself was stopped
// meanwhile.
func (m *Manager) awaitPrevious(r *run, logf io.Writer) error {
	if len(r.prev) == 0 {
		return nil
	}
	fmt.Fprintf(logf, "runner: waiting for the previous run of this task to end\n")
	deadline := time.NewTimer(m.CancelGrace + reapWait)
	defer deadline.Stop()
	for _, old := range r.prev {
		select {
		case <-old.done:
			continue
		case <-r.ctx.Done():
			return fmt.Errorf("stopped while waiting for run %s", old.id)
		case <-deadline.C:
		}
		fmt.Fprintf(logf, "runner: run %s did not end in time; killing it\n", old.id)
		old.abort()
		old.mu.Lock()
		cmd := old.cmd
		old.mu.Unlock()
		m.Kill(cmd)
		select {
		case <-old.done:
		case <-r.ctx.Done():
			return fmt.Errorf("stopped while waiting for run %s", old.id)
		}
	}
	r.prev = nil
	return nil
}

// reap ends the adapter process: after a finished turn it gets ExitGrace to
// exit by itself once stdin closes; otherwise (or then) its tree is killed.
func (m *Manager) reap(cmd *exec.Cmd, stdin io.Closer, graceful bool) {
	_ = stdin.Close()
	exited := make(chan struct{})
	go func() { _ = cmd.Wait(); close(exited) }()
	if graceful {
		select {
		case <-exited:
			return
		case <-time.After(m.ExitGrace):
		}
	}
	m.Kill(cmd)
	select {
	case <-exited:
	case <-time.After(reapWait):
	}
}

// cappedWriter passes at most left bytes to w, then drops the rest, so a
// chatty adapter cannot fill the disk.
type cappedWriter struct {
	mu   sync.Mutex
	w    io.Writer
	left int
}

func (c *cappedWriter) Write(p []byte) (int, error) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.left <= 0 {
		return len(p), nil
	}
	chunk := p
	if len(chunk) > c.left {
		chunk = chunk[:c.left]
	}
	c.left -= len(chunk)
	if _, err := c.w.Write(chunk); err != nil {
		return 0, err
	}
	if c.left <= 0 {
		_, _ = io.WriteString(c.w, "\n[log truncated]\n")
	}
	return len(p), nil
}
