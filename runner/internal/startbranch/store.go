package startbranch

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"runtime"
	"strings"
)

// entry is what Remember stores for one task branch. repo and branch say what
// the file belongs to (for a person, or a later cleanup).
type entry struct {
	Repo       string `json:"repo"`
	Branch     string `json:"branch"`
	Start      string `json:"start"`
	Default    string `json:"default"`
	Repository string `json:"repository"`
}

// repoKey is the repository's common git dir, absolute, with symlinks resolved
// (lower-cased on Windows): the same for every path into one clone.
func repoKey(repo string) (string, error) {
	d, err := git(repo, "rev-parse", "--git-common-dir")
	if err != nil {
		return "", err
	}
	if !filepath.IsAbs(d) {
		d = filepath.Join(repo, d)
	}
	if r, err := filepath.EvalSymlinks(d); err == nil {
		d = r
	}
	if d, err = filepath.Abs(d); err != nil {
		return "", err
	}
	if runtime.GOOS == "windows" {
		d = strings.ToLower(d)
	}
	return d, nil
}

func storePath(dir, key, branch string) string {
	sum := sha256.Sum256([]byte(key + "\x00" + branch))
	return filepath.Join(dir, hex.EncodeToString(sum[:])+".json")
}

// Remember stores where the task branch started in dir (the runner's
// <cache>/branch-starts), one file per repository and branch, so a later run
// can report it again if the first report never reached the server. It never
// writes to the repository: its config is shared by every task's worktree.
func Remember(dir, repo, branch string, res Result) error {
	key, err := repoKey(repo)
	if err != nil {
		return err
	}
	b, err := json.Marshal(entry{Repo: key, Branch: branch, Start: res.StartBranch, Default: res.DefaultBranch, Repository: res.RepositoryURL})
	if err != nil {
		return err
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	f, err := os.CreateTemp(dir, ".branch-start-*")
	if err != nil {
		return err
	}
	tmp := f.Name()
	_, werr := f.Write(b)
	if cerr := f.Close(); werr == nil {
		werr = cerr
	}
	if werr == nil {
		werr = os.Chmod(tmp, 0o600)
	}
	if werr == nil {
		werr = os.Rename(tmp, storePath(dir, key, branch))
	}
	if werr != nil {
		_ = os.Remove(tmp)
	}
	return werr
}

// Forget removes what Remember stored for branch, once its worktree is gone.
// A missing record is not an error. The old config keys are left alone (see
// Recall).
func Forget(dir, repo, branch string) error {
	key, err := repoKey(repo)
	if err != nil {
		return err
	}
	if err := os.Remove(storePath(dir, key, branch)); err != nil && !errors.Is(err, fs.ErrNotExist) {
		return err
	}
	return nil
}

// Recall reads what Remember stored for branch. With no usable entry it reads
// the branch.<name>.megoocolab-* keys older runners wrote into the repository's
// config, so tasks already in flight keep their start branch. Those keys are
// never copied nor removed: removing them would write the shared config.
func Recall(dir, repo, branch string) (Result, bool) {
	if key, err := repoKey(repo); err == nil {
		if b, err := os.ReadFile(storePath(dir, key, branch)); err == nil {
			var e entry
			if json.Unmarshal(b, &e) == nil && e.Repo == key && e.Branch == branch && e.Start != "" {
				return Result{StartBranch: e.Start, DefaultBranch: e.Default, RepositoryURL: e.Repository, Report: true}, true
			}
		}
	}
	get := func(k string) string {
		v, _ := git(repo, "config", "--get", "branch."+branch+".megoocolab-"+k)
		return v
	}
	start := get("start")
	if start == "" {
		return Result{}, false
	}
	return Result{StartBranch: start, DefaultBranch: get("default"), RepositoryURL: get("repository"), Report: true}, true
}
