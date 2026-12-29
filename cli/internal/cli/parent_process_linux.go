package cli

import (
	"os"
	"strconv"
	"strings"
)

// parentProcessName is the kernel's name for the parent process, at most 15 bytes, or "" where it
// cannot be read.
func parentProcessName() string {
	comm, err := os.ReadFile("/proc/" + strconv.Itoa(os.Getppid()) + "/comm")
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(comm))
}
