//go:build !windows

package worktree

import (
	"errors"
	"os"

	"golang.org/x/sys/unix"
)

// removeWhileLocked: a lock file can be unlinked while it is open, so Delete removes it before letting go, and a
// TryUse waiting on the old file sees it is gone.
const removeWhileLocked = true

// tryLock takes an exclusive flock without waiting; false when another open file holds it.
func tryLock(f *os.File) (bool, error) {
	for {
		err := unix.Flock(int(f.Fd()), unix.LOCK_EX|unix.LOCK_NB)
		switch {
		case err == nil:
			return true, nil
		case errors.Is(err, unix.EINTR):
			continue
		case errors.Is(err, unix.EWOULDBLOCK):
			return false, nil
		default:
			return false, err
		}
	}
}

func unlock(f *os.File) {
	_ = unix.Flock(int(f.Fd()), unix.LOCK_UN)
}
