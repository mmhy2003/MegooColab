package gitstate

// StashedOn reports a stash entry made on one of the task's branches (named
// prefix+"*", or the branch HEAD is on; see ownBranch). dir must be pinned.
func StashedOn(dir, prefix string) (bool, error) {
	head, err := branchRef(dir)
	if err != nil {
		return false, err
	}
	ids, err := ownStash(dir, ownBranch(prefix, head))
	return ids != "", err
}
