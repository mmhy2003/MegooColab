package prune

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"testing"
	"time"

	"github.com/mmhy2003/megoocolab/runner/internal/testserver"
)

func TestAskSendsAndDecodes(t *testing.T) {
	s := testserver.New(t, "mgc_token")
	s.SetWorktrees(func(items []map[string]string) []map[string]any {
		out := make([]map[string]any, 0, len(items))
		for _, it := range items {
			out = append(out, map[string]any{
				"agent_id": it["agent_id"], "key": it["key"], "state": "released", "reason": "pr_merged",
				"released_at": "2026-11-20T10:00:00Z", "merged_heads": []string{"abc123"},
			})
		}
		return out
	})

	got, err := Ask(context.Background(), http.DefaultClient, s.URL(), "mgc_token",
		[]Item{{AgentID: "a-1", Key: "MC-12"}})
	if err != nil {
		t.Fatalf("Ask: %v", err)
	}
	if len(got) != 1 {
		t.Fatalf("answers = %d, want 1", len(got))
	}
	a := got[0]
	if a.AgentID != "a-1" || a.Key != "MC-12" || a.State != "released" || a.Reason != "pr_merged" {
		t.Fatalf("answer = %+v", a)
	}
	want := time.Date(2026, 11, 20, 10, 0, 0, 0, time.UTC)
	if a.ReleasedAt == nil || !a.ReleasedAt.Equal(want) {
		t.Fatalf("ReleasedAt = %v, want %v", a.ReleasedAt, want)
	}
	if len(a.MergedHeads) != 1 || a.MergedHeads[0] != "abc123" {
		t.Fatalf("MergedHeads = %v", a.MergedHeads)
	}
	if n := s.WorktreeChecks(); n != 1 {
		t.Fatalf("requests = %d, want 1", n)
	}
}

func TestAskBatches(t *testing.T) {
	s := testserver.New(t, "mgc_token")
	var sizes []int
	s.SetWorktrees(func(items []map[string]string) []map[string]any {
		sizes = append(sizes, len(items))
		out := make([]map[string]any, 0, len(items))
		for _, it := range items {
			out = append(out, map[string]any{"agent_id": it["agent_id"], "key": it["key"], "state": "needed"})
		}
		return out
	})

	items := make([]Item, 2500)
	for i := range items {
		items[i] = Item{AgentID: "a-1", Key: fmt.Sprintf("MC-%d", i+1)}
	}
	got, err := Ask(context.Background(), http.DefaultClient, s.URL(), "mgc_token", items)
	if err != nil {
		t.Fatalf("Ask: %v", err)
	}
	if len(sizes) != 2 || sizes[0] != BatchLimit || sizes[1] != 500 {
		t.Fatalf("batch sizes = %v, want [2000 500]", sizes)
	}
	if len(got) != len(items) {
		t.Fatalf("answers = %d, want %d", len(got), len(items))
	}
	for i, a := range got {
		if a.Key != items[i].Key {
			t.Fatalf("answer %d key = %q, want %q", i, a.Key, items[i].Key)
		}
	}
}

func TestAskFailsOn404And401AndShortAnswer(t *testing.T) {
	items := []Item{{AgentID: "a-1", Key: "MC-1"}, {AgentID: "a-1", Key: "MC-2"}}
	short := func(items []map[string]string) []map[string]any {
		return []map[string]any{{"agent_id": items[0]["agent_id"], "key": items[0]["key"], "state": "needed"}}
	}

	t.Run("404", func(t *testing.T) {
		s := testserver.New(t, "mgc_token")
		_, err := Ask(context.Background(), http.DefaultClient, s.URL(), "mgc_token", items)
		if !errors.Is(err, ErrServer) {
			t.Fatalf("err = %v, want ErrServer", err)
		}
	})
	t.Run("401", func(t *testing.T) {
		s := testserver.New(t, "mgc_token")
		s.SetWorktrees(short)
		_, err := Ask(context.Background(), http.DefaultClient, s.URL(), "wrong", items)
		if !errors.Is(err, ErrServer) {
			t.Fatalf("err = %v, want ErrServer", err)
		}
	})
	t.Run("short answer", func(t *testing.T) {
		s := testserver.New(t, "mgc_token")
		s.SetWorktrees(short)
		_, err := Ask(context.Background(), http.DefaultClient, s.URL(), "mgc_token", items)
		if !errors.Is(err, ErrServer) {
			t.Fatalf("err = %v, want ErrServer", err)
		}
	})
}
