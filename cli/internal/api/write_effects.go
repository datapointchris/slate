package api

// WriteEffects is what every write answers beside the record it wrote.
// Embedded in each written answer that the CLI decodes by kind, it flattens into the same JSON
// object.
type WriteEffects struct {
	SideEffects []WriteEffect `json:"side_effects"`
	Warnings    []WriteEffect `json:"warnings"`
}

// Effects is what a generated written answer did beyond its request, from the two lists every
// write answers.
func Effects(sideEffects, warnings []WriteEffect) WriteEffects {
	return WriteEffects{SideEffects: sideEffects, Warnings: warnings}
}

// DependencyWritten is the answer to adding or removing what an issue or an
// initiative waits on: the one of the two the edge starts from.
type DependencyWritten struct {
	Issue      *IssueDetail `json:"issue,omitempty"`
	Initiative *Initiative  `json:"initiative,omitempty"`
	WriteEffects
}
