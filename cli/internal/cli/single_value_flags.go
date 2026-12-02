package cli

import (
	"fmt"

	"github.com/spf13/cobra"
	"github.com/spf13/pflag"
)

// refuseRepeatedSingleValueFlags makes every flag in the tree that holds one
// value refuse a second, as a usage error. pflag keeps the last value given, so
// `--repo a --repo b` would drop a and print nothing about it. Two values for
// one slot mean the caller meant neither, so the run is refused rather than
// resolved by an order.
func refuseRepeatedSingleValueFlags(cmd *cobra.Command) {
	guard := func(flag *pflag.Flag) {
		if _, guarded := flag.Value.(singleValue); guarded || mayRepeat(flag) {
			return
		}
		flag.Value = singleValue{Value: flag.Value, flag: flag}
	}
	cmd.Flags().VisitAll(guard)
	cmd.PersistentFlags().VisitAll(guard)
	for _, child := range cmd.Commands() {
		refuseRepeatedSingleValueFlags(child)
	}
}

// mayRepeat is true for a list and a counter, where a repeat adds, and for a
// switch, where a repeat says the same thing again.
func mayRepeat(flag *pflag.Flag) bool {
	if _, list := flag.Value.(pflag.SliceValue); list {
		return true
	}
	switch flag.Value.Type() {
	case "bool", "count":
		return true
	}
	return false
}

// singleValue refuses a value once its flag was already given one. pflag marks
// Changed only after a successful set, so the first value always passes.
type singleValue struct {
	pflag.Value
	flag *pflag.Flag
}

func (v singleValue) Set(s string) error {
	if v.flag.Changed {
		return fmt.Errorf("--%s takes one value, and %s came first", v.flag.Name, quotedHead(v.String()))
	}
	return v.Value.Set(s)
}

// declaredValue unwraps the guard, giving back the flag's own declared value.
func declaredValue(flag *pflag.Flag) pflag.Value {
	if guarded, ok := flag.Value.(singleValue); ok {
		return guarded.Value
	}
	return flag.Value
}

// quotedHead quotes s, cut to its first 40 runes, so a description given twice
// names itself without filling the line.
func quotedHead(s string) string {
	const most = 40
	if runes := []rune(s); len(runes) > most {
		s = string(runes[:most]) + "…"
	}
	return fmt.Sprintf("%q", s)
}
