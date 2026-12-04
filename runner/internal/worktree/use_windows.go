//go:build windows

package worktree

import (
	"errors"
	"os"

	"golang.org/x/sys/windows"
)

// removeWhileLocked: Windows refuses to delete a file that is open, so Delete closes it first.
const removeWhileLocked = false

// lockRange is the byte locked: offset 2^32, past any content, so other handles can still read the
// "removing" mark (a Windows byte lock blocks reads of the bytes it covers).
func lockRange() *windows.Overlapped {
	return &windows.Overlapped{OffsetHigh: 1}
}

// tryLock takes an exclusive byte lock without waiting; false when another handle holds it.
func tryLock(f *os.File) (bool, error) {
	err := windows.LockFileEx(windows.Handle(f.Fd()), windows.LOCKFILE_EXCLUSIVE_LOCK|windows.LOCKFILE_FAIL_IMMEDIATELY,
		0, 1, 0, lockRange())
	switch {
	case err == nil:
		return true, nil
	case errors.Is(err, windows.ERROR_LOCK_VIOLATION):
		return false, nil
	default:
		return false, err
	}
}

func unlock(f *os.File) {
	_ = windows.UnlockFileEx(windows.Handle(f.Fd()), 0, 1, 0, lockRange())
}
