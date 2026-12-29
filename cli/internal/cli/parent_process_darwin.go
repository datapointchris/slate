package cli

import (
	"os"

	"golang.org/x/sys/unix"
)

// parentProcessName is the kernel's name for the parent process, at most 16 bytes, or "" where it
// cannot be read.
func parentProcessName() string {
	proc, err := unix.SysctlKinfoProc("kern.proc.pid", os.Getppid())
	if err != nil {
		return ""
	}
	return unix.ByteSliceToString(proc.Proc.P_comm[:])
}
