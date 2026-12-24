package jobs

import (
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"

	"github.com/mmhy2003/megoocolab/runner/internal/adapters"
)

// An adapter whose files cannot be written is not started: it would run without its config.
func TestStartAdapterFailsWhenItsFilesCannotBeWritten(t *testing.T) {
	dir := t.TempDir()
	blocker := filepath.Join(dir, "not-a-dir")
	if err := os.WriteFile(blocker, []byte("x"), 0o644); err != nil {
		t.Fatal(err)
	}
	marker := filepath.Join(dir, "started")
	spec := adapters.Spec{Command: "sh", Args: []string{"-c", "echo > \"$0\"", marker}}
	if runtime.GOOS == "windows" {
		spec = adapters.Spec{Command: "cmd", Args: []string{"/c", "echo.>" + marker}}
	}
	spec.Files = []adapters.File{{Path: filepath.Join(blocker, "omp", "overlay.yml"), Content: adapters.OmpOverlay}}

	proc, err := startAdapter(spec, dir, nil)
	if err == nil {
		_ = proc.cmd.Wait()
		t.Fatal("startAdapter succeeded, want an error")
	}
	if proc != nil || !strings.Contains(err.Error(), "cannot write the adapter's files") {
		t.Fatalf("proc = %v, err = %v", proc, err)
	}
	if _, err := os.Stat(marker); !os.IsNotExist(err) {
		t.Fatalf("the adapter was started (marker: %v)", err)
	}
}
