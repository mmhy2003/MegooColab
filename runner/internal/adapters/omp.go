package adapters

import (
	"regexp"
	"strconv"
	"strings"
)

// OmpMinVersion is the oldest OMP that can run agents: the oldest checked with the runner's overlay (OmpOverlay),
// which gives the model MegooColab's tools directly.
const OmpMinVersion = "19.8.9"

var semver = regexp.MustCompile(`(\d+)\.(\d+)\.(\d+)`)

// OmpProblem is what stops OMP agents on this machine ("" when nothing does): omp missing, not startable, or
// older than OmpMinVersion. version runs `<path> --version`. With MEGOO_ADAPTER_OMP set the override replaces
// omp, so nothing is checked.
func OmpProblem(goos string, getenv func(string) string, lookPath func(string) (string, error),
	version func(path string) (string, error)) string {
	if getenv("MEGOO_ADAPTER_OMP") != "" {
		return ""
	}
	path, err := lookPath("omp")
	if err != nil {
		// a PowerShell shim (npm's omp.ps1) is on PATH, but no process can start it
		if goos == "windows" {
			if _, err := lookPath("omp.ps1"); err == nil {
				return "omp found but cannot be started; reinstall with the OMP installer"
			}
		}
		return "omp not found"
	}
	out, err := version(path)
	if err != nil || !atLeast(out, OmpMinVersion) {
		return "OMP " + OmpMinVersion + " or newer is needed"
	}
	return ""
}

// OmpVersionOf is the version in `omp --version` output: its first x.y.z, else the output trimmed to at most 40
// characters.
func OmpVersionOf(out string) string {
	if v := semver.FindString(out); v != "" {
		return v
	}
	v := strings.TrimSpace(out)
	if len(v) > 40 {
		v = v[:40]
	}
	return v
}

// OmpReadOnlyProblem is the problem of OMP agents whose OMP version (OmpVersionOf) was seen asking for MegooColab's
// tools through its tool commands in a read-only run, where the policy denies them.
func OmpReadOnlyProblem(version string) string {
	return "OMP " + version + " can't call MegooColab tools in read-only runs"
}

// atLeast reports whether the first x.y.z in out is min or newer.
func atLeast(out, min string) bool {
	got, want := semver.FindStringSubmatch(out), semver.FindStringSubmatch(min)
	if got == nil {
		return false
	}
	for i := 1; i <= 3; i++ {
		g, _ := strconv.Atoi(got[i])
		w, _ := strconv.Atoi(want[i])
		if g != w {
			return g > w
		}
	}
	return true
}
