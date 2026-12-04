// Package prune removes the worktrees of finished tasks: it asks the server
// which of this machine's worktrees are released and removes the safe ones.
package prune

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"
)

// Item names one worktree on disk: <cache>/megoocolab/worktrees/<AgentID>/<Key>.
type Item struct {
	AgentID string `json:"agent_id"`
	Key     string `json:"key"`
}

// Answer is the server's verdict on one Item.
type Answer struct {
	AgentID     string     `json:"agent_id"`
	Key         string     `json:"key"`
	State       string     `json:"state"` // needed | released | unknown
	Reason      string     `json:"reason,omitempty"`
	ReleasedAt  *time.Time `json:"released_at,omitempty"`
	MergedHeads []string   `json:"merged_heads,omitempty"`
}

// BatchLimit is the most entries the server accepts in one request.
const BatchLimit = 2000

// ErrServer wraps every failure to get a usable answer from the server.
var ErrServer = errors.New("could not ask the server")

// Ask sends items to POST base/api/runner/worktrees/check in batches of
// BatchLimit and returns one answer per item, in the same order.
func Ask(ctx context.Context, client *http.Client, base, token string, items []Item) ([]Answer, error) {
	answers := make([]Answer, 0, len(items))
	for start := 0; start < len(items); start += BatchLimit {
		batch := items[start:min(start+BatchLimit, len(items))]
		got, err := askBatch(ctx, client, base, token, batch)
		if err != nil {
			return nil, err
		}
		answers = append(answers, got...)
	}
	return answers, nil
}

func askBatch(ctx context.Context, client *http.Client, base, token string, batch []Item) ([]Answer, error) {
	body, err := json.Marshal(map[string]any{"worktrees": batch})
	if err != nil {
		return nil, err
	}
	url := strings.TrimRight(base, "/") + "/api/runner/worktrees/check"
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, url, bytes.NewReader(body))
	if err != nil {
		return nil, fmt.Errorf("%w: %v", ErrServer, err)
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Authorization", "Bearer "+token)
	resp, err := client.Do(req)
	if err != nil {
		return nil, fmt.Errorf("%w: %v", ErrServer, err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("%w: HTTP %d", ErrServer, resp.StatusCode)
	}
	var out struct {
		Worktrees []Answer `json:"worktrees"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 8<<20)).Decode(&out); err != nil {
		return nil, fmt.Errorf("%w: %v", ErrServer, err)
	}
	if len(out.Worktrees) != len(batch) {
		return nil, fmt.Errorf("%w: %d answers for %d worktrees", ErrServer, len(out.Worktrees), len(batch))
	}
	return out.Worktrees, nil
}
