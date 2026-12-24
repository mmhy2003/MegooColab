package adapters

import (
	"errors"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

func okLook(s string) (string, error) { return "/bin/" + s, nil }

func noLook(string) (string, error) { return "", errors.New("not found") }

func version(out string) func(string) (string, error) {
	return func(string) (string, error) { return out, nil }
}

func TestForOmpStartsAcpAskingForCommands(t *testing.T) {
	cache := t.TempDir()
	overlay := filepath.Join(cache, "omp", "overlay.yml")
	if !filepath.IsAbs(overlay) {
		t.Fatalf("overlay path %q is not absolute", overlay)
	}
	for _, goos := range []string{"windows", "linux", "darwin"} {
		s, err := forOS(goos, Omp, noEnv, okLook, cache)
		if err != nil {
			t.Fatal(err)
		}
		if s.Program != Omp || s.Command != "omp" ||
			!reflect.DeepEqual(s.Args, []string{"acp", "--approval-mode", "write", "--config", overlay}) {
			t.Fatalf("%s: spec = %+v", goos, s)
		}
		if !reflect.DeepEqual(s.Files, []File{{Path: overlay, Content: OmpOverlay}}) {
			t.Fatalf("%s: files = %+v", goos, s.Files)
		}
	}
}

func TestForOmpOverride(t *testing.T) {
	env := func(k string) string {
		if k == "MEGOO_ADAPTER_OMP" {
			return `"C:\fake agent.exe" --x`
		}
		return ""
	}
	s, err := forOS("windows", Omp, env, okLook, t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	if s.Command != `C:\fake agent.exe` || !reflect.DeepEqual(s.Args, []string{"--x"}) || len(s.Files) != 0 {
		t.Fatalf("spec = %+v", s)
	}
}

func TestOmpOverlayContent(t *testing.T) {
	if OmpOverlay != "tools:\n  commands: false\nmcp:\n  namespaceThreshold: 0\n" {
		t.Fatalf("overlay = %q", OmpOverlay)
	}
}

func TestOmpProblemNotFound(t *testing.T) {
	for _, goos := range []string{"windows", "linux", "darwin"} {
		if got := OmpProblem(goos, noEnv, noLook, version("19.8.9")); got != "omp not found" {
			t.Errorf("%s: %q", goos, got)
		}
	}
}

func TestOmpProblemTooOld(t *testing.T) {
	if got := OmpProblem("linux", noEnv, okLook, version("omp 19.8.8")); got != "OMP 19.8.9 or newer is needed" {
		t.Fatalf("got %q", got)
	}
}

func TestOmpProblemFine(t *testing.T) {
	for _, out := range []string{"19.8.9", "omp v19.9.0 (bun)\n", "20.0.0", "19.100.1"} {
		if got := OmpProblem("darwin", noEnv, okLook, version(out)); got != "" {
			t.Errorf("%q: %q", out, got)
		}
	}
}

func TestOmpProblemUnreadableVersion(t *testing.T) {
	for _, out := range []string{"", "dev"} {
		if got := OmpProblem("linux", noEnv, okLook, version(out)); got != "OMP 19.8.9 or newer is needed" {
			t.Errorf("%q: %q", out, got)
		}
	}
	failing := func(string) (string, error) { return "", errors.New("exit 1") }
	if got := OmpProblem("linux", noEnv, okLook, failing); got != "OMP 19.8.9 or newer is needed" {
		t.Errorf("failed --version: %q", got)
	}
}

func TestOmpProblemPowerShellShimOnly(t *testing.T) {
	look := func(s string) (string, error) {
		if s == "omp.ps1" {
			return `C:\Users\me\AppData\Roaming\npm\omp.ps1`, nil
		}
		return "", errors.New("not found")
	}
	if got := OmpProblem("windows", noEnv, look, version("19.8.9")); got != "omp found but cannot be started; reinstall with the OMP installer" {
		t.Fatalf("got %q", got)
	}
	if got := OmpProblem("linux", noEnv, look, version("19.8.9")); got != "omp not found" {
		t.Fatalf("linux: %q", got)
	}
}

func TestOmpProblemSkippedWithOverride(t *testing.T) {
	env := func(k string) string {
		if k == "MEGOO_ADAPTER_OMP" {
			return "fakeagent"
		}
		return ""
	}
	look := func(string) (string, error) { t.Fatal("lookPath called"); return "", nil }
	if got := OmpProblem("linux", env, look, version("")); got != "" {
		t.Fatalf("got %q", got)
	}
}

func TestOmpVersionOf(t *testing.T) {
	for in, want := range map[string]string{
		"omp v19.8.9 (bun)\n":   "19.8.9",
		"  weird \n":            "weird",
		strings.Repeat("x", 50): strings.Repeat("x", 40),
	} {
		if got := OmpVersionOf(in); got != want {
			t.Errorf("OmpVersionOf(%q) = %q, want %q", in, got, want)
		}
	}
}

func TestOmpReadOnlyProblem(t *testing.T) {
	if got := OmpReadOnlyProblem("19.8.9"); got != "OMP 19.8.9 can't call MegooColab tools in read-only runs" {
		t.Fatalf("OmpReadOnlyProblem = %q", got)
	}
}
