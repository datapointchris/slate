// Package tools holds no code. Its go.mod pins each tool that runs as `go -C tools tool <tool>`.
// The package exists because `go vet ./...` refuses a module with no package.
package tools
