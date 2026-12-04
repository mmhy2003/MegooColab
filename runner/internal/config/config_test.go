package config

import (
	"os"
	"runtime"
	"testing"
	"time"
)

func isolate(t *testing.T) {
	t.Helper()
	dir := t.TempDir()
	t.Setenv("APPDATA", dir)
	t.Setenv("XDG_CONFIG_HOME", dir)
	t.Setenv("HOME", dir)
}

func TestSaveLoadRoundTripAndPermissions(t *testing.T) {
	isolate(t)
	if err := Save(Config{URL: "https://colab.example.com/", Token: "mgc_abc"}); err != nil {
		t.Fatal(err)
	}
	got, err := Load()
	if err != nil {
		t.Fatal(err)
	}
	if got.URL != "https://colab.example.com" || got.Token != "mgc_abc" {
		t.Fatalf("unexpected config %+v", got)
	}
	if runtime.GOOS != "windows" {
		p, _ := Path()
		st, err := os.Stat(p)
		if err != nil {
			t.Fatal(err)
		}
		if st.Mode().Perm() != 0o600 {
			t.Fatalf("mode = %v, want 0600", st.Mode().Perm())
		}
	}
}

func TestLoadMissingIsNotExist(t *testing.T) {
	isolate(t)
	if _, err := Load(); !os.IsNotExist(err) {
		t.Fatalf("want not-exist error, got %v", err)
	}
}

func TestURLNormalization(t *testing.T) {
	ok := map[string]string{
		"http://localhost:8000":         "http://localhost:8000",
		"https://x.example.com//":       "https://x.example.com",
		"  https://x.example.com/app/ ": "https://x.example.com/app",
	}
	for in, want := range ok {
		got, err := NormalizeURL(in)
		if err != nil || got != want {
			t.Errorf("NormalizeURL(%q) = %q, %v; want %q", in, got, err, want)
		}
	}
	for _, in := range []string{"", "ftp://x.com", "x.com", "https://", "javascript:alert(1)"} {
		if _, err := NormalizeURL(in); err == nil {
			t.Errorf("NormalizeURL(%q) should fail", in)
		}
	}
	isolate(t)
	if err := Save(Config{URL: "ftp://x", Token: "t"}); err == nil {
		t.Error("Save should reject a non-http URL")
	}
}

func TestRetentionDefaultsToSevenDays(t *testing.T) {
	isolate(t)
	d, auto := Config{}.Retention()
	if d != 7*24*time.Hour || !auto {
		t.Fatalf("Retention() = %v, %v; want 168h, true", d, auto)
	}
}

func TestRetentionZeroAndNegative(t *testing.T) {
	isolate(t)
	zero, neg := 0, -1
	if d, auto := (Config{WorktreeRetentionDays: &zero}).Retention(); d != 0 || !auto {
		t.Errorf("0 days: Retention() = %v, %v; want 0, true", d, auto)
	}
	if d, auto := (Config{WorktreeRetentionDays: &neg}).Retention(); d != 0 || auto {
		t.Errorf("-1 days: Retention() = %v, %v; want 0, false", d, auto)
	}
}

func TestRetentionRoundTrips(t *testing.T) {
	isolate(t)
	three := 3
	if err := Save(Config{URL: "https://colab.example.com", Token: "t", WorktreeRetentionDays: &three}); err != nil {
		t.Fatal(err)
	}
	got, err := Load()
	if err != nil {
		t.Fatal(err)
	}
	if got.WorktreeRetentionDays == nil || *got.WorktreeRetentionDays != 3 {
		t.Fatalf("WorktreeRetentionDays = %v, want 3", got.WorktreeRetentionDays)
	}

	p, _ := Path()
	if err := os.WriteFile(p, []byte(`{"url":"https://colab.example.com","token":"t"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	got, err = Load()
	if err != nil {
		t.Fatal(err)
	}
	if got.WorktreeRetentionDays != nil {
		t.Fatalf("WorktreeRetentionDays = %d, want nil", *got.WorktreeRetentionDays)
	}
}
