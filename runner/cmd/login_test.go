package cmd

import (
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"

	"github.com/mmhy2003/megoocolab/runner/internal/config"
)

func TestLoadLoginWrapsConfigErrors(t *testing.T) {
	orig := loadConfig
	t.Cleanup(func() { loadConfig = orig })

	loadConfig = func() (config.Config, error) { return config.Config{}, os.ErrNotExist }
	_, err := loadLogin()
	if !errors.Is(err, errNotLoggedIn) {
		t.Fatalf("loadLogin() error = %v, want errNotLoggedIn", err)
	}
	if want := "run: megoocolab-runner login --url URL --token TOKEN"; !strings.Contains(err.Error(), want) {
		t.Errorf("loadLogin() error = %q, want it to contain %q", err, want)
	}

	good := config.Config{URL: "https://colab.example", Token: "t"}
	loadConfig = func() (config.Config, error) { return good, nil }
	cfg, err := loadLogin()
	if err != nil || cfg != good {
		t.Errorf("loadLogin() = %+v, %v; want %+v, nil", cfg, err, good)
	}
}

func TestLoginKeepsRetention(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("APPDATA", dir)
	t.Setenv("XDG_CONFIG_HOME", dir)
	t.Setenv("HOME", dir)

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/auth/me":
			w.WriteHeader(http.StatusOK)
		case "/api/tokens/self":
			_, _ = w.Write([]byte(`{"scopes":["runner"]}`))
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer srv.Close()

	two := 2
	if err := config.Save(config.Config{URL: "https://old.example", Token: "mgc_old", WorktreeRetentionDays: &two}); err != nil {
		t.Fatal(err)
	}

	c := newLoginCmd()
	c.SetOut(io.Discard)
	c.SetArgs([]string{"--url", srv.URL, "--token", "mgc_new"})
	if err := c.Execute(); err != nil {
		t.Fatal(err)
	}

	got, err := config.Load()
	if err != nil {
		t.Fatal(err)
	}
	if got.Token != "mgc_new" || got.URL != srv.URL {
		t.Errorf("config = %+v; want the new token and URL", got)
	}
	if got.WorktreeRetentionDays == nil || *got.WorktreeRetentionDays != 2 {
		t.Errorf("WorktreeRetentionDays = %v, want 2", got.WorktreeRetentionDays)
	}
}
