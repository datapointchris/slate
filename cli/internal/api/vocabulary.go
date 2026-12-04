package api

import "context"

// GetVocabulary returns the values each closed field accepts.
func (c *Client) GetVocabulary(ctx context.Context) (Vocabulary, error) {
	var vocabulary Vocabulary
	if err := c.Get(ctx, "/vocabulary", &vocabulary); err != nil {
		return Vocabulary{}, err
	}
	return vocabulary, nil
}
