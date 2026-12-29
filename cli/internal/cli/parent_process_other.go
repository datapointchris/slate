//go:build !linux && !darwin

package cli

// parentProcessName is "" where slate has no way to read the parent's name.
func parentProcessName() string { return "" }
