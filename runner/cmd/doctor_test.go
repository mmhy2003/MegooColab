package cmd

import (
	"bytes"
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/mmhy2003/megoocolab/runner/internal/config"
	"github.com/mmhy2003/megoocolab/runner/internal/jobs"
	"github.com/mmhy2003/megoocolab/runner/internal/testutil"
)

func fakeLook(missing ...string) func(string) (string, error) {
	return func(n string) (string, error) {
		for _, m := range missing {
			if m == n {
				return "", errors.New("not found")
			}
		}
		return "/usr/bin/" + n, nil
	}
}

func fakeRun(nodeVersion string) func(string, ...string) (string, error) {
	return func(name string, args ...string) (string, error) {
		if name == "node" {
			return nodeVersion + "\n", nil
		}
		return "", nil
	}
}

func TestDoctorReportsMissingNode(t *testing.T) {
	d := doctor{lookPath: fakeLook("node", "npx"), run: fakeRun("")}
	res := d.checkNode()
	if res.OK {
		t.Fatal("expected failure")
	}
	if !strings.Contains(res.Hint, "Install Node.js 22+ from https://nodejs.org") {
		t.Fatalf("hint = %q", res.Hint)
	}
	if got := res.Line(); !strings.HasPrefix(got, "[FAIL] node: ") {
		t.Fatalf("line = %q", got)
	}
}

func TestDoctorMissingNpx(t *testing.T) {
	d := doctor{lookPath: fakeLook("npx"), run: fakeRun("v22.1.0")}
	if res := d.checkNode(); res.OK || !strings.Contains(res.Hint, "npx") {
		t.Fatalf("got %+v", res)
	}
}

func TestDoctorNodeVersionTooOld(t *testing.T) {
	d := doctor{lookPath: fakeLook(), run: fakeRun("v18.19.0")}
	res := d.checkNode()
	if res.OK || !strings.Contains(res.Hint, "v18.19.0") || !strings.Contains(res.Hint, "https://nodejs.org") {
		t.Fatalf("got %+v", res)
	}
	d.run = fakeRun("v20.19.0")
	if res := d.checkNode(); res.OK || !strings.Contains(res.Hint, "v20.19.0") || !strings.Contains(res.Hint, "need 22 or newer") {
		t.Fatalf("v20 should be refused: %+v", res)
	}
	d.run = fakeRun("v22.3.1")
	if res := d.checkNode(); !res.OK {
		t.Fatalf("v22 should pass: %+v", res)
	}
}

func TestDoctorGit(t *testing.T) {
	if res := (doctor{lookPath: fakeLook("git")}).checkGit(); res.OK || !strings.HasPrefix(res.Line(), "[FAIL] git: ") {
		t.Fatalf("got %+v", res)
	}
	if res := (doctor{lookPath: fakeLook()}).checkGit(); !res.OK || !strings.HasPrefix(res.Line(), "[OK] git: ") {
		t.Fatalf("got %+v", res)
	}
}

func TestDoctorServerChecks(t *testing.T) {
	scopes := `{"scopes":["runner"]}`
	status := http.StatusOK
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/tokens/self" || r.Header.Get("Authorization") != "Bearer mgc_good" {
			w.WriteHeader(http.StatusUnauthorized)
			return
		}
		w.WriteHeader(status)
		_, _ = w.Write([]byte(scopes))
	}))
	defer srv.Close()

	d := doctor{http: srv.Client()}
	if res := d.checkServer(config.Config{URL: srv.URL, Token: "mgc_good"}); !res.OK {
		t.Fatalf("got %+v", res)
	}
	if res := d.checkServer(config.Config{URL: srv.URL, Token: "mgc_bad"}); res.OK || !strings.Contains(res.Hint, "login") {
		t.Fatalf("got %+v", res)
	}
	scopes = `{"scopes":["mcp"]}`
	if res := d.checkServer(config.Config{URL: srv.URL, Token: "mgc_good"}); res.OK || !strings.Contains(res.Hint, "runner") {
		t.Fatalf("got %+v", res)
	}
	if res := d.checkServer(config.Config{URL: "http://127.0.0.1:1", Token: "x"}); res.OK || !strings.Contains(res.Hint, "reach") {
		t.Fatalf("got %+v", res)
	}
}

func TestDoctorConfigMissing(t *testing.T) {
	d := doctor{load: func() (config.Config, error) { return config.Config{}, errors.New("nope") }}
	if _, res := d.checkConfig(); res.OK || !strings.Contains(res.Hint, "megoocolab-runner login") {
		t.Fatalf("got %+v", res)
	}
}

func TestDoctorRunExitsNonZeroOnFailure(t *testing.T) {
	d := doctor{
		lookPath: fakeLook("git"),
		run:      fakeRun("v22.0.0"),
		load:     func() (config.Config, error) { return config.Config{}, errors.New("nope") },
	}
	var out bytes.Buffer
	if err := d.report(&out); err == nil {
		t.Fatal("expected error when a check fails")
	}
	s := out.String()
	if !strings.Contains(s, "[FAIL] config: ") || !strings.Contains(s, "[FAIL] git: ") || !strings.Contains(s, "[OK] node: ") {
		t.Fatalf("output:\n%s", s)
	}
}

func TestDoctorAcpPrintsCapabilities(t *testing.T) {
	agent := `"` + testutil.BuildFakeAgent(t) + `"`
	t.Setenv("MEGOO_ADAPTER_CLAUDE_CODE", agent)
	t.Setenv("MEGOO_ADAPTER_CODEX", agent)
	t.Setenv("MEGOO_ADAPTER_OMP", agent)
	t.Setenv("FAKEAGENT_RESUME", "1")
	t.Setenv("FAKEAGENT_NO_MCP_HTTP", "1")

	root := newRootCmd("test")
	var out bytes.Buffer
	root.SetOut(&out)
	root.SetArgs([]string{"doctor", "--acp"})
	if err := root.Execute(); err != nil {
		t.Fatalf("%v\n%s", err, out.String())
	}
	want := "claude_code: mcp http: no, loadSession: yes, resume: yes\n" +
		"codex: mcp http: no, loadSession: yes, resume: yes\n" +
		"omp: mcp http: no, loadSession: yes, resume: yes\n"
	if out.String() != want {
		t.Fatalf("output:\n%s\nwant:\n%s", out.String(), want)
	}
}

func TestDoctorOmpMissingIsNotAFailure(t *testing.T) {
	res := doctor{lookPath: fakeLook("omp", "omp.ps1"), run: fakeRun("v20.1.0")}.checkOmp()
	if !res.OK || !strings.HasPrefix(res.Line(), "[OK] omp: not found; needed only for OMP agents") ||
		!strings.Contains(res.Hint, "omp auth-broker login") || !strings.Contains(res.Hint, "omp.sh/install") {
		t.Fatalf("line = %q", res.Line())
	}
}

func TestDoctorOmpTooOld(t *testing.T) {
	run := func(name string, args ...string) (string, error) { return "omp 19.4.9\n", nil }
	res := doctor{lookPath: fakeLook(), run: run}.checkOmp()
	if res.OK || !strings.Contains(res.Hint, "OMP 19.8.9 or newer is needed") {
		t.Fatalf("line = %q", res.Line())
	}
	run = func(name string, args ...string) (string, error) { return "19.8.9\n", nil }
	if res := (doctor{lookPath: fakeLook(), run: run}).checkOmp(); !res.OK || !strings.HasPrefix(res.Line(), "[OK] omp: ") {
		t.Fatalf("new enough: %q", res.Line())
	}
}

func TestDoctorAcpSkipsOmpWhenNotInstalled(t *testing.T) {
	t.Setenv("MEGOO_ADAPTER_OMP", "")
	d := doctor{lookPath: fakeLook("omp", "omp.ps1"), probeACP: func(_ context.Context, p string) (jobs.Capabilities, error) {
		if p == "omp" {
			t.Fatal("omp probed though not installed")
		}
		return jobs.Capabilities{McpHTTP: true}, nil
	}}
	var out bytes.Buffer
	if err := d.reportACP(context.Background(), &out); err != nil {
		t.Fatalf("%v\n%s", err, out.String())
	}
	if !strings.Contains(out.String(), "omp: not installed\n") {
		t.Fatalf("output:\n%s", out.String())
	}
}

func TestDoctorAcpReportsUncheckedAdapter(t *testing.T) {
	d := doctor{probeACP: func(_ context.Context, p string) (jobs.Capabilities, error) {
		if p == "codex" {
			return jobs.Capabilities{}, errors.New("cannot start the adapter")
		}
		return jobs.Capabilities{McpHTTP: true}, nil
	}}
	var out bytes.Buffer
	if err := d.reportACP(context.Background(), &out); err == nil {
		t.Fatal("expected an error")
	}
	if s := out.String(); !strings.Contains(s, "claude_code: mcp http: yes, loadSession: no, resume: no\n") ||
		!strings.Contains(s, "codex: unchecked (cannot start the adapter)\n") {
		t.Fatalf("output:\n%s", s)
	}
}
