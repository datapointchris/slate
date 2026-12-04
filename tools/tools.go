// Package tools holds no code. Its go.mod pins the generators that tools/write-api-spec runs as
// `go -C tools tool <tool>`, and `go vet ./...` refuses a module with no package.
package tools
